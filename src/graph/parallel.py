"""Level-based parallelism: group resources by topological level.

Assigns each resource to a parallel execution level based on its
position in the dependency graph. Resources at the same level have
no mutual dependencies and can be provisioned concurrently.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from typing import Dict, List, Set, Tuple

from .dag import DAG


@dataclass
class ParallelLevel:
    """A group of resources that can execute concurrently.

    Attributes:
        level: The level number (0 = roots, higher = deeper in DAG).
        resources: Set of resource identifiers at this level.
    """
    level: int
    resources: Set[str] = field(default_factory=set)

    @property
    def parallelism(self) -> int:
        """Number of resources that can run in parallel at this level."""
        return len(self.resources)


@dataclass
class ParallelPlan:
    """Complete parallel execution plan with level assignments.

    Attributes:
        levels: Ordered list of parallel levels.
        resource_levels: Mapping from resource ID to its level number.
        critical_path: The longest dependency chain (determines min time).
        total_resources: Total number of resources across all levels.
    """
    levels: List[ParallelLevel] = field(default_factory=list)
    resource_levels: Dict[str, int] = field(default_factory=dict)
    critical_path: List[str] = field(default_factory=list)
    total_resources: int = 0

    @property
    def depth(self) -> int:
        """Number of sequential execution levels."""
        return len(self.levels)

    @property
    def max_parallelism(self) -> int:
        """Maximum number of concurrent resources at any level."""
        return max((l.parallelism for l in self.levels), default=0)

    def speedup_ratio(self) -> float:
        """Theoretical speedup from parallelism vs serial execution.

        Returns:
            Ratio of total resources to critical path length.
        """
        if not self.critical_path:
            return 1.0
        return self.total_resources / len(self.critical_path)


def compute_levels(dag: DAG) -> ParallelPlan:
    """Assign each resource to a parallel execution level.

    Level 0 contains resources with no dependencies (roots).
    Level N contains resources whose deepest dependency is at level N-1.

    Uses BFS from roots, assigning each node to max(dep levels) + 1.

    Args:
        dag: The resource dependency DAG.

    Returns:
        ParallelPlan with level assignments and execution metadata.
    """
    if not dag.nodes:
        return ParallelPlan()

    # Compute level for each node: level = max(level of deps) + 1
    node_level: Dict[str, int] = {}

    # Kahn's BFS to assign levels
    in_degrees = {n: dag.in_degree(n) for n in dag.nodes}
    queue: deque[str] = deque()

    for node in sorted(dag.nodes):
        if in_degrees[node] == 0:
            node_level[node] = 0
            queue.append(node)

    while queue:
        node = queue.popleft()
        current_level = node_level[node]

        for dependent in sorted(dag.reverse_edges.get(node, set())):
            # Dependent's level is max of all its dependency levels + 1
            dep_level = current_level + 1
            node_level[dependent] = max(node_level.get(dependent, 0), dep_level)
            in_degrees[dependent] -= 1
            if in_degrees[dependent] == 0:
                queue.append(dependent)

    # Group nodes by level
    max_level = max(node_level.values(), default=0)
    levels: List[ParallelLevel] = []
    for lvl in range(max_level + 1):
        resources = {n for n, l in node_level.items() if l == lvl}
        if resources:
            levels.append(ParallelLevel(level=lvl, resources=resources))

    # Find critical path (longest chain)
    critical_path = _find_critical_path(dag, node_level)

    plan = ParallelPlan(
        levels=levels,
        resource_levels=node_level,
        critical_path=critical_path,
        total_resources=len(dag.nodes),
    )
    return plan


def _find_critical_path(dag: DAG, node_level: Dict[str, int]) -> List[str]:
    """Find the longest dependency chain in the DAG.

    Args:
        dag: The resource DAG.
        node_level: Pre-computed level assignments.

    Returns:
        List of resource IDs forming the critical path.
    """
    if not node_level:
        return []

    max_level = max(node_level.values())

    # Start from a node at the deepest level
    deepest_nodes = [n for n, l in node_level.items() if l == max_level]
    if not deepest_nodes:
        return []

    # Trace back from deepest node through dependencies
    path: List[str] = []
    current = sorted(deepest_nodes)[0]
    path.append(current)

    while True:
        deps = dag.edges.get(current, set())
        if not deps:
            break
        # Pick the dependency at the highest level (longest chain)
        best_dep = max(deps, key=lambda d: node_level.get(d, 0))
        path.append(best_dep)
        current = best_dep

    return list(reversed(path))


def execution_timeline(plan: ParallelPlan) -> List[Tuple[int, List[str]]]:
    """Generate a timeline of parallel execution steps.

    Args:
        plan: The parallel execution plan.

    Returns:
        List of (level, [resource_ids]) tuples in execution order.
    """
    return [(level.level, sorted(level.resources)) for level in plan.levels]


def estimate_time(
    plan: ParallelPlan,
    resource_times: Dict[str, float],
    default_time: float = 1.0,
) -> Dict[str, float]:
    """Estimate execution time for serial vs parallel strategies.

    Args:
        plan: The parallel execution plan.
        resource_times: Estimated provisioning time per resource.
        default_time: Default time for resources without estimates.

    Returns:
        Dict with serial_time, parallel_time, and speedup.
    """
    serial_time = sum(
        resource_times.get(r, default_time)
        for level in plan.levels
        for r in level.resources
    )

    parallel_time = sum(
        max(
            (resource_times.get(r, default_time) for r in level.resources),
            default=0.0,
        )
        for level in plan.levels
    )

    return {
        "serial_time": serial_time,
        "parallel_time": parallel_time,
        "speedup": serial_time / parallel_time if parallel_time > 0 else 1.0,
    }


if __name__ == "__main__":
    from ..parser.hcl_parser import parse_hcl
    from .dependency import extract_dependencies
    from .dag import DAG as ResourceDAG

    sample = '''
    resource "network" "main" {
        cidr = "10.0.0.0/16"
    }

    resource "subnet" "a" {
        network = resource.network.main.id
    }

    resource "subnet" "b" {
        network = resource.network.main.id
    }

    resource "security_group" "web" {
        network = resource.network.main.id
    }

    resource "server" "web1" {
        subnet         = resource.subnet.a.id
        security_group = resource.security_group.web.id
        cpu            = 2
        memory         = 4096
        image          = "ubuntu:22.04"
    }

    resource "server" "web2" {
        subnet         = resource.subnet.b.id
        security_group = resource.security_group.web.id
        cpu            = 2
        memory         = 4096
        image          = "ubuntu:22.04"
    }

    resource "loadbalancer" "lb" {
        targets = resource.server.web1.id
        port    = 443
    }

    resource "dns" "main" {
        domain = "example.com"
        target = resource.loadbalancer.lb.dns_name
    }
    '''

    print("=== Parallel Execution Planning Demo ===\n")
    blocks = parse_hcl(sample)
    dep_map = extract_dependencies(blocks)
    dag = ResourceDAG(dep_map)
    plan = compute_levels(dag)

    print("Execution Timeline:")
    for level_num, resources in execution_timeline(plan):
        print(f"  Level {level_num} ({len(resources)} parallel): {resources}")

    print(f"\nCritical path: {' -> '.join(plan.critical_path)}")
    print(f"Depth (sequential steps): {plan.depth}")
    print(f"Max parallelism: {plan.max_parallelism}")
    print(f"Speedup ratio: {plan.speedup_ratio():.2f}x")

    # Time estimation
    times = {r: 2.0 for r in dag.nodes}
    times["network.main"] = 5.0  # Networks take longer
    times["dns.main"] = 3.0

    est = estimate_time(plan, times)
    print(f"\nTime estimates:")
    print(f"  Serial: {est['serial_time']:.1f}s")
    print(f"  Parallel: {est['parallel_time']:.1f}s")
    print(f"  Speedup: {est['speedup']:.2f}x")
