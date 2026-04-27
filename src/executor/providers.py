"""Provider interface: simulated cloud resource CRUD operations.

Defines the provider abstraction and a simulated provider that mimics
cloud API behavior — creating, reading, updating, and deleting resources
with realistic delays, generated IDs, and occasional failures.
"""

from __future__ import annotations

import hashlib
import random
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import Enum, auto
from typing import Any, Dict, List, Optional


class ResourceStatus(Enum):
    """Lifecycle status of a cloud resource."""
    PENDING = auto()
    CREATING = auto()
    ACTIVE = auto()
    UPDATING = auto()
    DELETING = auto()
    DELETED = auto()
    FAILED = auto()


@dataclass
class ProviderResource:
    """A resource as seen by the cloud provider.

    Attributes:
        provider_id: Provider-assigned unique identifier.
        resource_type: The type of resource (e.g., "server").
        name: User-assigned name.
        attributes: Current attribute values.
        status: Current lifecycle status.
        created_at: Creation timestamp.
        updated_at: Last update timestamp.
    """
    provider_id: str
    resource_type: str
    name: str
    attributes: Dict[str, Any] = field(default_factory=dict)
    status: ResourceStatus = ResourceStatus.ACTIVE
    created_at: float = 0.0
    updated_at: float = 0.0

    @property
    def identifier(self) -> str:
        """Logical resource identifier."""
        return f"{self.resource_type}.{self.name}"


class ProviderError(Exception):
    """Raised when a provider operation fails."""

    def __init__(self, operation: str, resource_id: str, reason: str) -> None:
        self.operation = operation
        self.resource_id = resource_id
        self.reason = reason
        super().__init__(f"{operation} failed for {resource_id}: {reason}")


class Provider(ABC):
    """Abstract base class for infrastructure providers."""

    @abstractmethod
    def create(
        self, resource_type: str, name: str, attributes: Dict[str, Any]
    ) -> ProviderResource:
        """Create a new resource."""
        ...

    @abstractmethod
    def read(self, provider_id: str) -> Optional[ProviderResource]:
        """Read the current state of a resource."""
        ...

    @abstractmethod
    def update(
        self, provider_id: str, attributes: Dict[str, Any]
    ) -> ProviderResource:
        """Update an existing resource's attributes."""
        ...

    @abstractmethod
    def delete(self, provider_id: str) -> bool:
        """Delete a resource. Returns True if successful."""
        ...

    @abstractmethod
    def list_resources(self) -> List[ProviderResource]:
        """List all managed resources."""
        ...


