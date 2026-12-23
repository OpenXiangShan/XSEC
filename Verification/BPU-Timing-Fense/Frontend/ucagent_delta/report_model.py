from __future__ import annotations

import difflib
import hashlib
import heapq
import json
import os
import re
import shutil
import subprocess
from bisect import bisect_left, bisect_right
from collections import defaultdict
from pathlib import Path
from typing import Any, Iterable


DEFAULT_THRESHOLDS = {"line": 95.0, "branch": 90.0, "expr": 90.0, "toggle": 80.0}
COVERAGE_KINDS = ("line", "branch", "expr", "toggle")


_DOMAIN_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("BPU/ITTAGE", ("ittage",)),
    ("BPU/TAGE", ("microtage", "tagetable", "tage")),
    ("BPU/RAS", ("microras", "rasstack", "/ras", " ras")),
    ("BPU/History", ("commonhr", "phr", "history")),
    ("BPU/SC", ("bpu/sc", "sc.scala", "sc_anon")),
    ("BPU/FTB-BTB", ("aheadbtb", "mainbtb", "microbtb", "fallthroughpredictor", "ftb")),
    ("BPU/Flush", ("bpuflush", "flushctrl")),
    ("BPU/Other", ("/bpu/", "bpu.scala", "predchecker", "replacerstate")),
    ("FTQ", ("ftq", "commitqueue", "resolvequeue", "cfiqueue", "redirectreceiver")),
    ("ICache", ("icache", "missunit", "mshr", "prefetchpipe", "waylookup")),
    ("IFU/Uncache", ("instruncache", "if uuncache", "ifuuncache")),
    ("IFU/Decode", ("predecode", "rvcexpander", "instrboundary", "instrcompact")),
    ("IFU/Other", ("/ifu", "ifu.scala", "frontendtrigger")),
    ("IBuffer", ("ibuffer", "ibuf")),
    ("ITLB-PTW", ("tlb", "ptw")),
    ("PMP", ("pmp",)),
    ("Frontend/Control", ("frontend.scala", "frontendtop", "frontend_top")),
)


def classify_domain(
    path: str,
    modules: Iterable[str] = (),
    source_mappings: Iterable[dict[str, Any]] = (),
) -> str:
    source_paths = [str(item.get("source", "")) for item in source_mappings]
    haystack = " ".join([path, *modules, *source_paths]).lower()
    for domain, needles in _DOMAIN_RULES:
        if any(needle in haystack for needle in needles):
            return domain
    return "其他/待归类"


def _metric(points: list[dict[str, Any]]) -> dict[str, Any]:
    eligible = [point for point in points if not point.get("waived")]
    total = len(eligible)
    hit = sum(bool(point.get("hit")) for point in eligible)
    return {
        "hit": hit,
        "total": total,
        "miss": total - hit,
        "pct": (100.0 * hit / total) if total else 0.0,
        "status": "COVERED" if total and hit == total else "UNCOVERED" if total else "N/A",
        "waived": len(points) - total,
    }


def _looks_executable_rtl(text: str) -> bool:
    code = re.sub(r"//.*$", "", text).strip()
    if not code or code.startswith(("`", "//", "/*", "*")):
        return False
    if re.fullmatch(r"(?:end|endcase|endmodule|endfunction|endgenerate|begin)\s*:?[A-Za-z0-9_$]*", code):
        return False
    if re.match(
        r"^(?:module|interface|package|input|output|inout|parameter|localparam|typedef|genvar|wire|reg|logic)\b",
        code,
    ):
        return bool(re.search(r"\b(?:assign|if|case|for|always)\b|<=", code))
    if re.search(r"\b(?:always|assign|if|else\s+if|case|for|while|assert|cover)\b", code):
        return True
    if "<=" in code:
        return True
    return bool(re.match(r"^[A-Za-z_\\][A-Za-z0-9_$\\.\[\]]*\s*=", code))


def _controlling_branch_ranges_by_location(
    changed_lines: dict[tuple[str, int], dict[str, Any]],
    branch_ranges: dict[str, list[dict[str, Any]]],
) -> dict[tuple[str, int], list[dict[str, Any]]]:
    lines_by_path: dict[str, list[int]] = defaultdict(list)
    for path, line in changed_lines:
        lines_by_path[path].append(line)

    result: dict[tuple[str, int], list[dict[str, Any]]] = {}
    for path, lines in lines_by_path.items():
        ranges = sorted(
            enumerate(branch_ranges.get(path, [])),
            key=lambda item: (item[1]["start"], item[1]["end"]),
        )
        if not ranges:
            continue

        active_by_width: dict[int, dict[int, dict[str, Any]]] = defaultdict(dict)
        active_widths: list[int] = []
        queued_widths: set[int] = set()
        expirations: list[tuple[int, int, int]] = []
        next_range = 0
        for line in sorted(set(lines)):
            while expirations and expirations[0][0] < line:
                _, range_id, width = heapq.heappop(expirations)
                active_by_width[width].pop(range_id, None)

            while next_range < len(ranges) and ranges[next_range][1]["start"] <= line:
                range_id, item = ranges[next_range]
                next_range += 1
                if item["end"] < line:
                    continue
                width = item["end"] - item["start"]
                if width not in queued_widths:
                    heapq.heappush(active_widths, width)
                    queued_widths.add(width)
                active_by_width[width][range_id] = item
                heapq.heappush(expirations, (item["end"], range_id, width))

            while active_widths and not active_by_width[active_widths[0]]:
                queued_widths.remove(heapq.heappop(active_widths))
            if active_widths:
                result[(path, line)] = list(active_by_width[active_widths[0]].values())
    return result


