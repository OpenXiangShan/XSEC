from __future__ import annotations

import logging
import os
import re
import sys
import tempfile
from datetime import datetime
from logging import getLogger
from pathlib import Path

import pytest

import frontend_sim
from toffee_test.reporter import set_line_coverage

_HERE = Path(__file__).resolve().parents[1]
_REPO_ROOT = _HERE.parents[3]
_DUT_BUILD_ROOT = Path(os.getenv("TB_DUT_BUILD_ROOT", str(_REPO_ROOT / "build-frontend")))
_PYLIB_PATH = frontend_sim.pylib_path()

for _path in (str(_PYLIB_PATH), str(_HERE)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from .api import api_Frontend_load_program
from .coverage_def import get_coverage_groups
from .dut_factory import create_frontend_dut, is_fake_frontend_dut
from .env_config import DEFAULT_ENV_CONFIG
from .functional_coverage import FunctionalCoverageRecorder, default_pilot_csv_path
from .frontend_env import FrontendEnv
from .logging_utils import configure_env_logging


logger = getLogger("env.fixtures")


def _data_dir() -> Path:
    p = Path(__file__).resolve().parents[1] / "data"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _funcov_dir() -> Path:
    p = Path(os.getenv("TB_FUNCOV_DIR", str(_data_dir() / "funcov")))
    p.mkdir(parents=True, exist_ok=True)
    return p


def _merge_run_functional_coverage(output_dir: Path) -> None:
    """Merge per-test functional coverage artifacts once per pytest process."""
    if os.getenv("TB_FUNCOV_MERGE", "1").strip().lower() in {"0", "false", "off"}:
        return
    raw_paths = sorted(
        p for p in output_dir.glob("*.funcov.json")
        if p.name != "merged.funcov.json"
    )
    if not raw_paths:
        return
    try:
        merged = FunctionalCoverageRecorder.merge_raw_files(
            raw_paths,
            artifact_tag="merged",
            output_dir=output_dir,
        )
        merged.write_artifacts()
        logger.info("merged functional coverage: files=%d output=%s", len(raw_paths), output_dir)
    except Exception:
        logger.exception("functional coverage merge failed")


def _check_merged_functional_coverage(output_dir: Path) -> None:
    """Apply optional group/bin thresholds to the merged report."""
    threshold = os.getenv("TB_FUNCOV_MIN_PCT", "").strip()
    required = os.getenv("TB_FUNCOV_REQUIRED_BINS", "").strip()
    if not threshold and not required:
        return
    summary = output_dir / "merged.funcov.summary.csv"
    raw = output_dir / "merged.funcov.json"
    if not summary.is_file() or not raw.is_file():
        raise AssertionError("merged functional coverage artifacts are missing")
    import csv, json
    with summary.open(newline="", encoding="utf-8") as stream:
        rows = list(csv.DictReader(stream))
    minimum = float(threshold) if threshold else 0.0
    failures = [
        f"{row['Coverage_Group']}={row['Coverage_Pct']}%"
        for row in rows
        if threshold and float(row["Coverage_Pct"]) < minimum
        and not row["Coverage_Group"].startswith("bpu_subpred_")
    ]
    if required:
        data = json.loads(raw.read_text(encoding="utf-8"))
        hits = data.get("hits", {})
        for item in required.split(","):
            item = item.strip()
            if item and int(hits.get(item, {}).get("hits", 0)) <= 0:
                failures.append(f"required bin missing: {item}")
    if failures:
        raise AssertionError("functional coverage threshold failed: " + "; ".join(failures))


def _delta_run_binding() -> dict | None:
    pair_id = os.getenv("TB_DELTA_PAIR_ID", "").strip()
    modified_build_id = os.getenv("TB_MODIFIED_BUILD_ID", "").strip()
    run_id = os.getenv("TB_DELTA_RUN_ID", "").strip()
    if not pair_id and not modified_build_id and os.getenv("TB_MODULE_RUN_ROOT"):
        return {"schema": "frontend-module-run-binding/v1",
                "run_id": Path(os.environ["TB_MODULE_RUN_ROOT"]).resolve().name,
                "source_root": os.getenv("TB_BPU_SOURCE_ROOT"),
                "baseline_dynamic_run": False,
                "static_delta": "EXCLUDED_OPTIONAL_DIAGNOSTIC"}
    if not any((pair_id, modified_build_id, run_id)):
        return None
    if not all((pair_id, modified_build_id, run_id)):
        raise AssertionError(
            "TB_DELTA_PAIR_ID, TB_MODIFIED_BUILD_ID, and TB_DELTA_RUN_ID must be set together"
        )
    return {
        "schema": "frontend-delta-run-binding/v1",
        "pair_id": pair_id,
        "modified_build_id": modified_build_id,
        "run_id": run_id,
        "baseline_dynamic_run": False,
    }


def _artifact_root_dir(request, default_dir: Path) -> Path:
    date_dir = default_dir / datetime.now().strftime("%Y%m%d")
    date_dir.mkdir(parents=True, exist_ok=True)
    return date_dir


def _is_enabled(name: str, default: str = "1") -> bool:
    raw = os.getenv(name, default).strip().lower()
    return raw not in {"0", "false", "off", "no"}


def _read_int_env(name: str, default: str) -> int:
    raw = os.getenv(name, default).strip()
    try:
        return int(raw, 0)
    except ValueError as exc:
        raise AssertionError(f"{name} must be a valid integer, got: {raw}") from exc


def _artifact_tag(request) -> str:
    tc_name = request.node.name if request is not None else "frontend"
    raw_bin = os.getenv("TB_BIN_PATH", "").strip()
    if not raw_bin:
        return tc_name
    return f"{Path(raw_bin).stem}_{tc_name}"


def _normalize_waveform_format(value: str | None) -> str:
    normalized = "" if value is None else str(value).strip().lower()
    return normalized if normalized in {"fst", "vcd", "fsdb"} else "fst"


def _waveform_format_from_dut(dut) -> str:
    if dut is None or not hasattr(dut, "GetWaveFormat"):
        return "fst"
    try:
        return _normalize_waveform_format(dut.GetWaveFormat())
    except Exception:
        return "fst"


def _waveform_path(request, default_dir: Path, *, waveform_format: str | None = None) -> Path:
    tag = _artifact_tag(request)
    raw = os.getenv("TB_WAVEFORM_PATH", "").strip()
    if raw:
        path = Path(raw.format(tc=tag))
        path.parent.mkdir(parents=True, exist_ok=True)
        return path
    wave_dir = Path(os.getenv("TB_WAVEFORM_DIR", str(_artifact_root_dir(request, default_dir))))
    wave_dir.mkdir(parents=True, exist_ok=True)
    return wave_dir / f"{tag}.{_normalize_waveform_format(waveform_format)}"


def _coverage_path(request, default_dir: Path) -> Path:
    if frontend_sim.simulator() == 'vcs':
        return Path(os.getenv('TB_COVERAGE_DIR', str(_artifact_root_dir(request, default_dir)))).resolve() / 'Frontend.vdb'
    coverage_dir = Path(os.getenv("TB_COVERAGE_DIR", str(_artifact_root_dir(request, default_dir))))
    coverage_dir.mkdir(parents=True, exist_ok=True)
    return coverage_dir / f"{_artifact_tag(request)}.dat"


def _coverage_ignore_path() -> str | None:
    raw = os.getenv("TB_LINE_COVERAGE_IGNORE", "").strip()
    if raw:
        return raw
    path = _HERE / "Frontend.ignore"
    return str(path) if path.is_file() else None


def _coverage_omit_path() -> Path | None:
    raw = os.getenv("TB_LINE_COVERAGE_OMIT", "").strip()
    path = Path(raw) if raw else _HERE / "Frontend.omit"
    return path if path.is_file() else None


def _line_ranges(lines: list[int]) -> list[str]:
    if not lines:
        return []
    ranges = []
    start = prev = lines[0]
    for line in lines[1:]:
        if line == prev + 1:
            prev = line
            continue
        ranges.append(str(start) if start == prev else f"{start}-{prev}")
        start = prev = line
    ranges.append(str(start) if start == prev else f"{start}-{prev}")
    return ranges


def _expanded_coverage_ignore_path() -> str | None:
    ignore = _coverage_ignore_path()
    omit = _coverage_omit_path()
    if omit is None:
        return ignore

    patterns = [
        line.strip()
        for line in omit.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]
    if not patterns:
        return ignore

    regexes = [re.compile(pattern) for pattern in patterns]
    lines = []
    if ignore:
        lines.extend(Path(ignore).read_text(encoding="utf-8").splitlines())
    for source in sorted((_DUT_BUILD_ROOT / "rtl").glob("*.sv")):
        matched = []
        for lineno, text in enumerate(source.read_text(errors="ignore").splitlines(), 1):
            if any(regex.search(text) for regex in regexes):
                matched.append(lineno)
        ranges = _line_ranges(matched)
        if ranges:
            lines.append(
                f"*/{_DUT_BUILD_ROOT.name}/rtl/{source.name}:{','.join(ranges)}"
            )

    tmp = tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", suffix=".ignore", prefix="frontend-line-coverage-", delete=False
    )
    with tmp:
        tmp.write("\n".join(line for line in lines if line))
        tmp.write("\n")
    return tmp.name


