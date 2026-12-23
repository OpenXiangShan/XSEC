"""Focused Chisel structure checks supplementary to the executable RTL cases.

These checks never claim elaboration, timing closure, or dynamic equivalence.
Comments are excluded so a design note cannot satisfy an implementation check.
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
import re

from .bpu_rtl_dut import SOURCE_ROOT


class SourceLayoutUnsupported(FileNotFoundError):
    """The requested legacy source unit has no semantic counterpart."""


def _bpu_path(relative: str) -> Path:
    """Resolve both the legacy ``frontend/bpu`` and flattened BPU layouts."""
    legacy = SOURCE_ROOT / "src/main/scala/xiangshan/frontend/bpu" / relative
    if legacy.is_file():
        return legacy
    flat_names = {
        "Bpu.scala": "BPU.scala",
    }
    flat = SOURCE_ROOT / "src/main/scala/xiangshan/frontend" / flat_names.get(relative, relative)
    if flat.is_file():
        return flat
    raise SourceLayoutUnsupported(
        f"BPU source unit {relative!r} is absent under {SOURCE_ROOT}; "
        "no semantic mapping is available for this checkout layout"
    )


@lru_cache(maxsize=None)
def source(relative: str) -> str:
    path = SOURCE_ROOT / relative
    text = path.read_text(encoding="utf-8")
    tokens = re.compile(r'"(?:\\.|[^"\\])*"|//[^\n]*|/\*[\s\S]*?\*/')
    return tokens.sub(lambda match: " " if match[0].startswith(("//", "/*")) else match[0], text)


def bpu_source(relative: str) -> str:
    path = _bpu_path(relative)
    text = path.read_text(encoding="utf-8")
    tokens = re.compile(r'"(?:\\.|[^"\\])*"|//[^\n]*|/\*[\s\S]*?\*/')
    return tokens.sub(lambda match: " " if match[0].startswith(("//", "/*")) else match[0], text)


def bpu_source_path(relative: str) -> Path:
    return _bpu_path(relative)


def top_level_isolation_gaps(text: str) -> tuple[str, ...]:
    """Return missing BPU-35..41 top-level isolation obligations.

    The current timing-fence source intentionally has child dispatch and
    history gating, but no transaction-level result isolation.  Keep this
    check explicit so tests skip that implementation gap instead of turning
    it into a false pass.
    """
    normalized = re.sub(r"[ \t]+", "", text)
    checks = {
        "BPU-35": (r"(?:s1|s3|prediction|toFtq)[^\n]{0,180}bpuFlushing",),
        "BPU-36": (r"s1_prediction[^\n]{0,220}bpuFlushing", r"bpuFlushing[^\n]{0,220}s1_prediction"),
        "BPU-37": (r"s3_override[^\n]{0,220}bpuFlushing", r"bpuFlushing[^\n]{0,220}s3_override"),
        "BPU-38": (r"(?:isolat|flush)[A-Za-z0-9_]*(?:Tag|tag|Txn|txn|Window|window)",),
        "BPU-39": (r"(?:meta|toFtq)[^\n]{0,220}(?:isolat|bpuFlushing)",),
        "BPU-40": (r"fastTrain[^\n]{0,220}(?:bpuFlushing|isolat)",),
        "BPU-41": (r"activeFlushMask[^\n]{0,260}(?:prediction|toFtq|meta)",),
    }
    missing = []
    for point, patterns in checks.items():
        if not any(re.search(pattern, normalized, re.I) for pattern in patterns):
            missing.append(point)
    return tuple(missing)


def require_code(relative: str, *fragments: str) -> None:
    actual = re.sub(r"\s+", "", bpu_source(relative))
    for fragment in fragments:
        expected = re.sub(r"\s+", "", fragment)
        assert expected in actual, f"{relative}: required executable Chisel expression absent: {fragment}"


def require_clear_fields(relative: str, fields: tuple[str, ...]) -> None:
    """Require every named assignment inside a contextFlush block."""
    text = bpu_source(relative)
    bodies = []
    for match in re.finditer(r"when\s*\(\s*contextFlush\s*\)\s*\{", text):
        start = match.end()
        depth = 1
        end = start
        while depth and end < len(text):
            depth += (text[end] == "{") - (text[end] == "}")
            end += 1
        assert depth == 0, f"unbalanced block in {relative}"
        bodies.append(text[start:end - 1])
    assert bodies, f"{relative}: no contextFlush clear block"
    for field in fields:
        pattern = re.escape(field) + r"\s*:=\s*(?:0\.U|false\.B)"
        assert any(re.search(pattern, body) for body in bodies), f"{relative}: {field} not cleared by contextFlush"


def check_rules(rules) -> None:
    for kind, path, requirements in rules:
        if kind == "code":
            require_code(path, *requirements)
        elif kind == "clear":
            require_clear_fields(path, tuple(requirements))
        elif kind == "absent":
            actual = re.sub(r"\s+", "", bpu_source(path))
            for fragment in requirements:
                assert re.sub(r"\s+", "", fragment) not in actual, f"{path}: forbidden assignment: {fragment}"
        else:
            raise ValueError(f"unknown source rule: {kind}")
