"""HCL parser: blocks, attributes, and resource references.

Parses tokenized HCL-style configuration into a structured intermediate
representation of resource blocks, variable definitions, and output
declarations. Extracts cross-resource references for dependency analysis.
"""

from __future__ import annotations

import argparse
import json
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set

from .lexer import Token, TokenType, tokenize


@dataclass
class Reference:
    """A reference to another resource or variable.

    Attributes:
        ref_type: The reference category (resource, variable, data, local).
        resource_type: For resource refs, the resource type (e.g., "server").
        name: The resource or variable name.
        attribute: The specific attribute being referenced.
    """
    ref_type: str
    resource_type: str
    name: str
    attribute: str

    @property
    def full_path(self) -> str:
        """Dotted path representation."""
        parts = [self.ref_type]
        if self.resource_type:
            parts.append(self.resource_type)
        parts.extend([self.name, self.attribute])
        return ".".join(parts)

    def target_id(self) -> str:
        """Return the identifier of the referenced resource."""
        if self.ref_type == "var":
            return f"var.{self.name}"
        return f"{self.resource_type}.{self.name}"


@dataclass
class ResourceBlock:
    """A parsed resource definition.

    Attributes:
        block_type: Top-level block type (resource, variable, output, data).
        resource_type: For resources, the provider type (e.g., "server").
        name: The user-assigned name for this block.
        attributes: Key-value attribute pairs.
        references: Cross-resource references found in attribute values.
    """
    block_type: str
    resource_type: str
    name: str
    attributes: Dict[str, Any] = field(default_factory=dict)
    references: List[Reference] = field(default_factory=list)

    @property
    def identifier(self) -> str:
        """Unique identifier for this block."""
        if self.resource_type:
            return f"{self.resource_type}.{self.name}"
        return f"{self.block_type}.{self.name}"


class ParseError(Exception):
    """Raised when the parser encounters invalid syntax."""

    def __init__(self, message: str, token: Optional[Token] = None) -> None:
        self.token = token
        loc = f" at line {token.line}, col {token.col}" if token else ""
        super().__init__(f"{message}{loc}")


