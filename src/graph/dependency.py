"""Dependency extraction from parsed resource blocks.

Analyzes parsed resource blocks to identify implicit and explicit
dependencies between resources. Builds a dependency map suitable
for DAG construction and topological sorting.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set, Tuple

from ..parser.hcl_parser import Reference, ResourceBlock


@dataclass
class DependencyEdge:
    """A directed dependency edge between two resources.

    Attributes:
        source: The resource that depends on the target.
        target: The resource being depended upon.
        attribute: The attribute in source that creates the dependency.
        ref_path: The full reference path (e.g., resource.network.main.id).
    """
    source: str
    target: str
    attribute: str
    ref_path: str


@dataclass
class DependencyMap:
    """Complete dependency information for a set of resources.

    Attributes:
        resources: Set of all resource identifiers.
        edges: List of dependency edges.
        adjacency: Forward adjacency list (resource -> set of dependencies).
        reverse_adj: Reverse adjacency list (resource -> set of dependents).
    """
    resources: Set[str] = field(default_factory=set)
    edges: List[DependencyEdge] = field(default_factory=list)
    adjacency: Dict[str, Set[str]] = field(default_factory=dict)
    reverse_adj: Dict[str, Set[str]] = field(default_factory=dict)

    def add_resource(self, resource_id: str) -> None:
        """Register a resource in the dependency map."""
        self.resources.add(resource_id)
        self.adjacency.setdefault(resource_id, set())
        self.reverse_adj.setdefault(resource_id, set())

    def add_edge(self, edge: DependencyEdge) -> None:
        """Add a dependency edge between two resources."""
        self.edges.append(edge)
        self.adjacency.setdefault(edge.source, set()).add(edge.target)
        self.reverse_adj.setdefault(edge.target, set()).add(edge.source)

    def dependencies_of(self, resource_id: str) -> Set[str]:
        """Return the set of resources that resource_id depends on."""
        return self.adjacency.get(resource_id, set())

    def dependents_of(self, resource_id: str) -> Set[str]:
        """Return the set of resources that depend on resource_id."""
        return self.reverse_adj.get(resource_id, set())

    def roots(self) -> Set[str]:
        """Return resources with no dependencies (entry points)."""
        return {r for r in self.resources if not self.adjacency.get(r)}

    def leaves(self) -> Set[str]:
        """Return resources with no dependents (terminal nodes)."""
        return {r for r in self.resources if not self.reverse_adj.get(r)}


def extract_dependencies(blocks: List[ResourceBlock]) -> DependencyMap:
    """Extract all dependencies from a list of parsed resource blocks.

    Analyzes resource references to build a complete dependency map.
    Only considers resource-to-resource dependencies (not variable refs).

    Args:
        blocks: Parsed resource blocks from HCL or YAML parser.

    Returns:
        DependencyMap with all resources and their dependency edges.
    """
    dep_map = DependencyMap()
    resource_blocks = [b for b in blocks if b.block_type == "resource"]

    # Register all resources
    for block in resource_blocks:
        dep_map.add_resource(block.identifier)

    # Extract edges from references
    for block in resource_blocks:
        for ref in block.references:
            if ref.ref_type == "resource":
                target_id = ref.target_id()
                if target_id in dep_map.resources:
                    edge = DependencyEdge(
                        source=block.identifier,
                        target=target_id,
                        attribute=_find_attribute_for_ref(block, ref),
                        ref_path=ref.full_path,
                    )
                    dep_map.add_edge(edge)

    return dep_map


def _find_attribute_for_ref(block: ResourceBlock, ref: Reference) -> str:
    """Find which attribute in a block contains the given reference.

    Args:
        block: The resource block to search.
        ref: The reference to find.

    Returns:
        The attribute name containing the reference, or "unknown".
    """
    ref_path = ref.full_path
    for attr_name, attr_value in block.attributes.items():
        if isinstance(attr_value, str) and ref_path in attr_value:
            return attr_name
        if attr_value == ref_path:
            return attr_name
    return "unknown"


def merge_dependency_maps(*maps: DependencyMap) -> DependencyMap:
    """Merge multiple dependency maps into one.

    Args:
        maps: DependencyMap instances to merge.

    Returns:
        A new DependencyMap containing all resources and edges.
    """
    merged = DependencyMap()
    for dep_map in maps:
        for resource_id in dep_map.resources:
            merged.add_resource(resource_id)
        for edge in dep_map.edges:
            merged.add_edge(edge)
    return merged


def dependency_summary(dep_map: DependencyMap) -> Dict[str, Any]:
    """Generate a summary of the dependency map.

    Args:
        dep_map: The dependency map to summarize.

    Returns:
        Dict with resource count, edge count, roots, and leaves.
    """
    return {
        "total_resources": len(dep_map.resources),
        "total_edges": len(dep_map.edges),
        "roots": sorted(dep_map.roots()),
        "leaves": sorted(dep_map.leaves()),
        "max_dependencies": max(
            (len(deps) for deps in dep_map.adjacency.values()),
            default=0,
        ),
        "max_dependents": max(
            (len(deps) for deps in dep_map.reverse_adj.values()),
            default=0,
        ),
    }


if __name__ == "__main__":
    from ..parser.hcl_parser import parse_hcl

    sample = '''
    resource "network" "main" {
        cidr = "10.0.0.0/16"
    }

    resource "subnet" "public" {
        network = resource.network.main.id
        cidr    = "10.0.1.0/24"
    }

    resource "security_group" "web" {
        network = resource.network.main.id
    }

    resource "server" "web" {
        subnet         = resource.subnet.public.id
        security_group = resource.security_group.web.id
        cpu            = 2
        memory         = 4096
        image          = "ubuntu:22.04"
    }

    resource "loadbalancer" "lb" {
        targets = resource.server.web.id
        network = resource.network.main.id
        port    = 443
    }
    '''

    print("=== Dependency Extraction Demo ===\n")
    blocks = parse_hcl(sample)
    dep_map = extract_dependencies(blocks)

    print("Resources:")
    for r in sorted(dep_map.resources):
        deps = dep_map.dependencies_of(r)
        dependents = dep_map.dependents_of(r)
        print(f"  {r}")
        if deps:
            print(f"    depends on: {sorted(deps)}")
        if dependents:
            print(f"    depended by: {sorted(dependents)}")

    print(f"\nRoots (no deps): {sorted(dep_map.roots())}")
    print(f"Leaves (no dependents): {sorted(dep_map.leaves())}")

    print("\nEdges:")
    for edge in dep_map.edges:
        print(f"  {edge.source} --[{edge.attribute}]--> {edge.target}")

    summary = dependency_summary(dep_map)
    print(f"\nSummary: {summary}")
