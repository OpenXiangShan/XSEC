from __future__ import annotations

import ast
import hashlib
import json
import shutil
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


DEFAULT_BASELINE_COMMIT = "9929d337370ecf41925bdbfccdb6864149449b0d"
PRE_UCAGENT_ADDITIONS = (
    "src/test/python/Frontend/tests/test_backend_agent_unit.py",
    "src/test/python/Frontend/tests/test_bpu_context_flush.py",
    "src/test/python/Frontend/tests/test_bpu_coverage_closure.py",
)
SOURCE_DIRS = ("tests", "env", "scripts", "tools", "webui")
SOURCE_FILES = ("conftest.py", "Frontend_api.py", "Frontend_env.py", "Frontend.ignore", ".gitignore")


BPU_REFRESH_REVIEW: dict[str, dict[str, Any]] = {
    "tests/test_bpu_predictor_flush_whitebox.py::test_bpu_predictor_flush_whitebox": {
        "scope": "BPU_REFRESH_FULL_FRONTEND_WHITEBOX",
        "decision": "KEEP",
        "purpose": "在完整 Frontend DUT 中分别训练当前实现就绪的预测器，检查已训练状态及所属 buffer/replacer 清零、flushing 期无命中/训练/正常写、resetDone 时限、旧状态隔离、重新训练和连续刷新；缺少状态或激励时明确报告阻塞，契约失败时报告 RTL_VALIDATION_FAILED。",
        "evidence": "full-Frontend internal SRAM/register probes plus train/flush/reprobe/retrain observations",
        "functional_points": [
            "FC-BPU-FLUSH-UBTB",
            "FC-BPU-FLUSH-ABTB",
            "FC-BPU-FLUSH-MBTB",
            "FC-BPU-FLUSH-SHARED-STATE",
            "FC-BPU-FLUSH-UTAGE",
            "FC-BPU-FLUSH-TAGE",
            "FC-BPU-FLUSH-SC",
            "FC-BPU-FLUSH-ITTAGE",
            "FC-BPU-FLUSH-RAS",
        ],
    },
    "tests/test_bpu_predictor_flush_whitebox.py::test_bpu_history_context_flush_whitebox": {
        "scope": "BPU_REFRESH_FULL_FRONTEND_WHITEBOX",
        "decision": "KEEP",
        "purpose": "在完整 Frontend DUT 中训练 PHR 与 CommonHR，再检查 contextFlush 清零和 bpuFlushing 整窗隔离。",
        "evidence": "retained PHR/CommonHR registers, pointers and history queue probes",
        "functional_points": [
            "FC-BPU-FLUSH-PHR",
            "FC-BPU-FLUSH-COMMONHR",
        ],
    },
    "tests/test_bpu_context_flush.py::test_bpu_context_flush_after_fencei_and_redirect": {
        "scope": "BPU_REFRESH_DUT",
        "decision": "KEEP",
        "purpose": "在真实 Frontend DUT 上验证 fence.i/redirect 两阶段刷新、事务完成、提交恢复；with_ubtb_clear 变体还验证训练后的 uBTB useful 计数清零。",
        "evidence": "FSM transitions, commit recovery, uBTB useful counters (with_ubtb_clear)",
        "functional_points": ["FC-BPU-FLUSH-PROTOCOL", "FC-BPU-FLUSH-UBTB"],
    },
    "tests/test_bpu_context_flush.py::test_bpu_context_flush_mask_matrix_covers_control_encoding": {
        "scope": "BPU_REFRESH_DUT",
        "decision": "KEEP",
        "purpose": "在一次真实 DUT 会话中逐项校验七个 predictor flush enable 到 activeFlushMask 的编码和事务完成；不宣称各预测器内部状态已清零。",
        "evidence": "seven independent activeFlushMask values in one DUT session",
        "functional_points": ["FC-BPU-FLUSH-MASK", "FC-BPU-FLUSH-CONTROL"],
    },
    "tests/test_bpu_context_flush.py::test_bpu_context_flush_global_disable_preserves_idle_behavior": {
        "scope": "BPU_REFRESH_DUT",
        "decision": "KEEP",
        "purpose": "验证 bpuFlushEn=0 时 fence.i/redirect 不启动刷新，FSM 保持 idle 且 Frontend 继续提交。",
        "evidence": "no flush transaction, no monitor errors, commit progress",
        "functional_points": ["FC-BPU-FLUSH-CONTROL"],
    },
    "tests/test_bpu_context_flush.py::test_bpu_context_flush_latches_mask_ignores_busy_flush_and_repeats": {
        "scope": "BPU_REFRESH_DUT",
        "decision": "KEEP",
        "purpose": "验证刷新进行中新的 fence.i 不覆盖 active mask，事务结束后下一次刷新能够锁存新 mask 并恢复提交。",
        "evidence": "busy request ignored, two distinct completed transactions",
        "functional_points": ["FC-BPU-FLUSH-RECOVERY", "FC-BPU-FLUSH-PROTOCOL"],
    },
    "tests/test_api_unit.py::test_arm_bpu_context_flush_obeys_control_and_fencei_timing": {
        "scope": "HARNESS_UNIT",
        "decision": "KEEP_HARNESS_ONLY",
        "purpose": "验证 API 将控制字段、settle 周期和 fence.i 脉冲参数正确传递给 FrontendEnv；不产生 DUT 刷新证据。",
        "evidence": "fake environment call sequence",
        "functional_points": [],
    },
    "tests/test_frontend_env_unit.py::test_context_flush_configuration_drives_all_predictor_enable_ports": {
        "scope": "HARNESS_UNIT",
        "decision": "KEEP_HARNESS_ONLY",
        "purpose": "验证测试环境将八个刷新 enable 字段写入对应 DUT 边界端口；不替代真实 DUT 回归。",
        "evidence": "FakeDUTFrontend port assignment",
        "functional_points": [],
    },
    "tests/test_frontend_env_unit.py::test_bpu_flush_internal_observer_checks_fsm_and_stable_mask": {
        "scope": "HARNESS_UNIT",
        "decision": "KEEP_HARNESS_ONLY",
        "purpose": "用合成信号源验证 observer 的 FSM、稳定 mask、resetDone 和 uBTB 清零断言实现。",
        "evidence": "synthetic observer signal sequence",
        "functional_points": [],
    },
    "tests/test_frontend_env_unit.py::test_bpu_flush_observer_classifies_ubtb_forwarding_conditions": {
        "scope": "HARNESS_UNIT",
        "decision": "KEEP_HARNESS_ONLY",
        "purpose": "验证 uBTB forwarding evidence 分类器的条件计数；不产生真实 DUT 刷新覆盖。",
        "evidence": "synthetic forwarding signal sequence",
        "functional_points": [],
    },
}


