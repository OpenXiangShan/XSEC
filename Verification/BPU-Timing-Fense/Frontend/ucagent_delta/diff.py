from __future__ import annotations

import difflib
from collections import Counter
from pathlib import Path
from typing import Any, Iterable

from .normalize import (
    canonical_code_lines,
    canonical_diff_code_lines,
    canonical_generated_cone_lines,
    read_text,
)
from .schema import (
    DIFF_RULES_VERSION,
    NORMALIZER_VERSION,
    SCHEMA_VERSION,
    object_sha256,
    utc_now,
)
from .source_map import load_firrtl_module_map


_GENERATED_PREFIXES = (
    "array_",
    "sram_array_",
    "ram_",
    "SRAMTemplate",
    "SplittedSRAMTemplate",
    "FoldedSRAMTemplate",
    "Mbist",
)
_GENERATED_EXACT = {"ClockGate.sv"}
_XIANGSHAN_SOURCE_MARKER = "/src/main/scala/xiangshan/"
_BPU_FLUSH_RTL_MARKERS = (
    "bpuFlushEn",
    "ubtbFlushEnable",
    "abtbFlushEnable",
    "mbtbFlushEnable",
    "tageFlushEnable",
    "scFlushEnable",
    "ittageFlushEnable",
    "rasFlushEnable",
    "contextFlush",
    "bpuFlushing",
    "activeFlushMask",
    "extra_reset",
    "io_flush",
)