def _log_path(request, default_dir: Path) -> Path:
    tag = _artifact_tag(request)
    raw = os.getenv("TB_CASE_LOG_PATH", "").strip()
    if raw:
        path = Path(raw.format(tc=tag))
        path.parent.mkdir(parents=True, exist_ok=True)
        return path
    log_dir = _artifact_root_dir(request, default_dir)
    log_dir.mkdir(parents=True, exist_ok=True)
    return log_dir / f"{tag}.log"


def _attach_case_log_handler(path: Path) -> logging.Handler:
    handler = logging.FileHandler(str(path), mode="w", encoding="utf-8")
    handler.setLevel(logging.DEBUG)
    handler.setFormatter(
        logging.Formatter(
            "%(asctime)s %(levelname)-8s %(name)s:%(filename)s:%(lineno)d %(message)s"
        )
    )
    env_logger = logging.getLogger("env")
    env_logger.addHandler(handler)
    return handler


def create_dut(request):
    configure_env_logging()
    tc_name = request.node.name if request is not None else "frontend"
    data_dir = _data_dir()
    case_log_handler = None
    case_log_path = None
    if _is_enabled("TB_ENABLE_CASE_LOG", default="1"):
        case_log_path = _log_path(request, data_dir)
        case_log_handler = _attach_case_log_handler(case_log_path)
    dut = create_frontend_dut(tc_name=tc_name, dut_logger=logger)
    if (
        request is not None
        and _is_enabled("TB_ENABLE_DUT_TESTS", default="0")
        and is_fake_frontend_dut(dut)
    ):
        pytest.skip(
            "compiled Frontend DUT not found; run `make frontend` to build "
            "build-frontend/pylib/Frontend before enabling TB_ENABLE_DUT_TESTS=1"
        )
    waveform_format = _waveform_format_from_dut(dut)

    waveform = _waveform_path(request, data_dir, waveform_format=waveform_format)
    coverage = _coverage_path(request, data_dir)
    try:
        if _is_enabled("TB_ENABLE_FST_DUMP", default="1"):
            waveform.parent.mkdir(parents=True, exist_ok=True)
            dut.SetWaveform(str(waveform))
        if frontend_sim.simulator() != "vcs" and _is_enabled("TB_ENABLE_DUT_COVERAGE", default="1"):
            dut.SetCoverage(str(coverage))
        logger.info(
            "dut created: tc=%s module=%s waveform=%s coverage=%s case_log=%s",
            tc_name,
            getattr(dut, "_frontend_module_path", "fallback"),
            waveform,
            coverage,
            case_log_path,
        )
    except Exception:
        logger.exception("dut setup waveform/coverage failed: tc=%s", tc_name)
        if frontend_sim.simulator() == "vcs":
            raise

    dut._module_frontend_observations = None
    dut.reset.value = 1
    dut.clock.value = 0
    setattr(dut, "_frontend_case_log_handler", case_log_handler)
    setattr(dut, "_frontend_case_log_path", None if case_log_path is None else str(case_log_path))
    return dut