def _review_for_test(relative: str, name: str) -> dict[str, Any] | None:
    # Retain old nodeids above for reading historical evidence. New tests are
    # collected once, from the document-specific files.
    if relative == "tests/test_bpu_functions.py":
        old_key = f"tests/test_bpu_context_flush.py::{name}"
        if old_key in BPU_REFRESH_REVIEW:
            return dict(BPU_REFRESH_REVIEW[old_key])
    for predictor in ("ubtb", "abtb", "mbtb", "utage", "tage", "sc", "ittage", "ras"):
        if relative == f"tests/test_{predictor}_functions.py" and name == f"test_{predictor}_train_flush_retrain":
            review = dict(BPU_REFRESH_REVIEW[
                "tests/test_bpu_predictor_flush_whitebox.py::test_bpu_predictor_flush_whitebox"
            ])
            review["functional_points"] = [f"FC-BPU-FLUSH-{predictor.upper()}"]
            return review
    for history in ("phr", "commonhr"):
        if relative == f"tests/test_{history}_functions.py" and name == f"test_{history}_state_and_downstream_isolation":
            review = dict(BPU_REFRESH_REVIEW[
                "tests/test_bpu_predictor_flush_whitebox.py::test_bpu_history_context_flush_whitebox"
            ])
            review["functional_points"] = [f"FC-BPU-FLUSH-{history.upper()}"]
            if history == 'commonhr':
                review['purpose'] = ('CommonHR v3：检查清零边沿、同拍 S0 保留、S0 当拍/S3 整窗隔离，'
                                     '允许窗口内新历史推进并验证 SC 预测直接连线。')
                review['evidence'] = ('boundary register/pointer snapshots, filtered trigger controls, '
                                      'separate S0/S3 isolation windows and SC prediction source/sink samples')
            return review
    document = Path(relative).stem.removeprefix("test_").removesuffix("_functions")
    if relative == f"tests/test_{document}_functions.py" and document in {
        "bpu", "abtb", "mbtb", "ubtb", "utage", "tage", "sc", "ittage",
        "ras", "uras", "phr", "commonhr",
    }:
        static = any(token in name for token in (
            "source_contract", "configuration_and_wiring", "optional_configuration_source",
            "bpu_connections", "global_isolation_is_implemented",
        ))
        scope = "BPU_REFRESH_SOURCE_CHECK" if static else "BPU_REFRESH_DUT"
        if "illegal_protocol_detection" in name:
            scope = "HARNESS_UNIT"
        elif "disabled_" in name or "three_mode_" in name or "enabled_generated_rtl" in name:
            scope = "BPU_REFRESH_CONFIGURATION_ACCEPTANCE"
        return {
            "scope": scope,
            "decision": "KEEP_HARNESS_ONLY" if scope == "HARNESS_UNIT" else "KEEP",
            "purpose": f"function-list/{document}.md 对应测试；逐 ID 映射见 bpu_function_test_mapping.csv。",
            "evidence": "source expression assertions" if static else "see testcase-specific assertions and run artifacts",
            # Do not turn a filename-level association into a blanket claim
            # that every functional point in that document was exercised.
            "functional_points": [],
        }
    key = f"{relative}::{name}"
    review = BPU_REFRESH_REVIEW.get(key)
    if review is not None:
        return dict(review)
    if relative == "tests/test_bpu_coverage_closure.py":
        return {
            "scope": "BPU_PREDICTION_NOT_REFRESH",
            "decision": "EXCLUDE_FROM_BPU_REFRESH_SCOPE",
            "purpose": "验证分支预测、alias、ITTAGE 目标或 RAS 深度行为，不验证 context flush 刷新策略。",
            "evidence": "architectural prediction trace only",
            "functional_points": [],
        }
    if relative == "tests/test_backend_model_unit.py" and "context_flush" in name:
        return {
            "scope": "BACKEND_MODEL_UNIT",
            "decision": "EXCLUDE_FROM_BPU_REFRESH_SCOPE",
            "purpose": "验证 backend recovery model 的 context-flush epoch 或队列行为，不驱动 BPU DUT。",
            "evidence": "pure Python BackendModel",
            "functional_points": [],
        }
    if relative == "tests/test_ucagent_delta_unit.py" and (
        "bpu" in name or "coverage" in name or "strategy" in name or "delta" in name
    ):
        return {
            "scope": "TOOLCHAIN_UNIT",
            "decision": "EXCLUDE_FROM_BPU_REFRESH_SCOPE",
            "purpose": "验证差分、覆盖率、证据绑定或报告工具链，不验证 BPU RTL 刷新行为。",
            "evidence": "pure Python/toolchain fixture",
            "functional_points": [],
        }
    return None


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _git_archive(repo: Path, commit: str, prefix: str, output: Path) -> None:
    output.mkdir(parents=True, exist_ok=True)
    archive = subprocess.Popen(
        ["git", "-C", str(repo), "archive", commit, prefix], stdout=subprocess.PIPE
    )
    try:
        subprocess.run(["tar", "-x", "-C", str(output)], stdin=archive.stdout, check=True)
    finally:
        if archive.stdout is not None:
            archive.stdout.close()
        if archive.wait() != 0:
            raise RuntimeError(f"git archive failed for {commit}")


