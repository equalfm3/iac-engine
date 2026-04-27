"""Plan engine: diff desired state vs current state, generate actions.

Computes the execution plan by comparing the desired configuration
against the current state store. For each resource, determines whether
to create, update, delete, or skip (no-op). Handles in-place updates
vs replace (destroy + recreate) based on immutable attribute rules.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from enum import Enum, auto
from typing import Any, Dict, List, Optional, Set, Tuple

from ..parser.hcl_parser import ResourceBlock


class Action(Enum):
    """The type of change to apply to a resource."""
    CREATE = auto()
    UPDATE = auto()
    REPLACE = auto()
    DELETE = auto()
    NOOP = auto()


# Attributes that require resource replacement when changed
IMMUTABLE_ATTRIBUTES: Dict[str, Set[str]] = {
    "server": {"image"},
    "network": {"cidr"},
    "database": {"engine"},
}


@dataclass
class AttributeChange:
    """A single attribute-level change within a resource.

    Attributes:
        name: The attribute name.
        old_value: Previous value (None for creates).
        new_value: Desired value (None for deletes).
        forces_replace: Whether this change requires resource replacement.
    """
    name: str
    old_value: Any = None
    new_value: Any = None
    forces_replace: bool = False


@dataclass
class ResourceChange:
    """A planned change for a single resource.

    Attributes:
        resource_id: The resource identifier (type.name).
        action: The type of change (create, update, delete, etc.).
        resource_type: The resource type.
        name: The resource name.
        attribute_changes: List of individual attribute changes.
        desired_attributes: The full desired attribute set.
        current_attributes: The full current attribute set.
    """
    resource_id: str
    action: Action
    resource_type: str = ""
    name: str = ""
    attribute_changes: List[AttributeChange] = field(default_factory=list)
    desired_attributes: Dict[str, Any] = field(default_factory=dict)
    current_attributes: Dict[str, Any] = field(default_factory=dict)

    @property
    def is_destructive(self) -> bool:
        """Whether this change destroys the existing resource."""
        return self.action in (Action.DELETE, Action.REPLACE)

    def summary(self) -> str:
        """One-line summary of the change."""
        symbols = {
            Action.CREATE: "+",
            Action.UPDATE: "~",
            Action.REPLACE: "-/+",
            Action.DELETE: "-",
            Action.NOOP: " ",
        }
        return f"{symbols[self.action]} {self.resource_id}"


@dataclass
class ExecutionPlan:
    """Complete execution plan with all resource changes.

    Attributes:
        changes: Ordered list of resource changes.
        creates: Number of resources to create.
        updates: Number of resources to update in-place.
        replaces: Number of resources to replace.
        deletes: Number of resources to delete.
        noops: Number of resources with no changes.
    """
    changes: List[ResourceChange] = field(default_factory=list)

    @property
    def creates(self) -> int:
        return sum(1 for c in self.changes if c.action == Action.CREATE)

    @property
    def updates(self) -> int:
        return sum(1 for c in self.changes if c.action == Action.UPDATE)

    @property
    def replaces(self) -> int:
        return sum(1 for c in self.changes if c.action == Action.REPLACE)

    @property
    def deletes(self) -> int:
        return sum(1 for c in self.changes if c.action == Action.DELETE)

    @property
    def noops(self) -> int:
        return sum(1 for c in self.changes if c.action == Action.NOOP)

    @property
    def has_changes(self) -> bool:
        return any(c.action != Action.NOOP for c in self.changes)

    def summary(self) -> str:
        """Human-readable plan summary."""
        parts = []
        if self.creates:
            parts.append(f"{self.creates} to create")
        if self.updates:
            parts.append(f"{self.updates} to update")
        if self.replaces:
            parts.append(f"{self.replaces} to replace")
        if self.deletes:
            parts.append(f"{self.deletes} to delete")
        if not parts:
            return "No changes. Infrastructure is up-to-date."
        return f"Plan: {', '.join(parts)}."


def _diff_attributes(
    resource_type: str,
    desired: Dict[str, Any],
    current: Dict[str, Any],
) -> List[AttributeChange]:
    """Compute attribute-level diff between desired and current state.

    Args:
        resource_type: The resource type (for immutability rules).
        desired: Desired attribute values.
        current: Current attribute values.

    Returns:
        List of AttributeChange objects for differing attributes.
    """
    changes: List[AttributeChange] = []
    immutable = IMMUTABLE_ATTRIBUTES.get(resource_type, set())
    all_keys = set(desired.keys()) | set(current.keys())

    for key in sorted(all_keys):
        old_val = current.get(key)
        new_val = desired.get(key)

        if old_val != new_val:
            changes.append(AttributeChange(
                name=key,
                old_value=old_val,
                new_value=new_val,
                forces_replace=key in immutable,
            ))

    return changes


def compute_plan(
    desired_blocks: List[ResourceBlock],
    current_state: Dict[str, Dict[str, Any]],
) -> ExecutionPlan:
    """Compute an execution plan by diffing desired config against current state.

    Args:
        desired_blocks: Parsed resource blocks from configuration.
        current_state: Current state mapping resource_id -> attributes.

    Returns:
        ExecutionPlan with all resource changes.
    """
    plan = ExecutionPlan()
    desired_resources = {
        b.identifier: b for b in desired_blocks if b.block_type == "resource"
    }

    # Check desired resources against current state
    for res_id, block in desired_resources.items():
        if res_id not in current_state:
            # New resource — create
            plan.changes.append(ResourceChange(
                resource_id=res_id,
                action=Action.CREATE,
                resource_type=block.resource_type,
                name=block.name,
                desired_attributes=dict(block.attributes),
            ))
        else:
            # Existing resource — check for changes
            current_attrs = current_state[res_id]
            attr_changes = _diff_attributes(
                block.resource_type, block.attributes, current_attrs
            )

            if not attr_changes:
                plan.changes.append(ResourceChange(
                    resource_id=res_id,
                    action=Action.NOOP,
                    resource_type=block.resource_type,
                    name=block.name,
                ))
            elif any(c.forces_replace for c in attr_changes):
                plan.changes.append(ResourceChange(
                    resource_id=res_id,
                    action=Action.REPLACE,
                    resource_type=block.resource_type,
                    name=block.name,
                    attribute_changes=attr_changes,
                    desired_attributes=dict(block.attributes),
                    current_attributes=current_attrs,
                ))
            else:
                plan.changes.append(ResourceChange(
                    resource_id=res_id,
                    action=Action.UPDATE,
                    resource_type=block.resource_type,
                    name=block.name,
                    attribute_changes=attr_changes,
                    desired_attributes=dict(block.attributes),
                    current_attributes=current_attrs,
                ))

    # Check for resources in state but not in config — delete
    for res_id, attrs in current_state.items():
        if res_id not in desired_resources:
            parts = res_id.split(".", 1)
            plan.changes.append(ResourceChange(
                resource_id=res_id,
                action=Action.DELETE,
                resource_type=parts[0] if len(parts) > 1 else "",
                name=parts[1] if len(parts) > 1 else res_id,
                current_attributes=attrs,
            ))

    return plan


if __name__ == "__main__":
    from ..parser.hcl_parser import parse_hcl

    config = '''
    resource "network" "main" {
        cidr   = "10.0.0.0/16"
        region = "us-east-1"
    }

    resource "server" "web" {
        cpu    = 4
        memory = 8192
        image  = "ubuntu:22.04"
    }

    resource "server" "api" {
        cpu    = 2
        memory = 4096
        image  = "ubuntu:22.04"
    }
    '''

    # Simulate existing state
    current_state = {
        "network.main": {"cidr": "10.0.0.0/16", "region": "us-east-1"},
        "server.web": {"cpu": 2, "memory": 4096, "image": "ubuntu:22.04"},
        "loadbalancer.old": {"port": 80},
    }

    print("=== Plan Engine Demo ===\n")
    blocks = parse_hcl(config)
    plan = compute_plan(blocks, current_state)

    print(plan.summary())
    print()

    for change in plan.changes:
        print(f"  {change.summary()}")
        if change.attribute_changes:
            for ac in change.attribute_changes:
                replace_tag = " (forces replace)" if ac.forces_replace else ""
                print(f"    {ac.name}: {ac.old_value!r} -> {ac.new_value!r}{replace_tag}")
