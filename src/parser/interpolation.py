"""Variable interpolation and reference resolution.

Resolves variable references in configuration attributes by building a
variable dependency graph, detecting circular references, and performing
topological resolution. Handles default values, cross-variable references,
and string interpolation patterns like ${var.name}.
"""

from __future__ import annotations

import re
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set

from .hcl_parser import Reference, ResourceBlock

_INTERP_PATTERN = re.compile(r'\$\{(var\.\w+(?:\.\w+)?)\}')


@dataclass
class ResolutionResult:
    """Result of variable interpolation.

    Attributes:
        resolved: Dict mapping variable names to their resolved values.
        unresolved: Set of variable names that could not be resolved.
        resolution_order: The order in which variables were resolved.
    """
    resolved: Dict[str, Any] = field(default_factory=dict)
    unresolved: Set[str] = field(default_factory=set)
    resolution_order: List[str] = field(default_factory=list)


class CircularReferenceError(Exception):
    """Raised when variable references form a cycle."""

    def __init__(self, cycle: List[str]) -> None:
        self.cycle = cycle
        path = " -> ".join(cycle)
        super().__init__(f"Circular variable reference detected: {path}")


class UnresolvedReferenceError(Exception):
    """Raised when a variable reference cannot be resolved."""

    def __init__(self, ref_name: str, context: str) -> None:
        self.ref_name = ref_name
        self.context = context
        super().__init__(f"Unresolved reference '{ref_name}' in {context}")


def _extract_var_deps(value: Any) -> Set[str]:
    """Extract variable names referenced in a value.

    Args:
        value: An attribute value to scan for variable references.

    Returns:
        Set of variable names (without the 'var.' prefix).
    """
    deps: Set[str] = set()
    if isinstance(value, str):
        for match in _INTERP_PATTERN.finditer(value):
            parts = match.group(1).split(".")
            if len(parts) >= 2 and parts[0] == "var":
                deps.add(parts[1])
    elif isinstance(value, list):
        for item in value:
            deps.update(_extract_var_deps(item))
    elif isinstance(value, dict):
        for v in value.values():
            deps.update(_extract_var_deps(v))
    return deps


def build_variable_graph(
    blocks: List[ResourceBlock],
) -> Dict[str, Set[str]]:
    """Build a dependency graph among variables.

    Args:
        blocks: Parsed resource blocks including variable definitions.

    Returns:
        Dict mapping variable names to the set of variables they depend on.
    """
    var_blocks = {b.name: b for b in blocks if b.block_type == "variable"}
    graph: Dict[str, Set[str]] = {}

    for name, block in var_blocks.items():
        deps: Set[str] = set()
        for value in block.attributes.values():
            deps.update(_extract_var_deps(value))
        graph[name] = deps

    return graph


def detect_cycles(graph: Dict[str, Set[str]]) -> Optional[List[str]]:
    """Detect circular references in the variable dependency graph.

    Uses DFS with coloring: white (unvisited), gray (in progress), black (done).

    Args:
        graph: Variable dependency graph.

    Returns:
        A list representing the cycle path, or None if no cycle exists.
    """
    WHITE, GRAY, BLACK = 0, 1, 2
    color: Dict[str, int] = {node: WHITE for node in graph}
    parent: Dict[str, Optional[str]] = {node: None for node in graph}

    def dfs(node: str) -> Optional[List[str]]:
        color[node] = GRAY
        for neighbor in graph.get(node, set()):
            if neighbor not in color:
                continue
            if color[neighbor] == GRAY:
                # Found a cycle — reconstruct it
                cycle = [neighbor, node]
                current = node
                while parent.get(current) and parent[current] != neighbor:
                    current = parent[current]  # type: ignore
                    cycle.append(current)
                cycle.append(neighbor)
                return list(reversed(cycle))
            if color[neighbor] == WHITE:
                parent[neighbor] = node
                result = dfs(neighbor)
                if result:
                    return result
        color[node] = BLACK
        return None

    for node in graph:
        if color[node] == WHITE:
            result = dfs(node)
            if result:
                return result
    return None


