# Infrastructure as Code Engine

A declarative infrastructure provisioning engine built from scratch: HCL/YAML configuration parsing with variable interpolation, dependency graph construction via topological sort, plan/apply lifecycle with dry-run diffing, persistent state management with locking, and drift detection that compares desired state against actual infrastructure. Demonstrates the core architecture behind Terraform, Pulumi, and AWS CloudFormation — and why declarative infrastructure management is essential for reliable, repeatable cloud operations.

## Theory & Background

### Why Infrastructure as Code?

Before IaC, provisioning infrastructure meant clicking through web consoles or running ad-hoc scripts. This approach has three fatal problems: **it's not repeatable** (you can't reliably recreate an environment), **it's not auditable** (there's no record of what changed or why), and **it doesn't scale** (managing 5 servers by hand is tedious; managing 500 is impossible).

Infrastructure as Code treats infrastructure the same way we treat application code: it's written in files, stored in version control, reviewed in pull requests, and applied through automated pipelines. The key insight is **declarative specification** — you describe *what* you want (3 servers, a load balancer, a database), not *how* to create it. The engine figures out the steps, the ordering, and the error handling.

This is fundamentally a **graph problem**. Resources depend on each other — a server needs a network, a load balancer needs servers, a DNS record needs a load balancer. The engine builds a dependency graph, topologically sorts it, and executes operations in the correct order. When you change one resource, the engine determines which downstream resources are affected and replans accordingly.

### Architecture Overview

The engine follows a four-phase lifecycle: **Parse** the configuration into a resource graph, **Plan** the changes by diffing desired state against current state, **Apply** the plan by executing operations in dependency order, and **Store** the resulting state for future comparisons.

```mermaid
flowchart TD
    Config["HCL/YAML Config Files"]
    Parser["Parser"]
    IR["Intermediate Representation"]
    Graph["Dependency Graph Builder"]
    DAG["Resource DAG"]
    Planner["Plan Engine"]
    State["State Store"]
    Diff["Change Diff"]
    Executor["Executor"]
    Infra["Cloud Infrastructure"]

    Config --> Parser
    Parser --> IR
    IR --> Graph
    Graph --> DAG
    DAG --> Planner
    State -->|"Current state"| Planner
    Planner --> Diff
    Diff -->|"User approves"| Executor
    Executor -->|"API calls"| Infra
    Executor -->|"Update state"| State

    style Parser fill:#3498db,color:#fff
    style Planner fill:#e74c3c,color:#fff
    style Executor fill:#2ecc71,color:#fff
    style State fill:#f39c12,color:#fff
```

### Configuration Parsing

The parser transforms human-readable configuration (HCL or YAML) into a structured intermediate representation. This involves several stages:

**Lexing and tokenization**: The raw text is split into tokens — identifiers, strings, numbers, braces, equals signs. For HCL-style syntax:

```
resource "server" "web" {
  count    = 3
  cpu      = 2
  memory   = var.server_memory
  network  = resource.network.main.id
}
```

**Variable interpolation**: References like `var.server_memory` and `resource.network.main.id` are resolved. Variables can reference other variables, forming a resolution chain. The parser detects circular references by checking for cycles in the variable dependency graph.

**Type checking and validation**: Each resource type has a schema defining required fields, optional fields, and their types. The parser validates the configuration against these schemas before proceeding.

The parsing complexity is $O(n + e)$ where $n$ is the number of tokens and $e$ is the number of variable references to resolve.

### Dependency Graph and Topological Sort

Resources form a **directed acyclic graph** (DAG) where edges represent dependencies. If resource $A$ references resource $B$, then $B$ must be created before $A$. The engine extracts these dependencies from the parsed configuration and builds the graph.

```mermaid
graph LR
    VPC["VPC"] --> Subnet["Subnet"]
    Subnet --> SG["Security Group"]
    Subnet --> Server1["Server 1"]
    Subnet --> Server2["Server 2"]
    SG --> Server1
    SG --> Server2
    Server1 --> LB["Load Balancer"]
    Server2 --> LB
    LB --> DNS["DNS Record"]

    style VPC fill:#3498db,color:#fff
    style Subnet fill:#2980b9,color:#fff
    style SG fill:#e74c3c,color:#fff
    style Server1 fill:#2ecc71,color:#fff
    style Server2 fill:#2ecc71,color:#fff
    style LB fill:#f39c12,color:#fff
    style DNS fill:#9b59b6,color:#fff
```