@pytest.fixture(scope="function")
def dut(request):
    dut = create_dut(request)
    coverage = _coverage_path(request, _data_dir())
    from .module_run_evidence import start_frontend, finish_frontend
    evidence = start_frontend(dut, _DUT_BUILD_ROOT, coverage=coverage,
                              waveform=_waveform_path(request, _data_dir(), waveform_format=_waveform_format_from_dut(dut)),
                              testcase=request.node.nodeid)
    if not vars(dut).get('_frontend_clock_initialized', False):
        dut.InitClock("clock")
        dut._frontend_clock_initialized = True
    groups = get_coverage_groups(dut) if _is_enabled("TB_ENABLE_TOFFEE_FUNCOV", default="1") else []
    if groups:
        dut.StepRis(lambda _: [g.sample() for g in groups])
    yield dut
    try:
        if hasattr(dut, "FlushWaveform"):
            dut.FlushWaveform()
    except Exception:
        logger.exception("dut waveform flush failed")
    for g in groups:
        try:
            g.clear()
        except Exception:
            pass
    if _is_enabled("TB_ENABLE_TOFFEE_LINE_COVERAGE", default="1") and coverage.is_file():
        ignore = _expanded_coverage_ignore_path()
        set_line_coverage(request, str(coverage), ignore=ignore)
    handler = getattr(dut, "_frontend_case_log_handler", None)
    if handler is not None:
        try:
            logging.getLogger("env").removeHandler(handler)
            handler.flush()
            handler.close()
        except Exception:
            logger.exception("dut case log handler teardown failed")
    if frontend_sim.simulator() == 'vcs':
        # $finish may exit Python. Finalize the hash-bound VDB/FSDB ledger in
        # the runner's parent, once all pytest/JUnit reports have been saved.
        if evidence is not None:
            from .module_run_evidence import write_json
            import json
            record = json.loads(evidence.read_text())
            record.update(status='PENDING_VCS_FINISH',
                          pending_observations=str(getattr(dut, '_module_frontend_observations', '') or ''),
                          coverage_scope='SESSION')
            write_json(evidence, record)
        frontend_sim.clear_vcs_callbacks(dut)
        return
    finish_error = None
    try:
        dut.Finish()
    except Exception as exc:
        finish_error = str(exc)
        raise
    finally:
        finish_frontend(evidence, observations=getattr(dut, '_module_frontend_observations', None),
                        error=finish_error)