class HCLParser:
    """Recursive-descent parser for HCL-style configuration.

    Parses resource blocks, variable definitions, and output declarations.
    Extracts references between resources for dependency graph construction.
    """

    def __init__(self, tokens: List[Token]) -> None:
        self._tokens = [t for t in tokens if t.type != TokenType.NEWLINE]
        self._pos = 0

    def _peek(self) -> Token:
        """Look at the current token without consuming it."""
        if self._pos < len(self._tokens):
            return self._tokens[self._pos]
        return Token(TokenType.EOF, "", 0, 0)

    def _advance(self) -> Token:
        """Consume and return the current token."""
        tok = self._peek()
        self._pos += 1
        return tok

    def _expect(self, token_type: TokenType) -> Token:
        """Consume a token of the expected type or raise an error."""
        tok = self._advance()
        if tok.type != token_type:
            raise ParseError(f"Expected {token_type.name}, got {tok.type.name}", tok)
        return tok

    def parse(self) -> List[ResourceBlock]:
        """Parse all top-level blocks from the token stream.

        Returns:
            List of parsed ResourceBlock objects.
        """
        blocks: List[ResourceBlock] = []
        while self._peek().type != TokenType.EOF:
            blocks.append(self._parse_block())
        return blocks

    def _parse_block(self) -> ResourceBlock:
        """Parse a single top-level block (resource, variable, output, data)."""
        block_type_tok = self._expect(TokenType.IDENTIFIER)
        block_type = block_type_tok.value

        resource_type = ""
        if block_type in ("resource", "data"):
            resource_type = self._expect(TokenType.STRING).value

        name = self._expect(TokenType.STRING).value
        self._expect(TokenType.LBRACE)

        attributes: Dict[str, Any] = {}
        references: List[Reference] = []

        while self._peek().type != TokenType.RBRACE:
            if self._peek().type == TokenType.EOF:
                raise ParseError("Unexpected end of input, expected '}'")
            key = self._expect(TokenType.IDENTIFIER).value
            self._expect(TokenType.EQUALS)
            value, refs = self._parse_value()
            attributes[key] = value
            references.extend(refs)

        self._expect(TokenType.RBRACE)

        return ResourceBlock(
            block_type=block_type,
            resource_type=resource_type,
            name=name,
            attributes=attributes,
            references=references,
        )

    def _parse_value(self) -> tuple[Any, List[Reference]]:
        """Parse an attribute value, returning the value and any references."""
        tok = self._peek()
        refs: List[Reference] = []

        if tok.type == TokenType.STRING:
            self._advance()
            return tok.value, refs

        if tok.type == TokenType.NUMBER:
            self._advance()
            return float(tok.value) if '.' in tok.value else int(tok.value), refs

        if tok.type == TokenType.BOOL:
            self._advance()
            return tok.value == "true", refs

        if tok.type == TokenType.LBRACKET:
            return self._parse_list()

        if tok.type == TokenType.IDENTIFIER:
            return self._parse_reference_or_identifier()

        raise ParseError(f"Unexpected token {tok.type.name}", tok)

    def _parse_list(self) -> tuple[List[Any], List[Reference]]:
        """Parse a list value like [\"a\", \"b\", 3]."""
        self._expect(TokenType.LBRACKET)
        items: List[Any] = []
        refs: List[Reference] = []

        while self._peek().type != TokenType.RBRACKET:
            val, val_refs = self._parse_value()
            items.append(val)
            refs.extend(val_refs)
            if self._peek().type == TokenType.COMMA:
                self._advance()

        self._expect(TokenType.RBRACKET)
        return items, refs

    def _parse_reference_or_identifier(self) -> tuple[Any, List[Reference]]:
        """Parse a dotted reference (resource.type.name.attr) or plain identifier."""
        parts: List[str] = []
        parts.append(self._expect(TokenType.IDENTIFIER).value)

        while self._peek().type == TokenType.DOT:
            self._advance()
            parts.append(self._expect(TokenType.IDENTIFIER).value)

        refs: List[Reference] = []
        if len(parts) >= 3 and parts[0] in ("resource", "data"):
            ref = Reference(
                ref_type=parts[0],
                resource_type=parts[1],
                name=parts[2],
                attribute=parts[3] if len(parts) > 3 else "id",
            )
            refs.append(ref)
            return ref.full_path, refs

        if len(parts) >= 2 and parts[0] == "var":
            ref = Reference(
                ref_type="var",
                resource_type="",
                name=parts[1],
                attribute=parts[2] if len(parts) > 2 else "value",
            )
            refs.append(ref)
            return ref.full_path, refs

        return ".".join(parts), refs


def parse_hcl(source: str) -> List[ResourceBlock]:
    """Parse HCL-style configuration text into resource blocks.

    Args:
        source: Raw HCL configuration text.

    Returns:
        List of parsed ResourceBlock objects.
    """
    tokens = tokenize(source)
    parser = HCLParser(tokens)
    return parser.parse()


def extract_references(blocks: List[ResourceBlock]) -> Dict[str, Set[str]]:
    """Extract dependency map from parsed blocks.

    Args:
        blocks: Parsed resource blocks.

    Returns:
        Dict mapping resource identifiers to sets of dependency identifiers.
    """
    deps: Dict[str, Set[str]] = {}
    for block in blocks:
        if block.block_type == "resource":
            targets = {ref.target_id() for ref in block.references}
            deps[block.identifier] = targets
    return deps


if __name__ == "__main__":
    sample = '''
    variable "region" {
        default = "us-east-1"
    }
    resource "network" "main" {
        cidr   = "10.0.0.0/16"
        region = var.region
    }
    resource "server" "web" {
        count   = 3
        cpu     = 2
        memory  = 4096
        network = resource.network.main.id
        image   = "ubuntu:22.04"
        tags    = ["web", "production"]
    }
    '''

    print("=== HCL Parser Demo ===\n")
    blocks = parse_hcl(sample)
    for block in blocks:
        print(f"[{block.block_type}] {block.identifier}")
        for k, v in block.attributes.items():
            print(f"  {k} = {v!r}")
        if block.references:
            print(f"  refs: {[r.full_path for r in block.references]}")
        print()

    deps = extract_references(blocks)
    print("Dependency map:")
    for src, targets in deps.items():
        print(f"  {src} -> {targets}")
