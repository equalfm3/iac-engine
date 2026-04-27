"""YAML configuration parser with schema validation.

Parses YAML-format infrastructure definitions into the same ResourceBlock
intermediate representation used by the HCL parser. Validates resource
attributes against type schemas and extracts cross-resource references
from string interpolation patterns like ${resource.type.name.attr}.
"""

from __future__ import annotations

import argparse
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set

import yaml

from .hcl_parser import Reference, ResourceBlock


# Schema definitions for resource types
RESOURCE_SCHEMAS: Dict[str, Dict[str, Dict[str, Any]]] = {
    "server": {
        "cpu": {"type": "number", "required": True},
        "memory": {"type": "number", "required": True},
        "image": {"type": "string", "required": True},
        "count": {"type": "number", "required": False, "default": 1},
        "network": {"type": "string", "required": False},
        "tags": {"type": "list", "required": False, "default": []},
    },
    "network": {
        "cidr": {"type": "string", "required": True},
        "region": {"type": "string", "required": False},
    },
    "loadbalancer": {
        "port": {"type": "number", "required": True},
        "targets": {"type": "string", "required": True},
        "network": {"type": "string", "required": False},
        "health_check": {"type": "string", "required": False, "default": "/health"},
    },
    "database": {
        "engine": {"type": "string", "required": True},
        "storage_gb": {"type": "number", "required": True},
        "instance_class": {"type": "string", "required": False, "default": "db.t3.medium"},
        "network": {"type": "string", "required": False},
    },
    "dns": {
        "domain": {"type": "string", "required": True},
        "target": {"type": "string", "required": True},
        "ttl": {"type": "number", "required": False, "default": 300},
    },
}

_REF_PATTERN = re.compile(r'\$\{(\w+(?:\.\w+)+)\}')


class SchemaError(Exception):
    """Raised when a resource fails schema validation."""
    pass


def _extract_refs_from_value(value: Any) -> List[Reference]:
    """Extract resource references from a value using ${...} interpolation.

    Args:
        value: An attribute value (string, list, or other).

    Returns:
        List of Reference objects found in the value.
    """
    refs: List[Reference] = []
    if isinstance(value, str):
        for match in _REF_PATTERN.finditer(value):
            parts = match.group(1).split(".")
            if len(parts) >= 3 and parts[0] in ("resource", "data"):
                refs.append(Reference(
                    ref_type=parts[0],
                    resource_type=parts[1],
                    name=parts[2],
                    attribute=parts[3] if len(parts) > 3 else "id",
                ))
            elif len(parts) >= 2 and parts[0] == "var":
                refs.append(Reference(
                    ref_type="var",
                    resource_type="",
                    name=parts[1],
                    attribute=parts[2] if len(parts) > 2 else "value",
                ))
    elif isinstance(value, list):
        for item in value:
            refs.extend(_extract_refs_from_value(item))
    return refs


def validate_resource(resource_type: str, attributes: Dict[str, Any]) -> List[str]:
    """Validate resource attributes against the type schema.

    Args:
        resource_type: The resource type to validate against.
        attributes: The attribute key-value pairs to validate.

    Returns:
        List of validation error messages (empty if valid).
    """
    schema = RESOURCE_SCHEMAS.get(resource_type)
    if schema is None:
        return []  # Unknown types pass validation (extensible)

    errors: List[str] = []
    for attr_name, attr_schema in schema.items():
        if attr_schema.get("required") and attr_name not in attributes:
            errors.append(f"Missing required attribute '{attr_name}' for {resource_type}")

    for attr_name in attributes:
        if schema and attr_name not in schema:
            errors.append(f"Unknown attribute '{attr_name}' for {resource_type}")

    return errors


def parse_yaml_config(source: str) -> List[ResourceBlock]:
    """Parse YAML infrastructure configuration into resource blocks.

    Expected YAML format:
        variables:
          region:
            default: us-east-1
        resources:
          server:
            web:
              cpu: 2
              memory: 4096
              image: ubuntu:22.04

    Args:
        source: Raw YAML configuration text.

    Returns:
        List of parsed ResourceBlock objects.

    Raises:
        SchemaError: If a resource fails schema validation.
    """
    data = yaml.safe_load(source)
    if not isinstance(data, dict):
        raise SchemaError("YAML config must be a mapping at the top level")

    blocks: List[ResourceBlock] = []

    # Parse variables
    for var_name, var_def in data.get("variables", {}).items():
        if not isinstance(var_def, dict):
            var_def = {"default": var_def}
        blocks.append(ResourceBlock(
            block_type="variable",
            resource_type="",
            name=var_name,
            attributes=var_def,
        ))

    # Parse resources
    for res_type, resources in data.get("resources", {}).items():
        for res_name, attrs in resources.items():
            if not isinstance(attrs, dict):
                attrs = {"value": attrs}

            # Validate against schema
            errors = validate_resource(res_type, attrs)
            if errors:
                raise SchemaError(
                    f"Validation errors for {res_type}.{res_name}: "
                    + "; ".join(errors)
                )

            # Extract references from attribute values
            all_refs: List[Reference] = []
            for value in attrs.values():
                all_refs.extend(_extract_refs_from_value(value))

            blocks.append(ResourceBlock(
                block_type="resource",
                resource_type=res_type,
                name=res_name,
                attributes=attrs,
                references=all_refs,
            ))

    # Parse outputs
    for out_name, out_def in data.get("outputs", {}).items():
        if not isinstance(out_def, dict):
            out_def = {"value": out_def}
        refs = _extract_refs_from_value(out_def.get("value", ""))
        blocks.append(ResourceBlock(
            block_type="output",
            resource_type="",
            name=out_name,
            attributes=out_def,
            references=refs,
        ))

    return blocks


if __name__ == "__main__":
    sample_yaml = """
variables:
  region:
    default: us-east-1
  server_memory:
    default: 4096

resources:
  network:
    main:
      cidr: "10.0.0.0/16"
      region: "${var.region}"
  server:
    web:
      cpu: 2
      memory: 4096
      image: "ubuntu:22.04"
      network: "${resource.network.main.id}"
      tags:
        - web
        - production
  loadbalancer:
    lb:
      port: 443
      targets: "${resource.server.web.id}"
      network: "${resource.network.main.id}"

outputs:
  lb_endpoint:
    value: "${resource.loadbalancer.lb.dns_name}"
"""

    print("=== YAML Config Parser Demo ===\n")
    blocks = parse_yaml_config(sample_yaml)

    for block in blocks:
        print(f"[{block.block_type}] {block.identifier}")
        for k, v in block.attributes.items():
            print(f"  {k} = {v!r}")
        if block.references:
            print(f"  refs: {[r.full_path for r in block.references]}")
        print()

    # Demonstrate schema validation
    print("--- Schema Validation ---")
    errors = validate_resource("server", {"cpu": 2, "image": "ubuntu"})
    print(f"Missing memory: {errors}")

    errors = validate_resource("server", {"cpu": 2, "memory": 4096, "image": "ubuntu"})
    print(f"Valid server: {errors}")