def resolve_variables(
    blocks: List[ResourceBlock],
    overrides: Optional[Dict[str, Any]] = None,
) -> ResolutionResult:
    """Resolve all variable values using topological ordering.

    Args:
        blocks: Parsed resource blocks including variable definitions.
        overrides: Optional dict of variable name -> value overrides.

    Returns:
        ResolutionResult with resolved values and resolution order.

    Raises:
        CircularReferenceError: If variables form a dependency cycle.
    """
    overrides = overrides or {}
    var_blocks = {b.name: b for b in blocks if b.block_type == "variable"}
    graph = build_variable_graph(blocks)

    cycle = detect_cycles(graph)
    if cycle:
        raise CircularReferenceError(cycle)

    # Kahn's algorithm: in_degree = count of deps within var_blocks
    in_degree = {name: len(graph.get(name, set()) & set(var_blocks.keys())) for name in var_blocks}
    queue: deque[str] = deque(n for n, d in in_degree.items() if d == 0)
    result = ResolutionResult()

    while queue:
        name = queue.popleft()
        block = var_blocks[name]
        value = overrides.get(name, block.attributes.get("default"))
        if isinstance(value, str):
            value = _interpolate_string(value, result.resolved)
        result.resolved[name] = value
        result.resolution_order.append(name)
        for other_name, deps in graph.items():
            if name in deps and other_name in in_degree:
                in_degree[other_name] -= 1
                if in_degree[other_name] == 0:
                    queue.append(other_name)

    result.unresolved = {n for n in var_blocks if n not in result.resolved}
    return result


def _interpolate_string(value: str, resolved: Dict[str, Any]) -> str:
    """Replace ${var.name} patterns with resolved values.

    Args:
        value: String potentially containing interpolation patterns.
        resolved: Already-resolved variable values.

    Returns:
        String with interpolation patterns replaced.
    """
    def replacer(match: re.Match) -> str:
        parts = match.group(1).split(".")
        if len(parts) >= 2 and parts[0] == "var":
            var_name = parts[1]
            if var_name in resolved:
                return str(resolved[var_name])
        return match.group(0)  # Leave unresolved refs as-is

    return _INTERP_PATTERN.sub(replacer, value)


def interpolate_blocks(
    blocks: List[ResourceBlock],
    overrides: Optional[Dict[str, Any]] = None,
) -> List[ResourceBlock]:
    """Resolve variable references across all resource blocks.

    Args:
        blocks: Parsed resource blocks.
        overrides: Optional variable overrides.

    Returns:
        New list of blocks with variable references resolved in attributes.
    """
    result = resolve_variables(blocks, overrides)
    interpolated: List[ResourceBlock] = []

    for block in blocks:
        new_attrs: Dict[str, Any] = {}
        for key, value in block.attributes.items():
            if isinstance(value, str):
                new_attrs[key] = _interpolate_string(value, result.resolved)
            else:
                new_attrs[key] = value

        interpolated.append(ResourceBlock(
            block_type=block.block_type,
            resource_type=block.resource_type,
            name=block.name,
            attributes=new_attrs,
            references=block.references,
        ))

    return interpolated


if __name__ == "__main__":
    from .hcl_parser import parse_hcl

    sample = '''
    variable "env" {
        default = "production"
    }
    variable "region" {
        default = "us-east-1"
    }
    resource "network" "main" {
        cidr   = "10.0.0.0/16"
        region = var.region
    }
    '''

    print("=== Variable Interpolation Demo ===\n")
    blocks = parse_hcl(sample)

    result = resolve_variables(blocks)
    print("Resolved (defaults):")
    for name, value in result.resolved.items():
        print(f"  {name} = {value!r}")

    result = resolve_variables(blocks, overrides={"region": "eu-west-1"})
    print("\nResolved (overrides):")
    for name, value in result.resolved.items():
        print(f"  {name} = {value!r}")

    print("\n--- Cycle Detection ---")
    cycle = detect_cycles({"a": {"b"}, "b": {"c"}, "c": {"a"}})
    print(f"Cycle in a->b->c->a: {cycle}")
    cycle = detect_cycles({"a": {"b"}, "b": {"c"}, "c": set()})
    print(f"Cycle in a->b->c: {cycle}")