**Topological sort** produces a valid execution order. Using Kahn's algorithm:

1. Compute the in-degree of every node
2. Add all nodes with in-degree 0 to a queue
3. Process each node: remove it from the graph, decrement the in-degree of its neighbors, and add any neighbor whose in-degree reaches 0 to the queue
4. If all nodes are processed, the order is valid. If not, there's a cycle (invalid configuration).

The time complexity is $O(V + E)$ where $V$ is the number of resources and $E$ is the number of dependencies.

**Parallelism**: Resources at the same topological level (same depth in the DAG) have no dependencies on each other and can be created in parallel. The engine groups resources by level and executes each level concurrently:

```math
\text{parallelism}(l) = |\{r \in R : \text{topo\_level}(r) = l\}|
```

The total execution time with perfect parallelism is proportional to the **critical path** — the longest chain of sequential dependencies:

```math
T_{\text{parallel}} = \sum_{l=0}^{L} \max_{r \in \text{level}(l)} t(r)
```

where $t(r)$ is the time to provision resource $r$ and $L$ is the number of topological levels.

### Plan/Apply Lifecycle

The plan phase computes a **diff** between the desired state (from configuration) and the current state (from the state store). For each resource, the planner determines one of four actions:

- **Create**: Resource exists in config but not in state
- **Update**: Resource exists in both but attributes differ
- **Delete**: Resource exists in state but not in config
- **No-op**: Resource exists in both and attributes match

For updates, the planner must determine whether the change is **in-place** (modify the existing resource) or **replace** (destroy and recreate). Some attributes are immutable — changing them requires replacement. The planner marks these as "destroy then create" or "create then destroy" depending on whether downtime is acceptable.

```mermaid
sequenceDiagram
    participant User
    participant CLI as CLI / API
    participant Parser
    participant Planner
    participant State as State Store
    participant Executor
    participant Cloud as Cloud Provider

    User->>CLI: iac plan config.yaml
    CLI->>Parser: Parse configuration
    Parser-->>CLI: Resource graph
    CLI->>State: Load current state
    State-->>CLI: Previous resource states
    CLI->>Planner: Diff(desired, current)
    Planner-->>CLI: Execution plan

    CLI-->>User: Show plan (+ create, ~ update, - delete)
    User->>CLI: iac apply (approve)

    CLI->>Executor: Execute plan
    loop For each resource in topo order
        Executor->>Cloud: Create / Update / Delete
        Cloud-->>Executor: Result + new state
        Executor->>State: Save resource state
    end

    Executor-->>CLI: Apply complete
    CLI-->>User: 3 created, 1 updated, 0 deleted
```

### State Management

The state store is the engine's **source of truth** about what infrastructure currently exists. It maps each resource identifier to its last-known attributes, provider-assigned IDs, and metadata (creation time, last modified, dependencies).

State must be **locked** during operations to prevent concurrent modifications. The locking protocol:

```math
\text{acquire\_lock}(L) \to \begin{cases} \text{success} & \text{if } L \text{ is free} \\ \text{wait or fail} & \text{if } L \text{ is held} \end{cases}
```

The state file format stores a versioned snapshot:

```math
S = \{(r_i, \text{attrs}_i, \text{provider\_id}_i, \text{deps}_i, \text{meta}_i) : i = 1, \ldots, n\}
```

State operations include **import** (add an existing resource to state without creating it), **remove** (remove a resource from state without destroying it), and **move** (rename a resource in state to match a configuration refactor).

### Drift Detection

Drift occurs when the actual state of infrastructure diverges from the state file — someone manually modified a resource through the console, an auto-scaling event changed instance counts, or a provider-side update changed default values.

The drift detector **refreshes** the state by querying the cloud provider for the current attributes of each resource, then compares them against the stored state:

```math
\text{drift}(r) = \{a \in \text{attrs}(r) : \text{actual}(r, a) \neq \text{stored}(r, a)\}
```

If $|\text{drift}(r)| > 0$, the resource has drifted. The engine can then:
- **Report** the drift (informational)
- **Plan to reconcile** (generate a plan that brings actual state back to desired state)
- **Update state** (accept the actual state as the new truth)

```mermaid
stateDiagram-v2
    [*] --> InSync: Initial apply

    InSync --> Drifted: External change detected
    InSync --> InSync: Refresh (no changes)

    Drifted --> InSync: Reconcile (apply desired state)
    Drifted --> InSync: Accept drift (update state file)
    Drifted --> Drifted: Refresh (still drifted)

    InSync --> PlanPending: Config changed
    PlanPending --> InSync: Apply plan
    PlanPending --> PlanPending: Plan modified

    InSync --> [*]: Destroy all
```

### Tradeoffs and Alternatives

| Aspect | This Implementation | Alternative | Tradeoff |
|--------|-------------------|-------------|----------|
| **Config language** | HCL-style declarative with YAML fallback | Imperative (Pulumi/CDK using Python/TypeScript), domain-specific (Jsonnet, CUE) | Declarative is easier to reason about and diff; imperative gives full programming language power but makes plans harder to predict; DSLs balance expressiveness and safety |
| **State storage** | Local JSON file with file-based locking | Remote state (S3 + DynamoDB lock), database-backed, stateless (re-derive from cloud) | Local is simple but doesn't support teams; remote state enables collaboration but adds infrastructure; stateless avoids state drift but is slow (must query every resource on every plan) |
| **Graph execution** | Level-by-level parallel with topological sort | Fully parallel with dependency tracking, serial execution, event-driven | Level-by-level is simple and predictable; fully parallel maximizes throughput but is harder to debug; serial is safest but slowest |
| **Drift detection** | Periodic refresh comparing stored vs actual | Continuous event-driven (CloudTrail/EventBridge), agent-based monitoring | Periodic is simple but has a detection delay; event-driven catches drift immediately but requires provider-specific integration; agent-based adds overhead but works across providers |
| **Change strategy** | Create-before-destroy by default | Destroy-before-create, in-place update only, blue-green deployment | Create-before-destroy minimizes downtime but temporarily doubles resources; destroy-before-create saves resources but causes downtime; blue-green is safest but most complex |

### Key References

