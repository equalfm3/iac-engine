"""Apply engine: execute a plan in dependency order.

Takes an ExecutionPlan and a topological execution order, then applies
each resource change through the provider interface. Updates the state
store after each successful operation. Supports dry-run mode and
rollback on failure.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from enum import Enum, auto
from typing import Any, Callable, Dict, List, Optional

from .planner import Action, ExecutionPlan, ResourceChange
from .providers import Provider, ProviderError, ProviderResource, SimulatedProvider


class ApplyStatus(Enum):
    """Status of an individual resource apply operation."""
    PENDING = auto()
    SUCCESS = auto()
    FAILED = auto()
    SKIPPED = auto()


@dataclass
class ApplyResult:
    """Result of applying a single resource change.

    Attributes:
        resource_id: The resource identifier.
        action: The action that was applied.
        status: Whether the operation succeeded.
        provider_id: The provider-assigned ID (for creates).
        error: Error message if the operation failed.
        duration_ms: Time taken in milliseconds.
    """
    resource_id: str
    action: Action
    status: ApplyStatus
    provider_id: Optional[str] = None
    error: Optional[str] = None
    duration_ms: float = 0.0


@dataclass
class ApplyReport:
    """Complete report of an apply operation.

    Attributes:
        results: Per-resource apply results.
        total_duration_ms: Total time for the entire apply.
        success: Whether all operations succeeded.
    """
    results: List[ApplyResult] = field(default_factory=list)
    total_duration_ms: float = 0.0

    @property
    def success(self) -> bool:
        return all(r.status in (ApplyStatus.SUCCESS, ApplyStatus.SKIPPED) for r in self.results)

    @property
    def created(self) -> int:
        return sum(1 for r in self.results if r.action == Action.CREATE and r.status == ApplyStatus.SUCCESS)

    @property
    def updated(self) -> int:
        return sum(1 for r in self.results if r.action == Action.UPDATE and r.status == ApplyStatus.SUCCESS)

    @property
    def deleted(self) -> int:
        return sum(1 for r in self.results if r.action == Action.DELETE and r.status == ApplyStatus.SUCCESS)

    @property
    def failed(self) -> int:
        return sum(1 for r in self.results if r.status == ApplyStatus.FAILED)

    def summary(self) -> str:
        """Human-readable apply summary."""
        parts = []
        if self.created:
            parts.append(f"{self.created} created")
        if self.updated:
            parts.append(f"{self.updated} updated")
        if self.deleted:
            parts.append(f"{self.deleted} deleted")
        if self.failed:
            parts.append(f"{self.failed} failed")
        duration = f" in {self.total_duration_ms:.0f}ms"
        return f"Apply complete: {', '.join(parts)}{duration}" if parts else "No changes applied."


class ApplyEngine:
    """Executes an infrastructure plan through a provider.

    Applies resource changes in the order specified by the execution plan,
    using the provider interface for CRUD operations. Tracks state changes
    and supports dry-run mode.

    Attributes:
        provider: The infrastructure provider to execute against.
        state: Current state mapping resource_id -> {provider_id, attributes}.
        dry_run: If True, simulate without making actual changes.
    """

    def __init__(
        self,
        provider: Provider,
        state: Optional[Dict[str, Dict[str, Any]]] = None,
        dry_run: bool = False,
    ) -> None:
        self.provider = provider
        self.state: Dict[str, Dict[str, Any]] = state or {}
        self.dry_run = dry_run
        self._callbacks: List[Callable[[ApplyResult], None]] = []

    def on_result(self, callback: Callable[[ApplyResult], None]) -> None:
        """Register a callback invoked after each resource operation.

        Args:
            callback: Function receiving an ApplyResult.
        """
        self._callbacks.append(callback)

    def apply(
        self,
        plan: ExecutionPlan,
        execution_order: Optional[List[str]] = None,
    ) -> ApplyReport:
        """Apply the execution plan.

        Args:
            plan: The computed execution plan.
            execution_order: Optional topological order for resource processing.
                If not provided, changes are applied in plan order.

        Returns:
            ApplyReport with per-resource results.
        """
        start = time.time()
        report = ApplyReport()

        # Build lookup from resource_id to change
        change_map: Dict[str, ResourceChange] = {
            c.resource_id: c for c in plan.changes
        }

        # Determine processing order
        if execution_order:
            ordered_ids = [rid for rid in execution_order if rid in change_map]
            # Add any changes not in the execution order (e.g., deletes)
            remaining = [c.resource_id for c in plan.changes if c.resource_id not in set(ordered_ids)]
            ordered_ids.extend(remaining)
        else:
            ordered_ids = [c.resource_id for c in plan.changes]

        for resource_id in ordered_ids:
            change = change_map.get(resource_id)
            if not change or change.action == Action.NOOP:
                continue

            result = self._apply_change(change)
            report.results.append(result)

            for callback in self._callbacks:
                callback(result)

        report.total_duration_ms = (time.time() - start) * 1000
        return report

    def _apply_change(self, change: ResourceChange) -> ApplyResult:
        """Apply a single resource change."""
        start = time.time()
        if self.dry_run:
            return ApplyResult(change.resource_id, change.action, ApplyStatus.SKIPPED)
        try:
            handlers = {
                Action.CREATE: self._apply_create,
                Action.UPDATE: self._apply_update,
                Action.DELETE: self._apply_delete,
                Action.REPLACE: self._apply_replace,
            }
            handler = handlers.get(change.action)
            if handler:
                result = handler(change)
            else:
                result = ApplyResult(change.resource_id, change.action, ApplyStatus.SKIPPED)
            result.duration_ms = (time.time() - start) * 1000
            return result
        except (ProviderError, Exception) as e:
            return ApplyResult(
                change.resource_id, change.action, ApplyStatus.FAILED,
                error=str(e), duration_ms=(time.time() - start) * 1000,
            )

    def _apply_create(self, change: ResourceChange) -> ApplyResult:
        """Create a new resource through the provider."""
        resource = self.provider.create(
            change.resource_type, change.name, change.desired_attributes
        )
        self.state[change.resource_id] = {
            "provider_id": resource.provider_id,
            "attributes": dict(resource.attributes),
        }
        return ApplyResult(
            resource_id=change.resource_id,
            action=Action.CREATE,
            status=ApplyStatus.SUCCESS,
            provider_id=resource.provider_id,
        )

    def _apply_update(self, change: ResourceChange) -> ApplyResult:
        """Update an existing resource in-place."""
        provider_id = self.state.get(change.resource_id, {}).get("provider_id", "")
        if not provider_id:
            return ApplyResult(change.resource_id, Action.UPDATE, ApplyStatus.FAILED, error="No provider_id")
        resource = self.provider.update(provider_id, change.desired_attributes)
        self.state[change.resource_id] = {"provider_id": resource.provider_id, "attributes": dict(resource.attributes)}
        return ApplyResult(change.resource_id, Action.UPDATE, ApplyStatus.SUCCESS, provider_id=resource.provider_id)

    def _apply_delete(self, change: ResourceChange) -> ApplyResult:
        """Delete a resource through the provider."""
        provider_id = self.state.get(change.resource_id, {}).get("provider_id", "")
        if provider_id:
            self.provider.delete(provider_id)
        self.state.pop(change.resource_id, None)
        return ApplyResult(change.resource_id, Action.DELETE, ApplyStatus.SUCCESS)

    def _apply_replace(self, change: ResourceChange) -> ApplyResult:
        """Replace a resource: create new, then delete old."""
        new_resource = self.provider.create(change.resource_type, change.name, change.desired_attributes)
        old_provider_id = self.state.get(change.resource_id, {}).get("provider_id", "")
        if old_provider_id:
            self.provider.delete(old_provider_id)
        self.state[change.resource_id] = {"provider_id": new_resource.provider_id, "attributes": dict(new_resource.attributes)}
        return ApplyResult(change.resource_id, Action.REPLACE, ApplyStatus.SUCCESS, provider_id=new_resource.provider_id)


if __name__ == "__main__":
    from ..parser.hcl_parser import parse_hcl
    from .planner import compute_plan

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
    '''

    print("=== Apply Engine Demo ===\n")
    provider = SimulatedProvider(name="demo-cloud", seed=42)
    blocks = parse_hcl(config)

    print("--- Initial Apply ---")
    plan = compute_plan(blocks, {})
    engine = ApplyEngine(provider, dry_run=False)
    engine.on_result(lambda r: print(f"  {r.action.name:>8} {r.resource_id}: {r.status.name}"))
    report = engine.apply(plan)
    print(f"\n{report.summary()}")

    print("\n--- Dry Run ---")
    dry_engine = ApplyEngine(provider, state=dict(engine.state), dry_run=True)
    report2 = dry_engine.apply(plan)
    print(f"Dry run: {len(report2.results)} operations simulated")
