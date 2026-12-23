"""Reject duplicate ABTB source-rule keys before Python can discard a rule."""
from __future__ import annotations

import ast


def validate_source_check_keys(text: str, *, filename: str = "<source>") -> None:
    """Check the SOURCE_CHECKS literal, preserving source locations in errors.

    Inspect the syntax tree rather than the resulting dict: duplicate keys no
    longer exist in the dict after Python has applied last-definition wins.
    """
    module = ast.parse(text, filename=filename)
    definitions = []
    for node in module.body:
        targets = node.targets if isinstance(node, ast.Assign) else (
            [node.target] if isinstance(node, ast.AnnAssign) else []
        )
        if any(isinstance(target, ast.Name) and target.id == "SOURCE_CHECKS" for target in targets):
            definitions.append(node.value)
    if len(definitions) != 1 or not isinstance(definitions[0], ast.Dict):
        raise ValueError(f"{filename}: require exactly one SOURCE_CHECKS dictionary literal")

    seen = {}
    duplicates = []
    for key in definitions[0].keys:
        if not isinstance(key, ast.Constant) or not isinstance(key.value, str):
            raise ValueError(f"{filename}: SOURCE_CHECKS keys must be explicit string literals (no unpacking)")
        if key.value in seen:
            duplicates.append(f"{key.value}: lines {seen[key.value]} and {key.lineno}")
        else:
            seen[key.value] = key.lineno
    if duplicates:
        raise ValueError(f"{filename}: duplicate SOURCE_CHECKS keys: {'; '.join(duplicates)}")


def design_inputs():
    """Bind each proof to the current local v3 requirements, including timing."""
    from pathlib import Path
    docs = Path(__file__).resolve().parents[6] / "XiangShan-BPU/XiangShan-BPU"
    return tuple(docs / name for name in (
        "BPUFlush/RTL-SPEC-v3/00-BPU刷新机制编译开关实现方案.md",
        "BPUFlush/RTL-SPEC-v3/01-BPU刷新方案概览.md",
        "BPUFlush/RTL-SPEC-v3/03-aBTB设计分析与刷新方案.md",
        "CheckList/BPUFlush-kmh-v3/03-aBTBCheckList.md",
    ))


def require_predctrl_clear(text):
    """Both control vectors must clear in the flush block after normal writes.

    Callers supply comment-free source. A normal pipeline reset elsewhere must
    not satisfy the contextFlush requirement.
    """
    import re
    blocks = []
    for match in re.finditer(r"when\s*\(\s*contextFlush\s*\)\s*\{", text):
        end, depth = match.end(), 1
        while end < len(text) and depth:
            depth += (text[end] == "{") - (text[end] == "}")
            end += 1
        assert depth == 0, "unbalanced contextFlush block"
        blocks.append((match.end(), end - 1))
    for field in ("s2_jumpValidVec", "s2_conditionValidVec"):
        clears = list(re.finditer(re.escape(field) +
            r"\s*:=\s*VecInit\.fill\(NumAheadBtbPredictionEntries\)\(false\.B\)", text))
        clears = [m for m in clears if any(start <= m.start() < end for start, end in blocks)]
        assert len(clears) == 1, f"{field}: require exactly one contextFlush clear"
        writes = list(re.finditer(re.escape(field) + r"\s*:=", text))
        assert writes[-1].start() == clears[0].start(), f"{field}: normal write overrides flush clear"