@pytest.fixture(scope="function")
def env(dut, request):
    configure_env_logging()
    data_dir = _data_dir()
    funcov_dir = _funcov_dir()
    tag = _artifact_tag(request)
    waveform = _waveform_path(request, data_dir, waveform_format=_waveform_format_from_dut(dut))
    coverage = _coverage_path(request, data_dir)
    recorder = None
    if _is_enabled("TB_ENABLE_FUNCTIONAL_COVERAGE", default="1"):
        recorder = FunctionalCoverageRecorder.from_pilot_csv(
            default_pilot_csv_path(),
            testcase_name=request.node.name if request is not None else "frontend",
            artifact_tag=tag,
            output_dir=funcov_dir,
            waveform_path=waveform,
            line_coverage_path=coverage,
            run_binding=_delta_run_binding(),
        )
    tb = FrontendEnv(dut, event_sink=None if recorder is None else recorder.handle_event, config=DEFAULT_ENV_CONFIG)
    tb.waveform_path = str(waveform)
    tb.line_coverage_path = str(coverage)
    tb.functional_coverage = recorder
    if recorder is not None:
        recorder.attach(tb)
        dut.StepRis(lambda cycle: recorder.on_cycle(cycle, tb))
    tb.initialize(
        reset_vector=_read_int_env("TB_RESET_VECTOR", "0x80000000"),
        bare_mode=True,
        reset_cycles=20,
    )
    yield tb
    if recorder is not None:
        report = getattr(request.node, "rep_call", None)
        if report is None:
            recorder.set_checker_result("NOT_RUN", "pytest call report unavailable")
        elif report.passed:
            recorder.set_checker_result("PASS")
        elif report.skipped:
            recorder.set_checker_result("SKIP", str(report.longrepr))
        else:
            recorder.set_checker_result("FAIL", str(report.longrepr))
        recorder.write_artifacts()
        dut._module_frontend_observations = recorder.raw_path()
        if request.node.session.testsfailed == 0:
            _merge_run_functional_coverage(funcov_dir)
            _check_merged_functional_coverage(funcov_dir)


@pytest.fixture(scope="function")
def full_env(env):
    program = [0x00000013] * 64
    api_Frontend_load_program(env, program, 0x80000000)
    return env
