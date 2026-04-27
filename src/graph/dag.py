"""DAG construction, cycle detection, and topological sort.

Builds a directed acyclic graph from the dependency map, validates
acyclicity, and produces a topologically sorted execution order
using Kahn's algorithm. Reports cycle paths for debugging.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set, Tuple

from .dependency import DependencyMap


@dataclass
class TopologicalResult:
    """Result of topological sort.

    Attributes:
        order: Resources in valid execution order.
        is_valid: True if the graph is a valid DAG (no cycles).
        cycle: If invalid, the cycle path that was detected.
    """
    order: List[str] = field(default_factory=list)
    is_valid: bool = True
    cycle: Optional[List[str]] = None


class CycleError(Exception):
    """Raised when a cycle is detected in the resource graph."""

    def __init__(self, cycle: List[str]) -> None:
        self.cycle = cycle
        path = " -> ".join(cycle)
        super().__init__(f"Dependency cycle detected: {path}")


class DAG:
    """Directed acyclic graph for infrastructure resource dependencies.

    Wraps a DependencyMap and provides topological sort, cycle detection,
    and graph traversal operations.

    Attributes:
        nodes: Set of all resource identifiers.
        edges: Forward adjacency list (node -> set of dependencies).
        reverse_edges: Reverse adjacency list (node -> set of dependents).
    """

    def __init__(self, dep_map: Optional[DependencyMap] = None) -> None:
        self.nodes: Set[str] = set()
        self.edges: Dict[str, Set[str]] = {}
        self.reverse_edges: Dict[str, Set[str]] = {}

        if dep_map:
            self._load_from_dependency_map(dep_map)

    def _load_from_dependency_map(self, dep_map: DependencyMap) -> None:
        """Populate the DAG from a DependencyMap."""
        self.nodes = set(dep_map.resources)
        self.edges = {n: set(dep_map.adjacency.get(n, set())) for n in self.nodes}
        self.reverse_edges = {n: set(dep_map.reverse_adj.get(n, set())) for n in self.nodes}

    def add_node(self, node: str) -> None:
        """Add a node to the graph."""
        self.nodes.add(node)
        self.edges.setdefault(node, set())
        self.reverse_edges.setdefault(node, set())

    def add_edge(self, source: str, target: str) -> None:
        """Add a directed edge: source depends on target.

        Args:
            source: The dependent resource.
            target: The dependency (must be created first).
        """
        self.add_node(source)
        self.add_node(target)
        self.edges[source].add(target)
        self.reverse_edges[target].add(source)

    def in_degree(self, node: str) -> int:
        """Return the number of dependencies for a node."""
        return len(self.edges.get(node, set()))

    def out_degree(self, node: str) -> int:
        """Return the number of dependents for a node."""
        return len(self.reverse_edges.get(node, set()))

    def detect_cycle(self) -> Optional[List[str]]:
        """Detect a cycle in the graph using DFS.

        Returns:
            List of nodes forming a cycle, or None if acyclic.
        """
        WHITE, GRAY, BLACK = 0, 1, 2
        color: Dict[str, int] = {n: WHITE for n in self.nodes}
        path: List[str] = []

        def dfs(node: str) -> Optional[List[str]]:
            color[node] = GRAY
            path.append(node)
            for neighbor in self.edges.get(node, set()):
                if color.get(neighbor) == GRAY:
                    idx = path.index(neighbor)
                    return path[idx:] + [neighbor]
                if color.get(neighbor) == WHITE:
                    result = dfs(neighbor)
                    if result:
                        return result
            path.pop()
            color[node] = BLACK
            return None

        for node in sorted(self.nodes):
            if color[node] == WHITE:
                result = dfs(node)
                if result:
                    return result
        return None

    def topological_sort(self) -> TopologicalResult:
        """Produce a topologically sorted order using Kahn's algorithm.

        Resources with no dependencies come first. If a cycle exists,
        returns a partial order with the cycle information.

        Returns:
            TopologicalResult with the execution order or cycle info.
        """
        in_degrees = {n: self.in_degree(n) for n in self.nodes}
        queue: deque[str] = deque(
            sorted(n for n, d in in_degrees.items() if d == 0)
        )
        order: List[str] = []

        while queue:
            node = queue.popleft()
            order.append(node)

            for dependent in sorted(self.reverse_edges.get(node, set())):
                in_degrees[dependent] -= 1
                if in_degrees[dependent] == 0:
                    queue.append(dependent)

        if len(order) != len(self.nodes):
            cycle = self.detect_cycle()
            return TopologicalResult(order=order, is_valid=False, cycle=cycle)

        return TopologicalResult(order=order, is_valid=True)

    def ancestors(self, node: str) -> Set[str]:
        """Return all transitive dependencies of a node.

        Args:
            node: The resource to find ancestors for.

        Returns:
            Set of all resources that node transitively depends on.
        """
        visited: Set[str] = set()
        stack = list(self.edges.get(node, set()))
        while stack:
            current = stack.pop()
            if current not in visited:
                visited.add(current)
                stack.extend(self.edges.get(current, set()) - visited)
        return visited

    def descendants(self, node: str) -> Set[str]:
        """Return all transitive dependents of a node.

        Args:
            node: The resource to find descendants for.

        Returns:
            Set of all resources that transitively depend on node.
        """
        visited: Set[str] = set()
        stack = list(self.reverse_edges.get(node, set()))
        while stack:
            current = stack.pop()
            if current not in visited:
                visited.add(current)
                stack.extend(self.reverse_edges.get(current, set()) - visited)
        return visited

    def subgraph(self, nodes: Set[str]) -> DAG:
        """Extract a subgraph containing only the specified nodes.

        Args:
            nodes: Set of node identifiers to include.

        Returns:
            A new DAG containing only the specified nodes and their edges.
        """
        sub = DAG()
        for node in nodes:
            if node in self.nodes:
                sub.add_node(node)
        for node in sub.nodes:
            for dep in self.edges.get(node, set()):
                if dep in sub.nodes:
                    sub.add_edge(node, dep)
        return sub


if __name__ == "__main__":
    from ..parser.hcl_parser import parse_hcl
    from .dependency import extract_dependencies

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

    resource "server" "app1" {
        subnet         = resource.subnet.public.id
        security_group = resource.security_group.web.id
        cpu            = 2
        memory         = 4096
        image          = "ubuntu:22.04"
    }

    resource "server" "app2" {
        subnet         = resource.subnet.public.id
        security_group = resource.security_group.web.id
        cpu            = 2
        memory         = 4096
        image          = "ubuntu:22.04"
    }

    resource "loadbalancer" "lb" {
        targets = resource.server.app1.id
        network = resource.network.main.id
        port    = 443
    }

    resource "dns" "main" {
        domain = "example.com"
        target = resource.loadbalancer.lb.dns_name
    }
    '''

    print("=== DAG Construction & Topological Sort Demo ===\n")
    blocks = parse_hcl(sample)
    dep_map = extract_dependencies(blocks)
    dag = DAG(dep_map)

    result = dag.topological_sort()
    print(f"Valid DAG: {result.is_valid}")
    print(f"Execution order ({len(result.order)} resources):")
    for i, node in enumerate(result.order, 1):
        deps = dag.edges.get(node, set())
        dep_str = f" (after: {', '.join(sorted(deps))})" if deps else " (root)"
        print(f"  {i}. {node}{dep_str}")

    print(f"\nAncestors of dns.main: {sorted(dag.ancestors('dns.main'))}")
    print(f"Descendants of network.main: {sorted(dag.descendants('network.main'))}")

    # Demonstrate cycle detection
    print("\n--- Cycle Detection ---")
    cyclic_dag = DAG()
    cyclic_dag.add_edge("a", "b")
    cyclic_dag.add_edge("b", "c")
    cyclic_dag.add_edge("c", "a")
    cycle_result = cyclic_dag.topological_sort()
    print(f"Cyclic graph valid: {cycle_result.is_valid}")
    print(f"Cycle: {cycle_result.cycle}")
