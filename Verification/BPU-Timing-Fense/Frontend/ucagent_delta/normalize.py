from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path


_TOKEN_RE = re.compile(
    r"""
    (?P<WS>\s+)
  | (?P<LINE_COMMENT>//[^\n]*)
  | (?P<BLOCK_COMMENT>/\*.*?\*/)
  | (?P<STRING>"(?:\\.|[^"\\])*")
  | (?P<ESCAPED_ID>\\[^\s]+)
  | (?P<DIRECTIVE>`[A-Za-z_][A-Za-z0-9_$]*)
  | (?P<SYSTEM_ID>\$[A-Za-z_][A-Za-z0-9_$]*)
  | (?P<ID>[A-Za-z_][A-Za-z0-9_$]*)
  | (?P<NUMBER>(?:\d+)?'[sS]?[bBoOdDhH][0-9a-fA-F_xXzZ?]+|\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)
  | (?P<OP><<<|>>>|===|!==|==\?|!=\?|\|->|\|=>|\#\#|::|\+:|-:|<=|>=|==|!=|&&|\|\||<<|>>|\+\+|--|\*\*|->|=>|\^~|~\^|~&|~\||\+=|-=|\*=|/=|%=|&=|\|=|\^=)
  | (?P<PUNCT>.)
    """,
    re.DOTALL | re.VERBOSE,
)


@dataclass(frozen=True)
class Token:
    kind: str
    value: str
    line: int


def tokenize(text: str) -> list[Token]:
    result: list[Token] = []
    line = 1
    for match in _TOKEN_RE.finditer(text):
        kind = match.lastgroup or "PUNCT"
        value = match.group(0)
        if kind not in {"WS", "LINE_COMMENT", "BLOCK_COMMENT"}:
            result.append(Token(kind=kind, value=value, line=line))
        line += value.count("\n")
    return result


def normalized_token_values(text: str) -> list[str]:
    return [token.value for token in tokenize(text)]


def normalized_sha256(text: str) -> str:
    digest = hashlib.sha256()
    for token in tokenize(text):
        encoded = token.value.encode("utf-8", errors="surrogateescape")
        digest.update(len(encoded).to_bytes(4, "big"))
        digest.update(encoded)
    return digest.hexdigest()


def canonical_code_lines(text: str) -> list[tuple[int, str]]:
    by_line: dict[int, list[str]] = {}
    for token in tokenize(text):
        by_line.setdefault(token.line, []).append(token.value)
    return [
        (line, "\x1f".join(values))
        for line, values in sorted(by_line.items())
        if values
    ]


_FIRTOOL_TEMP_ID_RE = re.compile(r"_GEN_\d+")


def canonical_diff_code_lines(text: str) -> list[tuple[int, str]]:
    """Canonicalize lines for cross-build RTL alignment.

    Firtool numbers ``_GEN_n`` temporaries according to elaboration order. A
    local insertion can renumber the remainder of a module even when those
    statements are unchanged. Canonicalize generated identifiers independently
    on each source line while preserving repeated-identifier alias patterns.
    A separate expression-cone audit below detects cross-line rewires; coverage
    is always read from the exact unmodified generated RTL.
    """
    by_line: dict[int, list[Token]] = {}
    for token in tokenize(text):
        by_line.setdefault(token.line, []).append(token)

    result: list[tuple[int, str]] = []
    for line, tokens in sorted(by_line.items()):
        generated_ids: dict[str, str] = {}
        values: list[str] = []
        for token in tokens:
            value = token.value
            if token.kind == "ID" and _FIRTOOL_TEMP_ID_RE.fullmatch(value):
                value = generated_ids.setdefault(
                    value, f"__FIRTOOL_GEN_LOCAL_{len(generated_ids)}"
                )
            values.append(value)
        if values:
            result.append((line, "\x1f".join(values)))
    return result


def canonical_generated_cone_lines(text: str) -> list[tuple[int, str]]:
    """Canonicalize generated identifiers by their defining logic-cone hash."""
    tokens = tokenize(text)
    definitions: dict[str, list[Token]] = {}
    statement: list[Token] = []
    for token in tokens:
        statement.append(token)
        if token.value != ";":
            continue
        equal_index = next(
            (index for index, item in enumerate(statement) if item.value == "="),
            None,
        )
        if equal_index is not None:
            generated_lhs = [
                item.value
                for item in statement[:equal_index]
                if item.kind == "ID" and _FIRTOOL_TEMP_ID_RE.fullmatch(item.value)
            ]
            if len(generated_lhs) == 1:
                definitions[generated_lhs[0]] = statement[equal_index + 1 : -1]
        statement = []

    signatures: dict[str, str] = {}

    def generated_signature(name: str, stack: tuple[str, ...] = ()) -> str:
        if name in signatures:
            return signatures[name]
        if name in stack or name not in definitions:
            # Keep the original spelling for cycles/unresolved references. It
            # may create a false positive, but cannot hide a semantic rewire.
            return f"UNRESOLVED_{name}"
        digest = hashlib.sha256()
        for token in definitions[name]:
            value = token.value
            if token.kind == "ID" and _FIRTOOL_TEMP_ID_RE.fullmatch(value):
                value = "GEN_EXPR_" + generated_signature(value, stack + (name,))
            digest.update(token.kind.encode("ascii"))
            digest.update(b"\0")
            digest.update(value.encode("utf-8", errors="surrogateescape"))
            digest.update(b"\0")
        signatures[name] = digest.hexdigest()
        return signatures[name]

    by_line: dict[int, list[Token]] = {}
    for token in tokens:
        by_line.setdefault(token.line, []).append(token)

    result: list[tuple[int, str]] = []
    for line, tokens in sorted(by_line.items()):
        values: list[str] = []
        for token in tokens:
            value = token.value
            if token.kind == "ID" and _FIRTOOL_TEMP_ID_RE.fullmatch(value):
                value = "__FIRTOOL_GEN_EXPR_" + generated_signature(value)
            values.append(value)
        if values:
            result.append((line, "\x1f".join(values)))
    return result


def module_names(text: str) -> list[str]:
    tokens = tokenize(text)
    names: list[str] = []
    for index, token in enumerate(tokens[:-1]):
        if token.value not in {"module", "interface", "package"}:
            continue
        candidate = tokens[index + 1]
        if candidate.kind in {"ID", "ESCAPED_ID"}:
            names.append(candidate.value)
    return names


def read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="surrogateescape")