def build_delta_line_model(
    delta: dict[str, Any],
    coverage_points: list[dict[str, Any]],
    modified_rtl_root: Path,
    baseline_rtl_root: Path,
    *,
    branch_span_evidence: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    point_by_location: dict[tuple[str, int], list[dict[str, Any]]] = defaultdict(list)
    for point in coverage_points:
        point_by_location[(str(point["path"]), int(point["line"]))].append(point)
    branch_ranges: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for point in coverage_points if branch_span_evidence is None else branch_span_evidence:
        span = point.get("statement_range")
        if point.get("kind") != "branch" or not isinstance(span, dict):
            continue
        branch_ranges[str(point["path"])].append(
            {
                "start": int(span["start"]),
                "end": int(span["end"]),
                "hit": bool(point.get("hit")),
                "count": int(point.get("count", 0)),
                "coverage_point_id": str(point.get("coverage_point_id", "")),
                "branch_arm": str(point.get("branch_arm", "")),
            }
        )

    changed_lines: dict[tuple[str, int], dict[str, Any]] = {}
    deletions: list[dict[str, Any]] = []
    exclusions: list[dict[str, Any]] = []
    for hunk in delta.get("delta_points", []):
        change_kind = str(hunk.get("change_kind", ""))
        path = str(hunk.get("path", ""))
        if not hunk.get("eligible_for_coverage_mapping"):
            if change_kind == "delete" and hunk.get("baseline_lines"):
                source_path = baseline_rtl_root.parent / path
                source = source_path.read_text(errors="ignore").splitlines() if source_path.is_file() else []
                start = int(hunk["baseline_lines"]["start"])
                end = int(hunk["baseline_lines"]["end"])
                deletions.append(
                    {
                        "point_id": str(hunk["point_id"]),
                        "path": path,
                        "domain": classify_domain(path, hunk.get("modules", []), hunk.get("source_mappings", [])),
                        "start": start,
                        "end": end,
                        "lines": [
                            {"line": line, "text": source[line - 1] if 0 < line <= len(source) else ""}
                            for line in range(start, end + 1)
                        ],
                        "source_mappings": hunk.get("source_mappings", []),
                    }
                )
            elif hunk.get("scope") == "EXCLUDED":
                exclusions.append(
                    {
                        "point_id": str(hunk.get("point_id", "")),
                        "path": path,
                        "change_kind": change_kind,
                        "reason": str(hunk.get("exclusion_reason", "")),
                    }
                )
            continue
        modified = hunk.get("modified_lines")
        if not modified:
            continue
        for line in range(int(modified["start"]), int(modified["end"]) + 1):
            row = changed_lines.setdefault(
                (path, line),
                {
                    "path": path,
                    "line": line,
                    "point_ids": set(),
                    "change_kinds": set(),
                    "modules": set(),
                    "source_mappings": {},
                },
            )
            row["point_ids"].add(str(hunk["point_id"]))
            row["change_kinds"].add(change_kind)
            row["modules"].update(map(str, hunk.get("modules", [])))
            for mapping in hunk.get("source_mappings", []):
                key = (str(mapping.get("source", "")), int(mapping.get("line", 0)))
                row["source_mappings"][key] = mapping

    controlling_branches_by_location = _controlling_branch_ranges_by_location(
        changed_lines,
        branch_ranges,
    )

    file_cache: dict[str, list[str]] = {}
    lines: list[dict[str, Any]] = []
    for (path, line), raw in sorted(changed_lines.items()):
        if path not in file_cache:
            source_path = modified_rtl_root.parent / path
            file_cache[path] = source_path.read_text(errors="ignore").splitlines() if source_path.is_file() else []
        source = file_cache[path]
        text = source[line - 1] if 0 < line <= len(source) else ""
        points = point_by_location.get((path, line), [])
        by_kind = {
            kind: _metric([point for point in points if point["kind"] == kind])
            for kind in COVERAGE_KINDS
        }
        executable = _looks_executable_rtl(text)
        line_metric = by_kind["line"]
        corroborating_kinds = [
            kind for kind in COVERAGE_KINDS if kind != "line" and by_kind[kind]["total"]
        ]
        corroborating_hit_kinds = [
            kind
            for kind in corroborating_kinds
            if by_kind[kind]["hit"] == by_kind[kind]["total"]
        ]
        controlling_branches = controlling_branches_by_location.get((path, line), [])
        branch_range_hit = any(item["hit"] for item in controlling_branches)
        branch_range_miss = bool(controlling_branches) and not branch_range_hit
        if line_metric["total"]:
            display_status = line_metric["status"]
        elif line_metric["waived"] and points:
            # A reviewed waiver is outside the denominator; it is not an
            # instrumentation gap and should not block the sign-off gate.
            display_status = "N/A"
        elif executable:
            display_status = "UNINSTRUMENTED"
        else:
            display_status = "N/A"
        # Source coloring follows native Verilator line points only. Branch,
        # expression and toggle evidence remains available for inspection but
        # must not promote an uninstrumented line to green or red.
        visual_status = display_status
        mappings = list(raw["source_mappings"].values())
        lines.append(
            {
                "path": path,
                "module": Path(path).stem,
                "line": line,
                "text": text,
                "domain": classify_domain(path, raw["modules"], mappings),
                "change_kinds": sorted(raw["change_kinds"]),
                "point_ids": sorted(raw["point_ids"]),
                "source_mappings": mappings,
                "executable": executable,
                "display_status": display_status,
                "visual_status": visual_status,
                "metrics": by_kind,
                "coverage_point_count": len(points),
                "waived_point_count": sum(int(point.get("waived", False)) for point in points),
                "execution_evidence": {
                    "line_coverage": "DIRECT" if line_metric["total"] else "NONE",
                    "corroborating_kinds": corroborating_kinds,
                    "corroborating_hit_kinds": corroborating_hit_kinds,
                    "controlling_branch_ranges": controlling_branches,
                    "classification": (
                        "DIRECT_LINE_COVERAGE"
                        if line_metric["total"]
                        else "BRANCH_RANGE_EXECUTED"
                        if branch_range_hit
                        else "BRANCH_RANGE_NOT_EXECUTED"
                        if branch_range_miss
                        else "INDIRECT_COVERAGE_EVIDENCE"
                        if corroborating_hit_kinds
                        else "NO_COVERAGE_EVIDENCE"
                    ),
                },
            }
        )

    status_counts: dict[str, int] = defaultdict(int)
    for line in lines:
        status_counts[line["display_status"]] += 1
    return {
        "lines": lines,
        "summary": dict(sorted(status_counts.items())),
        "deletions": deletions,
        "exclusions": exclusions,
    }


_EXECUTABLE_AST_TAGS = {
    "kBlockingAssignmentStatement": "ASSIGNMENT",
    "kContinuousAssignmentStatement": "ASSIGNMENT",
    "kNetDeclarationAssignment": "ASSIGNMENT",
    "kNonblockingAssignmentStatement": "ASSIGNMENT",
    "kProceduralContinuousAssignmentStatement": "ASSIGNMENT",
    "kNetVariableAssignment": "ASSIGNMENT",
    "kImmediateAssertionStatement": "ASSERTION",
    "kConcurrentAssertionStatement": "ASSERTION",
    "kCoverStatement": "COVER",
}
_STRUCTURAL_AST_TAGS = {
    "kActualNamedPort": "INSTANCE_CONNECTION",
    "kDataDeclaration": "DECLARATION",
    "kInstantiationBase": "MODULE_INSTANTIATION",
    "kLocalParameterDeclaration": "PARAMETER_DECLARATION",
    "kModuleInstantiation": "MODULE_INSTANTIATION",
    "kParameterDeclaration": "PARAMETER_DECLARATION",
    "kPortDeclaration": "PORT_DECLARATION",
    "kTypeDeclaration": "TYPE_DECLARATION",
}
_SYNTAX_STATUS_SEVERITY = {
    "UNCOVERED": 5,
    "PARTIAL": 4,
    "NO_RELIABLE_EVIDENCE": 3,
    "COVERED": 2,
    "STRUCTURAL": 1,
    "CONTINUOUS_DATAFLOW": 1,
    "INITIALIZATION_ONLY": 1,
    "CONTEXT": 0,
}


def _execution_category(
    node: dict[str, Any], kind: str, ast_tag: str
) -> tuple[str, str]:
    ancestors = set(map(str, node.get("ancestors", ())))
    if "kInitialStatement" in ancestors:
        return (
            "INITIALIZATION_ONLY",
            "unit is nested in a SystemVerilog initial block",
        )
    if kind == "DECISION":
        return (
            "DYNAMIC_EXECUTABLE",
            "runtime if/case decision outside initial blocks",
        )
    if ast_tag in {
        "kContinuousAssignmentStatement",
        "kNetDeclarationAssignment",
    } or ancestors.intersection(
        {"kContinuousAssignmentStatement", "kNetDeclarationAssignment"}
    ):
        return (
            "CONTINUOUS_DATAFLOW",
            "continuous net dataflow has no discrete execution event",
        )
    return (
        "DYNAMIC_EXECUTABLE",
        "procedural executable unit outside initial blocks",
    )


def _verible_syntax_tool() -> str | None:
    configured = os.environ.get("VERIBLE_VERILOG_SYNTAX")
    candidates = [
        configured,
        shutil.which("verible-verilog-syntax"),
        "/nfs/share/unitychip/bin/verible-verilog-syntax",
    ]
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return str(candidate)
    return None


def _annotate_ast_node(
    node: dict[str, Any], ancestors: tuple[str, ...] = ()
) -> dict[str, Any]:
    tag = str(node.get("tag", ""))
    children = [
        _annotate_ast_node(child, (*ancestors, tag))
        for child in node.get("children", [])
        if isinstance(child, dict)
    ]
    starts = [int(child["start"]) for child in children if int(child["start"]) >= 0]
    ends = [int(child["end"]) for child in children if int(child["end"]) >= 0]
    start = int(node.get("start", min(starts) if starts else -1))
    end = int(node.get("end", max(ends) if ends else -1))
    return {
        "tag": tag,
        "ancestors": ancestors,
        "start": start,
        "end": end,
        "text": str(node.get("text", "")),
        "children": children,
    }


def _walk_ast(node: dict[str, Any]) -> Iterable[dict[str, Any]]:
    yield node
    for child in node.get("children", []):
        yield from _walk_ast(child)


def _ast_descendant(node: dict[str, Any], tags: set[str]) -> dict[str, Any] | None:
    return next((item for item in _walk_ast(node) if item.get("tag") in tags), None)


def _offset_line(line_starts: list[int], offset: int) -> int:
    return max(1, bisect_right(line_starts, max(0, offset)))


def _ast_line_span(node: dict[str, Any], line_starts: list[int]) -> tuple[int, int] | None:
    start = int(node.get("start", -1))
    end = int(node.get("end", -1))
    if start < 0 or end < start:
        return None
    return _offset_line(line_starts, start), _offset_line(line_starts, max(start, end - 1))


def _parse_verible_ast(source_path: Path) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    tool = _verible_syntax_tool()
    if tool is None:
        return [], {
            "status": "UNAVAILABLE",
            "backend": "CONSERVATIVE_LEXER",
            "tool": None,
            "errors": ["verible-verilog-syntax not found"],
        }
    result = subprocess.run(
        [tool, "--printtree", "--export_json", str(source_path)],
        check=False,
        capture_output=True,
        text=True,
    )
    try:
        payload = json.loads(result.stdout)
        tree = payload[str(source_path)]["tree"]
    except (KeyError, TypeError, json.JSONDecodeError) as exc:
        return [], {
            "status": "ERROR",
            "backend": "CONSERVATIVE_LEXER",
            "tool": tool,
            "errors": [f"{source_path}: {exc}", result.stderr.strip()],
        }
    root = _annotate_ast_node(tree)
    return list(_walk_ast(root)), {
        "status": "PASS" if result.returncode == 0 else "RECOVERED_WITH_DIAGNOSTICS",
        "backend": "VERIBLE_JSON_AST",
        "tool": tool,
        "errors": [result.stderr.strip()] if result.stderr.strip() else [],
    }


def _strip_sv_comments(lines: list[str]) -> list[str]:
    result: list[str] = []
    in_block = False
    for source_line in lines:
        output = []
        index = 0
        while index < len(source_line):
            if in_block:
                end = source_line.find("*/", index)
                if end < 0:
                    output.append(" " * (len(source_line) - index))
                    index = len(source_line)
                else:
                    output.append(" " * (end + 2 - index))
                    index = end + 2
                    in_block = False
                continue
            if source_line.startswith("//", index):
                output.append(" " * (len(source_line) - index))
                break
            if source_line.startswith("/*", index):
                output.append("  ")
                index += 2
                in_block = True
                continue
            output.append(source_line[index])
            index += 1
        result.append("".join(output))
    return result


def _fallback_syntax_candidates(
    source: list[str], changed_lines: set[int]
) -> list[dict[str, Any]]:
    code = _strip_sv_comments(source)
    candidates: dict[tuple[str, int, int], dict[str, Any]] = {}
    for line in sorted(changed_lines):
        if not 0 < line <= len(code):
            continue
        stripped = code[line - 1].strip()
        if re.search(r"\b(?:if|case[xz]?)\s*\(", stripped):
            end = line
            balance = 0
            seen_open = False
            while end <= min(len(code), line + 40):
                for char in code[end - 1]:
                    if char == "(":
                        balance += 1
                        seen_open = True
                    elif char == ")":
                        balance -= 1
                if seen_open and balance <= 0:
                    break
                end += 1
            candidates[("DECISION", line, min(end, len(code)))] = {
                "kind": "DECISION",
                "decision_kind": "CASE" if "case" in stripped else "IF",
                "start": line,
                "end": min(end, len(code)),
                "ast_tag": "CONSERVATIVE_DECISION",
            }

        start = line
        while start > max(1, line - 40):
            previous = code[start - 2].strip()
            if previous.endswith(";") or re.fullmatch(r"(?:begin|end)\b.*", previous):
                break
            start -= 1
        end = line
        while end <= min(len(code), line + 80) and ";" not in code[end - 1]:
            end += 1
        end = min(end, len(code))
        statement = "\n".join(code[start - 1 : end])
        assignment = bool(
            "<=" in statement
            or re.search(r"\bassign\b", statement)
            or re.search(r"(?<![=!<>])=(?!=)", statement)
        )
        if assignment and ";" in statement:
            candidates[("ASSIGNMENT", start, end)] = {
                "kind": "ASSIGNMENT",
                "decision_kind": None,
                "start": start,
                "end": end,
                "ast_tag": "CONSERVATIVE_ASSIGNMENT",
            }
    return list(candidates.values())


def _syntax_candidates(
    source_path: Path,
    source: list[str],
    changed_lines: set[int],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    ordered_changed = sorted(changed_lines)
    def intersects(start, end):
        index = bisect_left(ordered_changed, start)
        return index < len(ordered_changed) and ordered_changed[index] <= end
    nodes, parser = _parse_verible_ast(source_path)
    if parser["backend"] != "VERIBLE_JSON_AST":
        return _fallback_syntax_candidates(source, changed_lines), [], parser

    raw = source_path.read_bytes()
    line_starts = [0]
    line_starts.extend(index + 1 for index, value in enumerate(raw) if value == 10)
    decision_regions: list[dict[str, int | str]] = []
    for decision_node in nodes:
        decision_tag = str(decision_node.get("tag", ""))
        if decision_tag != "kConditionalStatement" and "CaseStatement" not in decision_tag:
            continue
        decision_span = _ast_line_span(decision_node, line_starts)
        header = _ast_descendant(decision_node, {"kIfHeader", "kParenGroup"})
        header_span = _ast_line_span(header, line_starts) if header else None
        if decision_span is None or header_span is None:
            continue
        decision_regions.append(
            {
                "kind": "CASE" if "CaseStatement" in decision_tag else "IF",
                "start": decision_span[0],
                "end": decision_span[1],
                "header_start": header_span[0],
                "header_end": header_span[1],
            }
        )

    def nearest_controlling_decision(start: int, end: int) -> dict[str, int | str] | None:
        containing = [
            region
            for region in decision_regions
            if int(region["start"]) <= start and int(region["end"]) >= end
        ]
        if not containing:
            return None
        return min(
            containing,
            key=lambda region: (
                int(region["end"]) - int(region["start"]),
                -int(region["start"]),
            ),
        )

    executable: dict[tuple[str, int, int], dict[str, Any]] = {}
    structural: list[dict[str, Any]] = []
    for node in nodes:
        tag = str(node.get("tag", ""))
        span = _ast_line_span(node, line_starts)
        if span is None or not intersects(span[0], span[1]):
            continue
        if tag == "kConditionalStatement":
            header = _ast_descendant(node, {"kIfHeader"})
            header_span = _ast_line_span(header, line_starts) if header else None
            if header_span and intersects(header_span[0], header_span[1]):
                category, category_reason = _execution_category(
                    node, "DECISION", tag
                )
                key = ("DECISION", header_span[0], header_span[1])
                executable[key] = {
                    "kind": "DECISION",
                    "decision_kind": "IF",
                    "start": header_span[0],
                    "end": header_span[1],
                    "ast_tag": tag,
                    "coverage_category": category,
                    "classification_reason": category_reason,
                }
        elif "CaseStatement" in tag:
            header = _ast_descendant(node, {"kParenGroup"})
            header_span = _ast_line_span(header, line_starts) if header else None
            if header_span:
                decision_span = (span[0], header_span[1])
                if intersects(decision_span[0], decision_span[1]):
                    category, category_reason = _execution_category(
                        node, "DECISION", tag
                    )
                    key = ("DECISION", decision_span[0], decision_span[1])
                    executable[key] = {
                        "kind": "DECISION",
                        "decision_kind": "CASE",
                        "start": decision_span[0],
                        "end": decision_span[1],
                        "ast_tag": tag,
                        "coverage_category": category,
                        "classification_reason": category_reason,
                    }
        elif tag in _EXECUTABLE_AST_TAGS:
            kind = _EXECUTABLE_AST_TAGS[tag]
            category, category_reason = _execution_category(node, kind, tag)
            key = (kind, span[0], span[1])
            executable[key] = {
                "kind": kind,
                "decision_kind": None,
                "start": span[0],
                "end": span[1],
                "ast_tag": tag,
                "coverage_category": category,
                "classification_reason": category_reason,
                "controlling_decision": nearest_controlling_decision(
                    span[0], span[1]
                ),
            }
        elif tag in _STRUCTURAL_AST_TAGS:
            structural_kind = _STRUCTURAL_AST_TAGS[tag]
            if tag == "kDataDeclaration" and _ast_descendant(
                node, {"kInstantiationBase", "kModuleInstantiation"}
            ):
                structural_kind = "MODULE_INSTANTIATION"
            structural.append(
                {
                    "kind": "STRUCTURAL",
                    "structural_kind": structural_kind,
                    "start": span[0],
                    "end": span[1],
                    "ast_tag": tag,
                }
            )
    return list(executable.values()), structural, parser


def _point_identity(point: dict[str, Any]) -> tuple[Any, ...]:
    statement_range = point.get("statement_range") or {}
    return (
        str(point.get("coverage_point_id", "")),
        str(point.get("path", "")),
        int(point.get("line", 0)),
        str(point.get("kind", "")),
        str(point.get("description", "")),
        str(point.get("branch_arm", "")),
        int(statement_range.get("start", 0)),
        int(statement_range.get("end", 0)),
    )


def _dedupe_syntax_evidence(points: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    merged: dict[tuple[Any, ...], dict[str, Any]] = {}
    for point in points:
        key = _point_identity(point)
        if key not in merged:
            merged[key] = dict(point)
            continue
        row = merged[key]
        row["count"] = int(row.get("count", 0)) + int(point.get("count", 0))
        row["hit"] = bool(row.get("hit")) or bool(point.get("hit"))
        row["waived"] = bool(row.get("waived", False)) and bool(point.get("waived", False))
    return sorted(
        merged.values(),
        key=lambda point: (
            int(point.get("line", 0)),
            str(point.get("kind", "")),
            str(point.get("branch_arm", "")),
        ),
    )


def _evidence_status(points: list[dict[str, Any]]) -> str:
    eligible = [point for point in points if not point.get("waived")]
    if not eligible:
        return "NO_RELIABLE_EVIDENCE"
    hits = sum(bool(point.get("hit")) for point in eligible)
    if hits == len(eligible):
        return "COVERED"
    if hits:
        return "PARTIAL"
    return "UNCOVERED"


class _SyntaxPointIndex(list):
    """Index immutable per-file evidence; retain original order and identities."""
    def __init__(self, points):
        super().__init__(points)
        groups = defaultdict(list)
        controls = []
        for order, point in enumerate(self):
            row = (int(point.get("line", 0)), order, point)
            groups[str(point.get("kind", ""))].append(row)
            if _control_point(point):
                controls.append(row)
        self._groups = {}
        for kind, rows in groups.items():
            ordered = sorted(rows, key=lambda row: (row[0], row[1]))
            self._groups[kind] = ([row[0] for row in ordered], ordered)
        ordered = sorted(controls, key=lambda row: (row[0], row[1]))
        self._control_group = ([row[0] for row in ordered], ordered)
        self.controls = [row[2] for row in controls]

    @staticmethod
    def _query(group, start, end):
        numbers, rows = group
        found = rows[bisect_left(numbers, start):bisect_right(numbers, end)]
        return [row[2] for row in sorted(found, key=lambda row: row[1])]

    def in_lines(self, kind, start, end):
        return self._query(self._groups.get(kind, ([], [])), start, end)

    def controls_in_lines(self, start, end):
        return self._query(self._control_group, start, end)


def _points_in_lines(
    points: Iterable[dict[str, Any]], kind: str, start: int, end: int
) -> list[dict[str, Any]]:
    if isinstance(points, _SyntaxPointIndex):
        return _dedupe_syntax_evidence(points.in_lines(kind, start, end))
    return _dedupe_syntax_evidence(
        point
        for point in points
        if point.get("kind") == kind and start <= int(point.get("line", 0)) <= end
    )


def _control_point(point: dict[str, Any]) -> bool:
    if point.get("kind") == "branch":
        return True
    return (
        point.get("kind") == "line"
        and isinstance(point.get("statement_range"), dict)
        and str(point.get("description", "")).lower()
        in {"if", "elsif", "else", "then"}
    )


def _control_points_for_decision(
    points: list[dict[str, Any]], start: int, end: int
) -> list[dict[str, Any]]:
    controls = points.controls if isinstance(points, _SyntaxPointIndex) else [point for point in points if _control_point(point)]
    direct = (points.controls_in_lines(start, end) if isinstance(points, _SyntaxPointIndex)
              else [point for point in controls if start <= int(point.get("line", 0)) <= end])
    if direct:
        return _dedupe_syntax_evidence(direct)
    containing = []
    for point in controls:
        span = point.get("statement_range")
        if isinstance(span, dict) and int(span["start"]) <= end and int(span["end"]) >= start:
            containing.append(point)
    if not containing:
        return []
    minimum_width = min(
        int(point["statement_range"]["end"]) - int(point["statement_range"]["start"])
        for point in containing
    )
    return _dedupe_syntax_evidence(
        point
        for point in containing
        if int(point["statement_range"]["end"])
        - int(point["statement_range"]["start"])
        == minimum_width
    )


def _controlling_execution_points(
    points: list[dict[str, Any]],
    start: int,
    end: int,
    controlling_decision: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    if controlling_decision is None:
        return []
    controlling = []
    candidates = (points.controls_in_lines(int(controlling_decision["header_start"]),
                                          int(controlling_decision["header_end"]))
                  if isinstance(points, _SyntaxPointIndex) else points)
    for point in candidates:
        span = point.get("statement_range")
        if (
            _control_point(point)
            and isinstance(span, dict)
            and int(span["start"]) <= start
            and int(span["end"]) >= end
            and int(controlling_decision["header_start"])
            <= int(point.get("line", 0))
            <= int(controlling_decision["header_end"])
        ):
            controlling.append(point)
    if not controlling:
        return []
    minimum_width = min(
        int(point["statement_range"]["end"]) - int(point["statement_range"]["start"])
        for point in controlling
    )
    return _dedupe_syntax_evidence(
        point
        for point in controlling
        if int(point["statement_range"]["end"])
        - int(point["statement_range"]["start"])
        == minimum_width
    )


def _syntax_unit_id(path: str, kind: str, start: int, end: int) -> str:
    digest = hashlib.sha256(f"{path}:{kind}:{start}:{end}".encode()).hexdigest()[:16]
    return f"SU_{digest}"


def build_delta_syntax_model(
    delta: dict[str, Any],
    coverage_points: list[dict[str, Any]],
    modified_rtl_root: Path,
) -> dict[str, Any]:
    """Map modified RTL hunks to complete executable SystemVerilog syntax units."""
    changed_by_path: dict[str, dict[int, dict[str, Any]]] = defaultdict(dict)
    for hunk in delta.get("delta_points", []):
        if not hunk.get("eligible_for_coverage_mapping") or not hunk.get("modified_lines"):
            continue
        path = str(hunk.get("path", ""))
        modified = hunk["modified_lines"]
        for line in range(int(modified["start"]), int(modified["end"]) + 1):
            row = changed_by_path[path].setdefault(
                line,
                {
                    "point_ids": set(),
                    "change_kinds": set(),
                    "modules": set(),
                    "source_mappings": {},
                },
            )
            row["point_ids"].add(str(hunk.get("point_id", "")))
            row["change_kinds"].add(str(hunk.get("change_kind", "")))
            row["modules"].update(map(str, hunk.get("modules", [])))
            for mapping in hunk.get("source_mappings", []):
                key = (str(mapping.get("source", "")), int(mapping.get("line", 0)))
                row["source_mappings"][key] = mapping

    evidence_by_path: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for point in coverage_points:
        evidence_by_path[str(point.get("path", ""))].append(point)

    units: list[dict[str, Any]] = []
    parser_files: list[dict[str, Any]] = []
    for path, changed in sorted(changed_by_path.items()):
        source_path = modified_rtl_root.parent / path
        if not source_path.is_file():
            parser_files.append(
                {"path": path, "status": "ERROR", "backend": "NONE", "errors": ["source missing"]}
            )
            continue
        source = source_path.read_text(encoding="utf-8", errors="ignore").splitlines()
        executable, structural_candidates, parser = _syntax_candidates(
            source_path, source, set(changed)
        )
        parser_files.append({"path": path, **parser})
        path_points = _SyntaxPointIndex(evidence_by_path.get(path, []))
        ordered_changed = sorted(changed)
        claimed_changed_lines: set[int] = set()

        for candidate in sorted(
            executable, key=lambda item: (int(item["start"]), int(item["end"]), str(item["kind"]))
        ):
            start = int(candidate["start"])
            end = int(candidate["end"])
            changed_lines = ordered_changed[bisect_left(ordered_changed, start):bisect_right(ordered_changed, end)]
            if not changed_lines:
                continue
            claimed_changed_lines.update(changed_lines)
            metadata = [changed[line] for line in changed_lines]
            direct_line = _points_in_lines(path_points, "line", start, end)
            expressions = _points_in_lines(path_points, "expr", start, end)
            controlling_decision = candidate.get("controlling_decision")
            controlling = _controlling_execution_points(
                path_points,
                start,
                end,
                controlling_decision
                if isinstance(controlling_decision, dict)
                else None,
            )
            decision_branches = (
                _control_points_for_decision(path_points, start, end)
                if candidate["kind"] == "DECISION"
                else []
            )
            if decision_branches:
                primary_kind = "branch"
                primary_points = decision_branches
            elif direct_line:
                primary_kind = "line"
                primary_points = direct_line
            elif controlling:
                primary_kind = "control"
                primary_points = controlling
            elif expressions:
                primary_kind = "expr"
                primary_points = expressions
            else:
                primary_kind = "none"
                primary_points = []
            status = _evidence_status(primary_points)
            coverage_category = str(
                candidate.get("coverage_category", "DYNAMIC_EXECUTABLE")
            )
            display_status = (
                status
                if coverage_category == "DYNAMIC_EXECUTABLE"
                else coverage_category
            )
            ranges = sorted(
                {
                    (int(point["statement_range"]["start"]), int(point["statement_range"]["end"]))
                    for point in decision_branches
                    if isinstance(point.get("statement_range"), dict)
                }
            )
            context_line_numbers = sorted(
                {
                    line
                    for range_start, range_end in ranges
                    for line in range(range_start, range_end + 1)
                    if 0 < line <= len(source)
                }
            )
            context_truncated = len(context_line_numbers) > 200
            if context_truncated:
                context_line_numbers = context_line_numbers[:100] + context_line_numbers[-100:]
            mappings = [mapping for row in metadata for mapping in row["source_mappings"].values()]
            unit = {
                "unit_id": _syntax_unit_id(path, str(candidate["kind"]), start, end),
                "path": path,
                "module": Path(path).stem,
                "domain": classify_domain(
                    path,
                    {module for row in metadata for module in row["modules"]},
                    mappings,
                ),
                "kind": str(candidate["kind"]),
                "decision_kind": candidate.get("decision_kind"),
                "structural_kind": None,
                "ast_tag": str(candidate.get("ast_tag", "")),
                "coverage_category": coverage_category,
                "classification_reason": str(
                    candidate.get(
                        "classification_reason",
                        "conservative fallback keeps unit in dynamic denominator",
                    )
                ),
                "controlling_decision": controlling_decision,
                "start": start,
                "end": end,
                "changed_lines": changed_lines,
                "lines": [
                    {
                        "line": line,
                        "text": source[line - 1] if 0 < line <= len(source) else "",
                        "changed": line in changed,
                    }
                    for line in range(start, end + 1)
                ],
                "context_ranges": [
                    {"start": range_start, "end": range_end}
                    for range_start, range_end in ranges
                ],
                "context_lines": [
                    {
                        "line": line,
                        "text": source[line - 1],
                        "changed": line in changed,
                    }
                    for line in context_line_numbers
                ],
                "context_truncated": context_truncated,
                "point_ids": sorted({point_id for row in metadata for point_id in row["point_ids"]}),
                "change_kinds": sorted(
                    {change_kind for row in metadata for change_kind in row["change_kinds"]}
                ),
                "source_mappings": mappings,
                "status": display_status,
                "evidence_status": status,
                "included_in_denominator": coverage_category == "DYNAMIC_EXECUTABLE",
                "evidence": {
                    "primary_kind": primary_kind,
                    "points": primary_points,
                    "direct_line_points": direct_line,
                    "controlling_branch_points": controlling,
                    "controlling_execution_points": controlling,
                    "expression_points": expressions,
                    "toggle_points": _points_in_lines(path_points, "toggle", start, end),
                    "toggle_is_auxiliary_only": True,
                },
                "arms": [
                    {
                        "name": str(point.get("branch_arm") or point.get("description") or "branch"),
                        "status": "COVERED" if point.get("hit") else "UNCOVERED",
                        "count": int(point.get("count", 0)),
                        "statement_range": point.get("statement_range"),
                        "coverage_point_id": str(point.get("coverage_point_id", "")),
                    }
                    for point in decision_branches
                    if not point.get("waived")
                ],
            }
            units.append(unit)

        unclaimed = set(changed) - claimed_changed_lines
        def structural_candidate_for(changed_line: int) -> dict[str, Any] | None:
            candidates = [
                item
                for item in structural_candidates
                if int(item["start"]) <= changed_line <= int(item["end"])
            ]
            if not candidates:
                return None
            return min(
                candidates,
                key=lambda item: (
                    int(item["end"]) - int(item["start"]),
                    0 if item["structural_kind"] == "INSTANCE_CONNECTION" else 1,
                    int(item["start"]),
                ),
            )

        used_structural_lines: set[int] = set()
        for line in sorted(unclaimed):
            smallest = structural_candidate_for(line)
            if smallest is not None:
                start = int(smallest["start"])
                end = int(smallest["end"])
                structural_kind = str(smallest["structural_kind"])
                ast_tag = str(smallest["ast_tag"])
            else:
                start = end = line
                text = source[line - 1] if 0 < line <= len(source) else ""
                structural_kind = (
                    "CONTROL_SYNTAX"
                    if re.fullmatch(r"\s*(?:begin|end|else|endcase)\b.*", text)
                    else "UNPARSED_STRUCTURAL_CHANGE"
                )
                ast_tag = "UNPARSED"
            structural_lines = sorted(
                changed_line
                for changed_line in unclaimed
                if changed_line not in used_structural_lines
                and (
                    structural_candidate_for(changed_line) is smallest
                    if smallest is not None
                    else changed_line == line
                )
            )
            if not structural_lines:
                continue
            used_structural_lines.update(structural_lines)
            metadata = [changed[changed_line] for changed_line in structural_lines]
            mappings = [mapping for row in metadata for mapping in row["source_mappings"].values()]
            units.append(
                {
                    "unit_id": _syntax_unit_id(path, f"STRUCTURAL:{structural_kind}", start, end),
                    "path": path,
                    "module": Path(path).stem,
                    "domain": classify_domain(
                        path,
                        {module for row in metadata for module in row["modules"]},
                        mappings,
                    ),
                    "kind": "STRUCTURAL",
                    "decision_kind": None,
                    "structural_kind": structural_kind,
                    "ast_tag": ast_tag,
                    "coverage_category": "STRUCTURAL",
                    "classification_reason": "non-executable syntax is statically audited",
                    "start": start,
                    "end": end,
                    "changed_lines": structural_lines,
                    "lines": [
                        {
                            "line": source_line,
                            "text": source[source_line - 1] if 0 < source_line <= len(source) else "",
                            "changed": source_line in changed,
                        }
                        for source_line in range(start, end + 1)
                    ],
                    "context_ranges": [],
                    "context_lines": [],
                    "context_truncated": False,
                    "point_ids": sorted(
                        {point_id for row in metadata for point_id in row["point_ids"]}
                    ),
                    "change_kinds": sorted(
                        {change_kind for row in metadata for change_kind in row["change_kinds"]}
                    ),
                    "source_mappings": mappings,
                    "status": "STRUCTURAL",
                    "evidence_status": "NO_RELIABLE_EVIDENCE",
                    "included_in_denominator": False,
                    "evidence": {
                        "primary_kind": "none",
                        "points": [],
                        "toggle_is_auxiliary_only": True,
                    },
                    "arms": [],
                }
            )

    syntax_lines: dict[tuple[str, int], dict[str, Any]] = {}
    for unit in units:
        for item in unit["lines"]:
            key = (str(unit["path"]), int(item["line"]))
            row = syntax_lines.setdefault(
                key,
                {
                    "path": unit["path"],
                    "module": unit["module"],
                    "domain": unit["domain"],
                    "line": int(item["line"]),
                    "text": item["text"],
                    "changed": bool(item["changed"]),
                    "display_status": unit["status"],
                    "unit_ids": [],
                },
            )
            row["changed"] = row["changed"] or bool(item["changed"])
            row["unit_ids"].append(unit["unit_id"])
            if _SYNTAX_STATUS_SEVERITY[unit["status"]] > _SYNTAX_STATUS_SEVERITY[row["display_status"]]:
                row["display_status"] = unit["status"]

    dynamic_units = [unit for unit in units if unit["included_in_denominator"]]
    summary = {
        status: sum(unit["status"] == status for unit in dynamic_units)
        for status in ("COVERED", "PARTIAL", "UNCOVERED", "NO_RELIABLE_EVIDENCE")
    }
    hit = summary["COVERED"]
    total = len(dynamic_units)
    classification_summary = {
        category: {
            "count": sum(unit.get("coverage_category") == category for unit in units),
            "evidence": {
                evidence_status: sum(
                    unit.get("coverage_category") == category
                    and unit.get("evidence_status") == evidence_status
                    for unit in units
                )
                for evidence_status in (
                    "COVERED",
                    "PARTIAL",
                    "UNCOVERED",
                    "NO_RELIABLE_EVIDENCE",
                )
            },
        }
        for category in (
            "DYNAMIC_EXECUTABLE",
            "CONTINUOUS_DATAFLOW",
            "INITIALIZATION_ONLY",
            "STRUCTURAL",
        )
    }
    parser_status = "PASS" if parser_files and all(
        item.get("status") in {"PASS", "RECOVERED_WITH_DIAGNOSTICS"}
        for item in parser_files
    ) else "DEGRADED"
    return {
        "units": sorted(
            units, key=lambda unit: (str(unit["path"]), int(unit["start"]), str(unit["kind"]))
        ),
        "lines": sorted(syntax_lines.values(), key=lambda row: (str(row["path"]), int(row["line"]))),
        "summary": summary,
        "coverage": {
            "definition": "COMPLETE_DYNAMIC_EXECUTABLE_SYSTEMVERILOG_SYNTAX_UNITS",
            "hit": hit,
            "total": total,
            "miss": total - hit,
            "pct": 100.0 * hit / total if total else 0.0,
            "partial": summary["PARTIAL"],
            "uncovered": summary["UNCOVERED"],
            "no_reliable_evidence": summary["NO_RELIABLE_EVIDENCE"],
            "structural_change_count": sum(
                unit["kind"] == "STRUCTURAL" for unit in units
            ),
            "continuous_dataflow_count": classification_summary[
                "CONTINUOUS_DATAFLOW"
            ]["count"],
            "initialization_only_count": classification_summary[
                "INITIALIZATION_ONLY"
            ]["count"],
            "instrumentation_gap_count": summary["NO_RELIABLE_EVIDENCE"],
            "parser_status": parser_status,
        },
        "structural_changes": [unit for unit in units if unit["kind"] == "STRUCTURAL"],
        "continuous_dataflow_changes": [
            unit
            for unit in units
            if unit.get("coverage_category") == "CONTINUOUS_DATAFLOW"
        ],
        "initialization_changes": [
            unit
            for unit in units
            if unit.get("coverage_category") == "INITIALIZATION_ONLY"
        ],
        "classification_summary": classification_summary,
        "parser": {"status": parser_status, "files": parser_files},
    }


def build_domain_coverage(
    delta_lines: list[dict[str, Any]],
    coverage_points: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    line_domain = {(row["path"], row["line"]): row["domain"] for row in delta_lines}
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for point in coverage_points:
        domain = line_domain.get((point["path"], point["line"]), "其他/待归类")
        grouped[domain].append(point)
    result = []
    for domain in sorted(grouped):
        metrics = {
            kind: _metric([point for point in grouped[domain] if point["kind"] == kind])
            for kind in COVERAGE_KINDS
        }
        domain_lines = [row for row in delta_lines if row["domain"] == domain]
        modules = []
        for module in sorted({row["module"] for row in domain_lines}):
            module_lines = [row for row in domain_lines if row["module"] == module]
            module_locations = {(row["path"], row["line"]) for row in module_lines}
            module_points = [
                point
                for point in grouped[domain]
                if (point["path"], point["line"]) in module_locations
            ]
            modules.append(
                {
                    "module": module,
                    "paths": sorted({row["path"] for row in module_lines}),
                    "delta_line_count": len(module_lines),
                    "line_status_counts": {
                        status: sum(row["display_status"] == status for row in module_lines)
                        for status in ("COVERED", "UNCOVERED", "UNINSTRUMENTED", "N/A")
                    },
                    "visual_status_counts": {
                        status: sum(row["visual_status"] == status for row in module_lines)
                        for status in ("COVERED", "UNCOVERED", "UNINSTRUMENTED", "N/A")
                    },
                    "metrics": {
                        kind: _metric(
                            [point for point in module_points if point["kind"] == kind]
                        )
                        for kind in COVERAGE_KINDS
                    },
                }
            )
        result.append(
            {
                "domain": domain,
                "metrics": metrics,
                "modules": modules,
                "delta_line_count": len(domain_lines),
            }
        )
    return result


def build_delta_functional_model(
    spec: dict[str, Any] | None,
    evidence: dict[str, Any] | None,
    policy: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    if spec is None:
        return None
    feature_evidence = {
        str(item.get("fc_id", "")): item
        for item in (evidence or {}).get("functional_features", [])
    }
    checker_evidence = {
        str(item.get("checker_id", "")): item
        for item in (evidence or {}).get("semantic_checkers", [])
    }
    policy = policy or {}
    review = policy.get("feature_review", {})
    approved_ids = set(map(str, review.get("approved_feature_ids", [])))
    groups = []
    totals = {
        "VERIFIED": 0,
        "INCOMPLETE": 0,
        "FAILED": 0,
        "WAIVED": 0,
        "RTL_STIMULUS_BLOCKED": 0,
        "RTL_OBSERVABILITY_BLOCKED": 0,
    }
    for group in spec.get("feature_groups", []):
        features = []
        for feature in group.get("features", []):
            fc_id = str(feature.get("fc_id", ""))
            approved = fc_id in approved_ids
            occurrence = feature_evidence.get(fc_id, {})
            occurrence_status = str(occurrence.get("status", "NOT_RUN"))
            checkers = []
            for checker in feature.get("semantic_checkers", []):
                checker_id = str(checker.get("checker_id", ""))
                result = checker_evidence.get(checker_id, {})
                checkers.append(
                    {
                        "checker_id": checker_id,
                        "layer": str(checker.get("layer", "")),
                        "attempt_condition": str(checker.get("attempt_condition", "")),
                        "pass_condition": str(checker.get("pass_condition", "")),
                        "status": str(result.get("status", "NOT_RUN")),
                        "attempts": int(result.get("attempts", 0)),
                        "passes": int(result.get("passes", 0)),
                        "failures": int(result.get("failures", 0)),
                        "tests": list(map(str, result.get("tests", []))),
                    }
                )
            checker_statuses = {checker["status"] for checker in checkers}
            waived = bool(feature.get("waived", False))
            readiness = str(
                feature.get("verification_readiness", "ACTIVE_VERIFICATION")
            )
            blocked_implementation = readiness == "BLOCKED_IMPLEMENTATION"
            runtime_block_status = str(occurrence.get("block_status", ""))
            if runtime_block_status not in {
                "RTL_STIMULUS_BLOCKED",
                "RTL_OBSERVABILITY_BLOCKED",
            }:
                runtime_block_status = ""
            blocker_reasons = list(
                map(
                    str,
                    occurrence.get(
                        "block_reasons", occurrence.get("blocker_reasons", [])
                    )
                    or [],
                )
            )
            if blocked_implementation:
                final_status = "BLOCKED_IMPLEMENTATION"
            elif waived:
                final_status = "WAIVED"
            elif runtime_block_status:
                final_status = runtime_block_status
            elif occurrence_status == "HIT" and checker_statuses == {"PASS"}:
                final_status = "VERIFIED"
            elif "FAIL" in checker_statuses:
                final_status = "FAILED"
            else:
                final_status = "INCOMPLETE"
            totals.setdefault(final_status, 0)
            totals[final_status] += 1
            features.append(
                {
                    "fc_id": fc_id,
                    "title": str(feature.get("title", "")),
                    "spec_section": str(feature.get("spec_section", "")),
                    "occurrence": dict(feature.get("occurrence", {})),
                    "critical": bool(feature.get("critical", False)),
                    "observability": str(feature.get("observability", "UNKNOWN")),
                    "verification_readiness": readiness,
                    "occurrence_status": occurrence_status,
                    "occurrence_count": int(occurrence.get("occurrence_count", 0)),
                    "tests": list(map(str, occurrence.get("tests", []))),
                    "block_status": runtime_block_status or None,
                    "blocker_reasons": blocker_reasons,
                    "evidence_conditions": sorted(
                        {
                            str(item.get("condition", ""))
                            for item in occurrence.get("evidence", [])
                            if str(item.get("condition", ""))
                        }
                    ),
                    "final_status": final_status,
                    "delta_point_ids": list(map(str, feature.get("delta_point_ids", []))),
                    "spec_documents": list(map(str, feature.get("spec_documents", []))),
                    "source_path": feature.get("source_path"),
                    "coverage_mapping_status": str(feature.get("coverage_mapping_status", "UNKNOWN")),
                    "checkers": checkers,
                    "waiver": feature.get("waiver"),
                    "review_status": "APPROVED" if approved else "AWAITING_REVIEW",
                    "included_in_formal_denominator": (
                        approved and not waived and not blocked_implementation
                    ),
                }
            )
        groups.append(
            {
                "fg_id": str(group.get("fg_id", "")),
                "title": str(group.get("title", group.get("fg_id", ""))),
                "features": features,
            }
        )
    formal_features = [
        feature
        for group in groups
        for feature in group["features"]
        if feature["included_in_formal_denominator"]
    ]
    denominator = len(formal_features)
    verified = sum(feature["final_status"] == "VERIFIED" for feature in formal_features)
    return {
        "groups": groups,
        "summary": totals,
        "verified": verified,
        "total": denominator,
        "pct": (100.0 * verified / denominator) if denominator else 0.0,
        "candidate_count": sum(len(group["features"]) for group in groups),
        "review_status": str(review.get("status", "AWAITING_REVIEW")),
        "unapproved_feature_ids": sorted(
            feature["fc_id"]
            for group in groups
            for feature in group["features"]
            if feature["review_status"] != "APPROVED"
        ),
        "blocked_implementation_feature_ids": sorted(
            feature["fc_id"]
            for group in groups
            for feature in group["features"]
            if feature["verification_readiness"] == "BLOCKED_IMPLEMENTATION"
        ),
    }


def build_invariant_model(
    spec: dict[str, Any] | None,
    evidence: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    if spec is None:
        return []
    results = {
        str(item.get("assertion_id", "")): item
        for item in (evidence or {}).get("invariants", [])
    }
    rows = []
    for invariant in spec.get("invariants", []):
        assertion_id = str(invariant.get("assertion_id", ""))
        result = results.get(assertion_id, {})
        rows.append(
            {
                "assertion_id": assertion_id,
                "scope": str(invariant.get("scope", "")),
                "property": str(invariant.get("property", "")),
                "attempt_condition": str(invariant.get("attempt_condition", "")),
                "critical": bool(invariant.get("critical", True)),
                "status": str(result.get("status", "NOT_RUN")),
                "attempts": int(result.get("attempts", 0)),
                "passes": int(result.get("passes", 0)),
                "failures": int(result.get("failures", 0)),
            }
        )
    return rows


def threshold_results(
    metrics: dict[str, dict[str, Any]],
    thresholds: dict[str, float] | None = None,
) -> dict[str, dict[str, Any]]:
    thresholds = thresholds or DEFAULT_THRESHOLDS
    return {
        kind: {
            "threshold": float(thresholds[kind]),
            "actual": float(metrics[kind]["pct"]),
            "status": "PASS" if metrics[kind]["total"] and metrics[kind]["pct"] >= thresholds[kind] else "FAIL",
        }
        for kind in COVERAGE_KINDS
    }


def _source_relative(path_text: str) -> str | None:
    marker = "/src/main/scala/"
    if marker not in path_text:
        return None
    return "src/main/scala/" + path_text.split(marker, 1)[1]


def build_scala_deltas(
    delta: dict[str, Any],
    baseline_source_root: Path,
    modified_source_root: Path,
) -> list[dict[str, Any]]:
    associations: dict[str, dict[str, set[str]]] = defaultdict(
        lambda: {"rtl_paths": set(), "point_ids": set()}
    )
    for point in delta.get("delta_points", []):
        for mapping in point.get("source_mappings", []):
            relative = _source_relative(str(mapping.get("source", "")))
            if relative:
                associations[relative]["rtl_paths"].add(str(point.get("path", "")))
                associations[relative]["point_ids"].add(str(point.get("point_id", "")))

    result = []
    for relative, links in sorted(associations.items()):
        baseline_path = baseline_source_root / relative
        modified_path = modified_source_root / relative
        before = baseline_path.read_text(errors="ignore").splitlines() if baseline_path.is_file() else []
        after = modified_path.read_text(errors="ignore").splitlines() if modified_path.is_file() else []
        hunks = []
        for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(a=before, b=after, autojunk=False).get_opcodes():
            if tag == "equal":
                continue
            hunks.append(
                {
                    "change_kind": tag,
                    "baseline_start": i1 + 1 if i2 > i1 else None,
                    "baseline_lines": before[i1:i2],
                    "modified_start": j1 + 1 if j2 > j1 else None,
                    "modified_lines": after[j1:j2],
                }
            )
        if hunks:
            result.append(
                {
                    "path": relative,
                    "domain": classify_domain(relative, (), ({"source": str(modified_path)},)),
                    "hunks": hunks,
                    "rtl_paths": sorted(links["rtl_paths"]),
                    "delta_point_ids": sorted(links["point_ids"]),
                }
            )
    return result