- Brikman, "Terraform: Up & Running" (2022) — [O'Reilly](https://www.oreilly.com/library/view/terraform-up/9781098116743/)
- HashiCorp, "Terraform Internals: Graph" — [terraform.io](https://developer.hashicorp.com/terraform/internals/graph)
- Pulumi Documentation, "Architecture & Concepts" — [pulumi.com](https://www.pulumi.com/docs/concepts/)
- Morris, "Infrastructure as Code" (2020) — [O'Reilly](https://www.oreilly.com/library/view/infrastructure-as-code/9781098114664/)
- AWS CloudFormation Documentation — [docs.aws.amazon.com](https://docs.aws.amazon.com/cloudformation/)

## Real-World Applications

Infrastructure as Code turns cloud provisioning from a manual, error-prone process into an automated, auditable workflow. Teams define their entire infrastructure — servers, databases, networks, permissions — in version-controlled files, then apply changes through the same review and deployment pipelines they use for application code. This eliminates configuration drift, enables disaster recovery, and makes compliance auditable.

| Industry | Use Case | Impact |
|----------|----------|--------|
| **Cloud provisioning** | Automated creation and management of cloud resources (VPCs, compute instances, databases, IAM policies) across AWS, Azure, and GCP from declarative configuration files | Reduces provisioning time from hours of manual console work to minutes of automated execution, with full audit trails for every change |
| **Multi-cloud management** | Unified configuration language and workflow for managing infrastructure across multiple cloud providers, avoiding vendor lock-in | Enables organizations to distribute workloads across providers for cost optimization and resilience, managing 1000s of resources from a single codebase |
| **Compliance and governance** | Policy-as-code enforcement (e.g., "all S3 buckets must have encryption enabled") validated at plan time before any infrastructure changes are applied | Catches compliance violations before deployment, reducing security incidents by 70-90% compared to post-deployment auditing |
| **Disaster recovery** | Complete infrastructure definitions stored in Git, enabling full environment recreation in a different region or account within minutes | Reduces recovery time objective (RTO) from days to under 30 minutes by automating the recreation of entire environments from code |
| **Developer platforms** | Self-service infrastructure provisioning where developers request environments through templates, with guardrails enforced by the IaC engine | Eliminates infrastructure bottlenecks — developers get environments in minutes instead of waiting days for ops tickets, while platform teams maintain control |

## Project Structure

```
iac-engine/
├── src/
│   ├── __init__.py
│   ├── parser/
│   │   ├── __init__.py
│   │   ├── lexer.py               # Tokenizer for HCL-style configuration syntax
│   │   ├── hcl_parser.py          # HCL parser: blocks, attributes, references
│   │   ├── yaml_parser.py         # YAML configuration parser with schema validation
│   │   └── interpolation.py       # Variable interpolation and reference resolution
│   ├── graph/
│   │   ├── __init__.py
│   │   ├── dependency.py          # Dependency extraction from parsed resources
│   │   ├── dag.py                 # DAG construction, cycle detection, topological sort
│   │   └── parallel.py            # Level-based parallelism: group resources by topo level
│   ├── executor/
│   │   ├── __init__.py
│   │   ├── planner.py             # Plan engine: diff desired vs current, generate actions
│   │   ├── apply.py               # Apply engine: execute plan in dependency order
│   │   └── providers.py           # Provider interface: simulated cloud resource CRUD
│   └── state/
│       ├── __init__.py
│       ├── store.py               # State persistence: load, save, versioned snapshots
│       ├── locking.py             # File-based state locking for concurrent access
│       └── drift.py               # Drift detection: refresh actual state, compare, report
├── requirements.txt
├── .gitignore
└── README.md
```

## Quick Start

```bash
pip install -r requirements.txt

# Parse an HCL-style configuration and display the resource graph
python -m src.parser.hcl_parser --config examples/infrastructure.hcl --show-graph

# Build and visualize the dependency DAG
python -m src.graph.dag --config examples/infrastructure.hcl --output dag.png

# Generate an execution plan (dry run)
python -m src.executor.planner --config examples/infrastructure.hcl --state state.json

# Apply the plan to provision simulated infrastructure
python -m src.executor.apply --config examples/infrastructure.hcl --state state.json --auto-approve

# Detect drift between state file and actual infrastructure
python -m src.state.drift --state state.json --refresh
```

## Implementation Details

### What makes this non-trivial

- **HCL-style parser with variable interpolation**: The parser handles nested blocks, attribute references (`resource.type.name.attr`), variable substitution with default values, and expression evaluation. It detects circular references by building a variable dependency graph and checking for cycles before resolution.
- **Topological sort with parallel level extraction**: The DAG builder not only produces a valid execution order but groups resources into parallel levels — resources at the same level have no mutual dependencies and can be provisioned concurrently. The implementation handles the edge case of resources with no dependencies (level 0) and resources that depend on multiple levels (assigned to the max level of their dependencies + 1).
- **Three-way diff for plan generation**: The planner performs a three-way comparison between the configuration (desired), the state file (last known), and the actual infrastructure (refreshed). This distinguishes between "config changed" (user intent), "infrastructure drifted" (external change), and "both changed" (conflict requiring resolution).
- **State locking with timeout and stale lock detection**: The locking mechanism uses file-based locks with a heartbeat. If a lock is held longer than the timeout ($T_{\text{lock}} = 300\text{s}$ by default), it's considered stale and can be force-acquired. This prevents deadlocks from crashed processes while protecting against concurrent modifications.
- **Drift detection with attribute-level granularity**: The drift detector doesn't just report "resource changed" — it identifies exactly which attributes drifted, their expected values, and their actual values. This enables targeted reconciliation (only fix what drifted) rather than full resource replacement.
