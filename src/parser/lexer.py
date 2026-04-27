"""Tokenizer for HCL-style infrastructure configuration syntax.

Splits raw configuration text into a stream of typed tokens: identifiers,
strings, numbers, braces, equals signs, and references. Handles comments,
multi-line strings, and nested block structures.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum, auto
from typing import Iterator, List


class TokenType(Enum):
    """Token categories produced by the lexer."""
    IDENTIFIER = auto()
    STRING = auto()
    NUMBER = auto()
    BOOL = auto()
    LBRACE = auto()
    RBRACE = auto()
    LBRACKET = auto()
    RBRACKET = auto()
    EQUALS = auto()
    DOT = auto()
    COMMA = auto()
    NEWLINE = auto()
    EOF = auto()


@dataclass(frozen=True)
class Token:
    """A single lexical token with position information.

    Attributes:
        type: The token category.
        value: The raw string value of the token.
        line: 1-based line number where the token appears.
        col: 1-based column number where the token starts.
    """
    type: TokenType
    value: str
    line: int
    col: int

    def __repr__(self) -> str:
        return f"Token({self.type.name}, {self.value!r}, L{self.line}:{self.col})"


# Ordered patterns — first match wins
_TOKEN_PATTERNS: List[tuple[str, TokenType | None]] = [
    (r'#[^\n]*',                None),           # line comment
    (r'//[^\n]*',               None),           # C-style line comment
    (r'/\*[\s\S]*?\*/',         None),           # block comment
    (r'\n',                     TokenType.NEWLINE),
    (r'[ \t\r]+',               None),           # whitespace (skip)
    (r'"(?:[^"\\]|\\.)*"',      TokenType.STRING),
    (r"'(?:[^'\\]|\\.)*'",      TokenType.STRING),
    (r'\{',                     TokenType.LBRACE),
    (r'\}',                     TokenType.RBRACE),
    (r'\[',                     TokenType.LBRACKET),
    (r'\]',                     TokenType.RBRACKET),
    (r'=',                      TokenType.EQUALS),
    (r'\.',                     TokenType.DOT),
    (r',',                      TokenType.COMMA),
    (r'(?:true|false)\b',       TokenType.BOOL),
    (r'-?\d+(?:\.\d+)?',        TokenType.NUMBER),
    (r'[a-zA-Z_][a-zA-Z0-9_-]*', TokenType.IDENTIFIER),
]

_MASTER_PATTERN = '|'.join(f'(?P<G{i}>{pat})' for i, (pat, _) in enumerate(_TOKEN_PATTERNS))
_COMPILED = re.compile(_MASTER_PATTERN)


class LexError(Exception):
    """Raised when the lexer encounters an unexpected character."""

    def __init__(self, char: str, line: int, col: int) -> None:
        self.char = char
        self.line = line
        self.col = col
        super().__init__(f"Unexpected character {char!r} at line {line}, col {col}")


def tokenize(source: str) -> List[Token]:
    """Tokenize HCL-style configuration source into a list of tokens.

    Args:
        source: Raw configuration text.

    Returns:
        List of Token objects, ending with an EOF token.

    Raises:
        LexError: If an unrecognized character is encountered.
    """
    tokens: List[Token] = []
    line = 1
    line_start = 0

    for match in _COMPILED.finditer(source):
        start = match.start()
        value = match.group()

        # Find which group matched
        group_idx: int | None = None
        for i in range(len(_TOKEN_PATTERNS)):
            if match.group(f'G{i}') is not None:
                group_idx = i
                break

        if group_idx is None:
            continue

        _, token_type = _TOKEN_PATTERNS[group_idx]

        col = start - line_start + 1

        if token_type == TokenType.NEWLINE:
            tokens.append(Token(TokenType.NEWLINE, "\\n", line, col))
            line += 1
            line_start = start + 1
        elif token_type is not None:
            # Strip quotes from strings
            if token_type == TokenType.STRING:
                value = value[1:-1]
            tokens.append(Token(token_type, value, line, col))

    # Check for unmatched characters
    covered = set()
    for match in _COMPILED.finditer(source):
        for i in range(match.start(), match.end()):
            covered.add(i)

    for i, ch in enumerate(source):
        if i not in covered and ch not in ' \t\r\n':
            cur_line = source[:i].count('\n') + 1
            last_nl = source.rfind('\n', 0, i)
            cur_col = i - last_nl
            raise LexError(ch, cur_line, cur_col)

    tokens.append(Token(TokenType.EOF, "", line, 0))
    return tokens


def token_stream(source: str) -> Iterator[Token]:
    """Yield tokens one at a time from source text.

    Args:
        source: Raw configuration text.

    Yields:
        Token objects including a final EOF token.
    """
    yield from tokenize(source)


if __name__ == "__main__":
    sample = '''
    # Infrastructure configuration
    resource "server" "web" {
        count   = 3
        cpu     = 2
        memory  = 4096
        image   = "ubuntu:22.04"
        network = resource.network.main.id
        tags    = ["web", "production"]
    }

    variable "region" {
        default = "us-east-1"
    }
    '''

    print("=== HCL Lexer Demo ===\n")
    tokens = tokenize(sample)
    for tok in tokens:
        if tok.type != TokenType.NEWLINE:
            print(f"  {tok}")
    print(f"\nTotal tokens: {len(tokens)} (including newlines and EOF)")