def _copy_relative(source_root: Path, target_root: Path, relative: str) -> None:
    source = source_root / relative
    if not source.is_file():
        raise FileNotFoundError(source)
    target = target_root / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target)


def create_test_baseline(
    repo: Path,
    output: Path,
    *,
    commit: str = DEFAULT_BASELINE_COMMIT,
    current_frontend: Path | None = None,
) -> dict[str, Any]:
    """Create the pre-UCAgent source snapshot without runtime artifacts.

    The Frontend tree is not tracked in the current worktree.  The snapshot is
    therefore reconstructed from the last tracked Frontend commit plus the
    three local tests that existed before the UCAgent directory was introduced.
    """
    if output.exists() and any(output.iterdir()):
        raise FileExistsError(f"baseline output is not empty: {output}")
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="frontend-baseline-") as temp:
        temp_root = Path(temp)
        _git_archive(repo, commit, "src/test/python/Frontend", temp_root)
        archived = temp_root / "src/test/python/Frontend"
        if not archived.is_dir():
            raise FileNotFoundError("git archive did not contain Frontend")
        shutil.copytree(archived, output, dirs_exist_ok=True)

    current_frontend = current_frontend or repo / "src/test/python/Frontend"
    additions: list[dict[str, str]] = []
    for relative in PRE_UCAGENT_ADDITIONS:
        rel = relative.removeprefix("src/test/python/Frontend/")
        target = output / rel
        if not target.is_file():
            _copy_relative(current_frontend, output, rel)
        additions.append({"path": rel, "sha256": _sha256(target), "reason": "pre-UCAgent local test"})

    tracked_files = sorted(
        path.relative_to(output).as_posix()
        for path in output.rglob("*")
        if path.is_file() and not any(part == "__pycache__" for part in path.parts)
    )
    manifest = {
        "schema": "frontend-test-baseline/v1",
        "created_at": _utc_now(),
        "baseline_kind": "PRE_UCAGENT_FRONTEND_SOURCE",
        "source_repo": str(repo.resolve()),
        "source_commit": commit,
        "source_commit_date": "2026-08-06T20:07:01+08:00",
        "ucagent_cutover": "2026-08-17",
        "runtime_artifacts_included": False,
        "reconstruction": {
            "method": "git archive plus pre-UCAgent local test additions",
            "local_additions": additions,
            "uncertainty": "Frontend was not present in the current repository HEAD; the commit and additions are recorded explicitly.",
        },
        "file_count": len(tracked_files),
        "files": [{"path": rel, "sha256": _sha256(output / rel)} for rel in tracked_files],
    }
    (output / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
    return manifest


def _manifest_files(baseline: Path) -> dict[str, str]:
    path = baseline / "manifest.json"
    if path.is_file():
        data = json.loads(path.read_text())
        return {str(item["path"]): str(item["sha256"]) for item in data.get("files", [])}
    return {
        p.relative_to(baseline).as_posix(): _sha256(p)
        for p in baseline.rglob("*")
        if p.is_file() and p.name != "manifest.json"
    }


def _candidate_files(current: Path) -> list[Path]:
    roots = [current / name for name in SOURCE_DIRS] + [current / name for name in SOURCE_FILES]
    files: list[Path] = []
    for root in roots:
        if root.is_file():
            files.append(root)
        elif root.is_dir():
            files.extend(
                p for p in root.rglob("*") if p.is_file() and "__pycache__" not in p.parts
            )
    return sorted(set(files))


def _test_functions(path: Path) -> list[dict[str, str]]:
    if not path.is_file() or path.suffix != ".py":
        return []
    text = path.read_text(encoding="utf-8", errors="replace")
    try:
        tree = ast.parse(text, filename=str(path))
    except SyntaxError:
        return []
    lines = text.splitlines(keepends=True)
    rows: list[dict[str, str]] = []

    class Visitor(ast.NodeVisitor):
        def __init__(self) -> None:
            self.classes: list[str] = []

        def visit_ClassDef(self, node: ast.ClassDef) -> None:
            self.classes.append(node.name)
            self.generic_visit(node)
            self.classes.pop()

        def _record(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
            if not node.name.startswith("test_"):
                return
            first = min(
                [node.lineno, *(item.lineno for item in node.decorator_list)]
            )
            end = int(node.end_lineno or node.lineno)
            source = "".join(lines[first - 1 : end])
            qualified = ".".join([*self.classes, node.name])
            purpose = ast.get_docstring(node, clean=True) or ""
            rows.append(
                {
                    "name": qualified,
                    "sha256": hashlib.sha256(source.encode()).hexdigest(),
                    "purpose": purpose,
                }
            )

        def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
            self._record(node)

        def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
            self._record(node)

    Visitor().visit(tree)
    return sorted(rows, key=lambda row: row["name"])


def classify_tests(baseline: Path, current: Path, output: Path) -> dict[str, Any]:
    baseline_hashes = _manifest_files(baseline)
    rows = []
    for path in _candidate_files(current):
        relative = path.relative_to(current).as_posix()
        current_hash = _sha256(path)
        if relative not in baseline_hashes:
            source = "新增测试" if relative.startswith("tests/") else "新增验证环境文件"
            status = "NEW"
        elif current_hash == baseline_hashes[relative]:
            source = "原有测试" if relative.startswith("tests/") else "原有验证环境文件"
            status = "ORIGINAL"
        else:
            source = "修改测试" if relative.startswith("tests/") else "修改验证环境文件"
            status = "MODIFIED"
        rows.append({"path": relative, "status": status, "source_label": source, "sha256": current_hash})
    test_rows = [row for row in rows if row["path"].startswith("tests/")]
    testcases: list[dict[str, str]] = []
    for row in test_rows:
        relative = str(row["path"])
        current_path = current / relative
        baseline_path = baseline / relative
        baseline_functions = {
            item["name"]: item["sha256"] for item in _test_functions(baseline_path)
        }
        for item in _test_functions(current_path):
            before_sha = baseline_functions.get(item["name"])
            status = (
                "NEW"
                if before_sha is None
                else "ORIGINAL"
                if before_sha == item["sha256"]
                else "MODIFIED"
            )
            review = _review_for_test(relative, item["name"])
            testcases.append(
                {
                    "testcase_id": f"{relative}::{item['name']}",
                    "path": relative,
                    "name": item["name"],
                    "status": status,
                    "source_label": {
                        "ORIGINAL": "原有测试函数",
                        "MODIFIED": "修改测试函数",
                        "NEW": "新增测试函数",
                    }[status],
                    "sha256": item["sha256"],
                    "purpose": item.get("purpose", ""),
                    "review": review,
                }
            )
    result = {
        "schema": "frontend-test-catalog/v1",
        "created_at": _utc_now(),
        "baseline": str(baseline.resolve()),
        "current": str(current.resolve()),
        "baseline_manifest": str((baseline / "manifest.json").resolve()),
        "summary": {
            status: sum(row["status"] == status for row in rows)
            for status in ("ORIGINAL", "NEW", "MODIFIED")
        },
        "test_file_summary": {
            status: sum(row["status"] == status for row in test_rows)
            for status in ("ORIGINAL", "NEW", "MODIFIED")
        },
        "testcase_summary": {
            status: sum(row["status"] == status for row in testcases)
            for status in ("ORIGINAL", "NEW", "MODIFIED")
        },
        "files": rows,
        "tests": test_rows,
        "testcases": testcases,
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    return result