def _file_map(identity: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {str(item["path"]): item for item in identity["rtl_files"]}


def _build_source_map(identity: dict[str, Any]) -> dict[str, dict[str, object]]:
    return load_firrtl_module_map(Path(str(identity["build_root"])) / "rtl/FrontendTop.fir")


def _classify_scope(
    relative: str,
    modules: Iterable[str],
    source_maps: dict[str, dict[str, object]],
    *,
    changed_text: str = "",
) -> tuple[str, str | None, list[dict[str, object]]]:
    filename = Path(relative).name
    mappings = [source_maps[module] for module in modules if module in source_maps]
    if filename == "FrontendTop.sv":
        return "EXCLUDED", "test-wrapper", mappings
    if any(marker in changed_text for marker in _BPU_FLUSH_RTL_MARKERS):
        return "INCLUDED", "bpu-flush-generated-specialization", mappings
    if filename in _GENERATED_EXACT or filename.startswith(_GENERATED_PREFIXES):
        return "EXCLUDED", "generated-memory-mbist-or-clock-wrapper", mappings
    if not mappings:
        return "EXCLUDED", "no-firrtl-source-locator", mappings
    if not any(_XIANGSHAN_SOURCE_MARKER in str(item["source"]) for item in mappings):
        return "EXCLUDED", "non-xiangshan-or-test-wrapper-source", mappings
    return "INCLUDED", None, mappings


def _line_range(lines: list[tuple[int, str]], start: int, end: int) -> dict[str, int] | None:
    selected = lines[start:end]
    if not selected:
        return None
    return {"start": selected[0][0], "end": selected[-1][0]}


def _chunk_values(lines: list[tuple[int, str]], start: int, end: int) -> list[str]:
    return [value for _, value in lines[start:end]]


def _point_id(
    relative: str,
    kind: str,
    before: list[str],
    after: list[str],
    context: list[str],
    ordinal: int,
) -> str:
    digest = object_sha256(
        {
            "path": relative,
            "kind": kind,
            "before": before,
            "after": after,
            "context": context,
            "ordinal": ordinal,
        }
    )
    return f"DP_{digest[:20]}"


def _alignment_audit(baseline_path: Path, modified_path: Path) -> dict[str, Any]:
    baseline_text = read_text(baseline_path) if baseline_path.is_file() else ""
    modified_text = read_text(modified_path) if modified_path.is_file() else ""

    def stats(before: list[tuple[int, str]], after: list[tuple[int, str]]) -> dict[str, int]:
        opcodes = [
            opcode
            for opcode in difflib.SequenceMatcher(
                a=[value for _, value in before],
                b=[value for _, value in after],
                autojunk=True,
            ).get_opcodes()
            if opcode[0] != "equal"
        ]
        return {
            "hunk_count": len(opcodes),
            "baseline_changed_units": sum(i2 - i1 for _, i1, i2, _, _ in opcodes),
            "modified_changed_units": sum(j2 - j1 for _, _, _, j1, j2 in opcodes),
        }

    strict = stats(
        canonical_code_lines(baseline_text), canonical_code_lines(modified_text)
    )
    normalized = stats(
        canonical_diff_code_lines(baseline_text),
        canonical_diff_code_lines(modified_text),
    )
    structural_cone = stats(
        canonical_generated_cone_lines(baseline_text),
        canonical_generated_cone_lines(modified_text),
    )
    return {
        "policy": "FIRTOOL_GENERATED_TEMP_LOCAL_ALPHA_WITH_CONE_AUDIT",
        "strict": strict,
        "normalized": normalized,
        "structural_cone_audit": structural_cone,
        "structural_extra_modified_units": max(
            0,
            structural_cone["modified_changed_units"]
            - normalized["modified_changed_units"],
        ),
        "suppressed_modified_units": max(
            0,
            strict["modified_changed_units"]
            - normalized["modified_changed_units"],
        ),
        "review_required": True,
    }


def _file_points(
    relative: str,
    baseline_path: Path,
    modified_path: Path,
    *,
    modules: list[str],
    scope: str,
    exclusion_reason: str | None,
    source_mappings: list[dict[str, object]],
) -> list[dict[str, Any]]:
    baseline_lines = canonical_diff_code_lines(read_text(baseline_path)) if baseline_path.is_file() else []
    modified_lines = canonical_diff_code_lines(read_text(modified_path)) if modified_path.is_file() else []
    baseline_values = [value for _, value in baseline_lines]
    modified_values = [value for _, value in modified_lines]
    matcher = difflib.SequenceMatcher(a=baseline_values, b=modified_values, autojunk=True)
    opcodes = [opcode for opcode in matcher.get_opcodes() if opcode[0] != "equal"]

    removed_hashes = Counter()
    inserted_hashes = Counter()
    for tag, i1, i2, j1, j2 in opcodes:
        if tag == "delete":
            removed_hashes[object_sha256(baseline_values[i1:i2])] += 1
        elif tag == "insert":
            inserted_hashes[object_sha256(modified_values[j1:j2])] += 1
    move_budget = removed_hashes & inserted_hashes

    signature_counts: Counter[str] = Counter()
    points: list[dict[str, Any]] = []
    for tag, i1, i2, j1, j2 in opcodes:
        before = _chunk_values(baseline_lines, i1, i2)
        after = _chunk_values(modified_lines, j1, j2)
        kind = tag
        chunk_hash = object_sha256(before or after)
        if tag in {"delete", "insert"} and move_budget[chunk_hash] > 0:
            kind = "move"
            move_budget[chunk_hash] -= 1

        before_context = baseline_values[max(0, i1 - 2) : i1]
        after_context = baseline_values[i2 : i2 + 2]
        context = before_context + after_context
        signature = object_sha256(
            {"path": relative, "kind": kind, "before": before, "after": after, "context": context}
        )
        ordinal = signature_counts[signature]
        signature_counts[signature] += 1
        eligible_for_coverage_mapping = kind in {"insert", "replace"} and scope == "INCLUDED"
        points.append(
            {
                "point_id": _point_id(relative, kind, before, after, context, ordinal),
                "change_kind": kind,
                "path": relative,
                "modules": modules,
                "baseline_lines": _line_range(baseline_lines, i1, i2),
                "modified_lines": _line_range(modified_lines, j1, j2),
                "before_fingerprint": object_sha256(before),
                "after_fingerprint": object_sha256(after),
                "before_units": before,
                "after_units": after,
                "scope": scope,
                "exclusion_reason": exclusion_reason,
                "source_mappings": source_mappings,
                "semantic_status": "NEEDS_ANALYSIS",
                "eligible_for_coverage_mapping": eligible_for_coverage_mapping,
            }
        )
    return points


def build_rtl_delta(
    baseline: dict[str, Any],
    modified: dict[str, Any],
) -> dict[str, Any]:
    baseline_files = _file_map(baseline)
    modified_files = _file_map(modified)
    baseline_root = Path(str(baseline["build_root"]))
    modified_root = Path(str(modified["build_root"]))
    source_map = _build_source_map(modified)
    fallback_source_map = _build_source_map(baseline)
    for module, mapping in fallback_source_map.items():
        source_map.setdefault(module, mapping)

    file_records: list[dict[str, Any]] = []
    delta_points: list[dict[str, Any]] = []
    for relative in sorted(set(baseline_files) | set(modified_files)):
        before = baseline_files.get(relative)
        after = modified_files.get(relative)
        modules = list((after or before or {}).get("modules", []))
        if before is None:
            status = "ADDED"
        elif after is None:
            status = "REMOVED"
        elif before["sha256"] == after["sha256"]:
            status = "UNCHANGED"
        elif before["normalized_sha256"] == after["normalized_sha256"]:
            status = "FORMAT_ONLY"
        else:
            status = "MODIFIED"
        changed_text = ""
        if status not in {"UNCHANGED", "FORMAT_ONLY"}:
            changed_path = modified_root / relative
            if not changed_path.is_file():
                changed_path = baseline_root / relative
            changed_text = read_text(changed_path)
        scope, exclusion_reason, mappings = _classify_scope(
            relative,
            modules,
            source_map,
            changed_text=changed_text,
        )

        record = {
            "path": relative,
            "status": status,
            "modules": modules,
            "scope": scope,
            "exclusion_reason": exclusion_reason,
            "source_mappings": mappings,
            "baseline_sha256": before.get("sha256") if before else None,
            "modified_sha256": after.get("sha256") if after else None,
            "baseline_normalized_sha256": before.get("normalized_sha256") if before else None,
            "modified_normalized_sha256": after.get("normalized_sha256") if after else None,
        }
        if status not in {"UNCHANGED", "FORMAT_ONLY"}:
            record["alignment_audit"] = _alignment_audit(
                baseline_root / relative, modified_root / relative
            )
        file_records.append(record)
        if status not in {"UNCHANGED", "FORMAT_ONLY"}:
            delta_points.extend(
                _file_points(
                    relative,
                    baseline_root / relative,
                    modified_root / relative,
                    modules=modules,
                    scope=scope,
                    exclusion_reason=exclusion_reason,
                    source_mappings=mappings,
                )
            )

    pair_id = object_sha256(
        {
            "baseline_rtl": baseline["rtl_set_sha256"],
            "modified_rtl": modified["rtl_set_sha256"],
            "rules": DIFF_RULES_VERSION,
            "normalizer": NORMALIZER_VERSION,
        }
    )
    status_counts = Counter(item["status"] for item in file_records)
    point_counts = Counter(item["change_kind"] for item in delta_points)
    eligible_hunks = sum(bool(item["eligible_for_coverage_mapping"]) for item in delta_points)
    content = {
        "schema": SCHEMA_VERSION,
        "pair_id": pair_id,
        "baseline_build_id": baseline["build_id"],
        "modified_build_id": modified["build_id"],
        "baseline_rtl_set_sha256": baseline["rtl_set_sha256"],
        "modified_rtl_set_sha256": modified["rtl_set_sha256"],
        "rules_version": DIFF_RULES_VERSION,
        "normalizer_version": NORMALIZER_VERSION,
        "summary": {
            "file_status_counts": dict(sorted(status_counts.items())),
            "point_kind_counts": dict(sorted(point_counts.items())),
            "delta_point_count": len(delta_points),
            "modified_in_scope_hunk_count": eligible_hunks,
            "included_changed_files": sum(
                item["scope"] == "INCLUDED"
                and item["status"] not in {"UNCHANGED", "FORMAT_ONLY"}
                for item in file_records
            ),
            "excluded_changed_files": sum(
                item["scope"] == "EXCLUDED"
                and item["status"] not in {"UNCHANGED", "FORMAT_ONLY"}
                for item in file_records
            ),
            "firtool_temp_alignment": {
                "policy": "FIRTOOL_GENERATED_TEMP_LOCAL_ALPHA_WITH_CONE_AUDIT",
                "strict_modified_units": sum(
                    int((item.get("alignment_audit") or {}).get("strict", {}).get("modified_changed_units", 0))
                    for item in file_records
                ),
                "normalized_modified_units": sum(
                    int((item.get("alignment_audit") or {}).get("normalized", {}).get("modified_changed_units", 0))
                    for item in file_records
                ),
                "suppressed_modified_units": sum(
                    int((item.get("alignment_audit") or {}).get("suppressed_modified_units", 0))
                    for item in file_records
                ),
                "structural_cone_modified_units": sum(
                    int((item.get("alignment_audit") or {}).get("structural_cone_audit", {}).get("modified_changed_units", 0))
                    for item in file_records
                ),
                "structural_extra_modified_units": sum(
                    int((item.get("alignment_audit") or {}).get("structural_extra_modified_units", 0))
                    for item in file_records
                ),
            },
        },
        "files": file_records,
        "delta_points": delta_points,
    }
    content["delta_sha256"] = object_sha256(content)
    content["created_at"] = utc_now()
    return content


def write_unified_patch(
    output_path: Path,
    baseline: dict[str, Any],
    modified: dict[str, Any],
    delta: dict[str, Any],
) -> None:
    baseline_root = Path(str(baseline["build_root"]))
    modified_root = Path(str(modified["build_root"]))
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8", errors="surrogateescape") as output:
        output.write(f"# pair_id {delta['pair_id']}\n")
        output.write(f"# delta_sha256 {delta['delta_sha256']}\n")
        for record in delta["files"]:
            if record["status"] in {"UNCHANGED", "FORMAT_ONLY"}:
                continue
            relative = str(record["path"])
            before_path = baseline_root / relative
            after_path = modified_root / relative
            before_lines = (
                before_path.read_text(errors="surrogateescape").splitlines(keepends=True)
                if before_path.is_file()
                else []
            )
            after_lines = (
                after_path.read_text(errors="surrogateescape").splitlines(keepends=True)
                if after_path.is_file()
                else []
            )
            output.writelines(
                difflib.unified_diff(
                    before_lines,
                    after_lines,
                    fromfile=f"baseline/{relative}",
                    tofile=f"modified/{relative}",
                )
            )


def write_review_markdown(
    output_path: Path,
    baseline: dict[str, Any],
    modified: dict[str, Any],
    delta: dict[str, Any],
) -> None:
    changed = [
        item
        for item in delta["files"]
        if item["status"] not in {"UNCHANGED", "FORMAT_ONLY"}
    ]
    included = [item for item in changed if item["scope"] == "INCLUDED"]
    excluded = [item for item in changed if item["scope"] == "EXCLUDED"]
    lines = [
        "# Frontend RTL Delta Review",
        "",
        f"- Pair ID: `{delta['pair_id']}`",
        f"- Delta SHA-256: `{delta['delta_sha256']}`",
        f"- Baseline build ID: `{baseline['build_id']}`",
        f"- Modified build ID: `{modified['build_id']}`",
        f"- Baseline RTL set: `{baseline['rtl_set_sha256']}`",
        f"- Modified RTL set: `{modified['rtl_set_sha256']}`",
        "- Approval status: `AWAITING_DIFF_APPROVAL`",
        "",
        "## Summary",
        "",
        f"- Changed files included in denominator: {len(included)}",
        f"- Changed files displayed but excluded: {len(excluded)}",
        f"- Delta points: {delta['summary']['delta_point_count']}",
        f"- Modified-side hunks eligible for coverage mapping: {delta['summary']['modified_in_scope_hunk_count']}",
        "- Final line/branch/expr/toggle denominators: not generated before instrumentation",
        f"- Format-only files: {delta['summary']['file_status_counts'].get('FORMAT_ONLY', 0)}",
        f"- Strict generated RTL changed units: {delta['summary']['firtool_temp_alignment']['strict_modified_units']}",
        f"- After firtool temporary alpha-alignment: {delta['summary']['firtool_temp_alignment']['normalized_modified_units']}",
        f"- Generated temporary numbering units suppressed: {delta['summary']['firtool_temp_alignment']['suppressed_modified_units']}",
        f"- Independent structural-cone audit units: {delta['summary']['firtool_temp_alignment']['structural_cone_modified_units']}",
        f"- Structural-cone units beyond the line denominator: {delta['summary']['firtool_temp_alignment']['structural_extra_modified_units']}",
        "",
        "## Included Changed Files",
        "",
        "| Path | Status | Module | Source mapping |",
        "|---|---|---|---|",
    ]
    for item in included:
        source = item["source_mappings"][0]["source"] if item["source_mappings"] else "RTL_ONLY"
        lines.append(
            f"| `{item['path']}` | {item['status']} | "
            f"{', '.join(item['modules']) or '-'} | `{source}` |"
        )
    lines.extend(
        [
            "",
            "## Excluded Changed Files",
            "",
            "| Path | Status | Reason |",
            "|---|---|---|",
        ]
    )
    for item in excluded:
        lines.append(
            f"| `{item['path']}` | {item['status']} | {item['exclusion_reason']} |"
        )
    lines.extend(
        [
            "",
            "## Approval Checklist",
            "",
            "- [ ] Build roots and hashes identify the intended frozen pair.",
            "- [ ] Included files belong to the intended Frontend verification scope.",
            "- [ ] Every excluded file has an acceptable reason.",
            "- [ ] `rtl_delta.patch` represents the intended static comparison.",
            "- [ ] Ambiguous changes will remain `UNKNOWN` until semantic analysis resolves them.",
            "",
        ]
    )
    output_path.write_text("\n".join(lines), encoding="utf-8")