class SimulatedProvider(Provider):
    """Simulated cloud provider for testing and demonstration.

    Maintains an in-memory store of resources and simulates realistic
    cloud API behavior including ID generation and status transitions.

    Attributes:
        name: Provider name (e.g., "aws-sim", "gcp-sim").
        resources: In-memory resource store keyed by provider ID.
        failure_rate: Probability of simulated API failure (0.0 to 1.0).
    """

    def __init__(
        self,
        name: str = "sim-cloud",
        failure_rate: float = 0.0,
        seed: Optional[int] = None,
    ) -> None:
        self.name = name
        self.resources: Dict[str, ProviderResource] = {}
        self.failure_rate = failure_rate
        self._rng = random.Random(seed)
        self._counter = 0

    def _generate_id(self, resource_type: str, name: str) -> str:
        """Generate a provider-style resource ID."""
        self._counter += 1
        hash_input = f"{resource_type}-{name}-{self._counter}"
        short_hash = hashlib.sha256(hash_input.encode()).hexdigest()[:12]
        return f"{resource_type}-{short_hash}"

    def _maybe_fail(self, operation: str, resource_id: str) -> None:
        """Simulate random API failures."""
        if self._rng.random() < self.failure_rate:
            raise ProviderError(operation, resource_id, "Simulated API failure")

    def create(
        self, resource_type: str, name: str, attributes: Dict[str, Any]
    ) -> ProviderResource:
        """Create a simulated cloud resource.

        Args:
            resource_type: Type of resource to create.
            name: User-assigned name.
            attributes: Resource configuration attributes.

        Returns:
            The created ProviderResource with a generated ID.
        """
        resource_id = f"{resource_type}.{name}"
        self._maybe_fail("create", resource_id)

        provider_id = self._generate_id(resource_type, name)
        now = time.time()

        resource = ProviderResource(
            provider_id=provider_id,
            resource_type=resource_type,
            name=name,
            attributes=dict(attributes),
            status=ResourceStatus.ACTIVE,
            created_at=now,
            updated_at=now,
        )
        self.resources[provider_id] = resource
        return resource

    def read(self, provider_id: str) -> Optional[ProviderResource]:
        """Read a resource by its provider ID.

        Args:
            provider_id: The provider-assigned resource identifier.

        Returns:
            The ProviderResource if found, None otherwise.
        """
        return self.resources.get(provider_id)

    def update(
        self, provider_id: str, attributes: Dict[str, Any]
    ) -> ProviderResource:
        """Update a resource's attributes.

        Args:
            provider_id: The provider-assigned resource identifier.
            attributes: New attribute values to apply.

        Returns:
            The updated ProviderResource.

        Raises:
            ProviderError: If the resource doesn't exist.
        """
        resource = self.resources.get(provider_id)
        if not resource:
            raise ProviderError("update", provider_id, "Resource not found")

        self._maybe_fail("update", provider_id)

        resource.attributes.update(attributes)
        resource.updated_at = time.time()
        return resource

    def delete(self, provider_id: str) -> bool:
        """Delete a resource.

        Args:
            provider_id: The provider-assigned resource identifier.

        Returns:
            True if the resource was deleted, False if not found.
        """
        if provider_id not in self.resources:
            return False

        self._maybe_fail("delete", provider_id)
        del self.resources[provider_id]
        return True

    def list_resources(self) -> List[ProviderResource]:
        """List all resources managed by this provider."""
        return list(self.resources.values())

    def simulate_drift(self, provider_id: str, changes: Dict[str, Any]) -> bool:
        """Simulate external drift by modifying a resource directly.

        Args:
            provider_id: The resource to modify.
            changes: Attribute changes to apply (simulating console edits).

        Returns:
            True if drift was applied, False if resource not found.
        """
        resource = self.resources.get(provider_id)
        if not resource:
            return False
        resource.attributes.update(changes)
        resource.updated_at = time.time()
        return True


if __name__ == "__main__":
    print("=== Simulated Provider Demo ===\n")
    provider = SimulatedProvider(name="demo-cloud", seed=42)

    # Create resources
    network = provider.create("network", "main", {"cidr": "10.0.0.0/16", "region": "us-east-1"})
    print(f"Created: {network.identifier} -> {network.provider_id}")

    server = provider.create("server", "web", {"cpu": 2, "memory": 4096, "image": "ubuntu:22.04"})
    print(f"Created: {server.identifier} -> {server.provider_id}")

    lb = provider.create("loadbalancer", "lb", {"port": 443, "targets": server.provider_id})
    print(f"Created: {lb.identifier} -> {lb.provider_id}")

    # Read
    print(f"\nRead server: {provider.read(server.provider_id)}")

    # Update
    updated = provider.update(server.provider_id, {"memory": 8192})
    print(f"Updated server memory: {updated.attributes['memory']}")

    # Simulate drift
    provider.simulate_drift(server.provider_id, {"cpu": 4})
    drifted = provider.read(server.provider_id)
    print(f"After drift - server cpu: {drifted.attributes['cpu']}")  # type: ignore

    # List all
    print(f"\nAll resources ({len(provider.list_resources())}):")
    for r in provider.list_resources():
        print(f"  {r.identifier} ({r.provider_id}): {r.status.name}")

    # Delete
    provider.delete(lb.provider_id)
    print(f"\nAfter delete: {len(provider.list_resources())} resources remaining")
