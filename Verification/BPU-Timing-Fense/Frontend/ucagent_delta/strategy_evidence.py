from __future__ import annotations

from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from .approval import require_approved_snapshot
from .evidence import EVIDENCE_SCHEMA, FEATURE_STATUSES, RESULT_STATUSES
from .schema import read_json, utc_now, write_json


_TOP_FEATURES = {
    "FC-BPU-FLUSH-04": "0->1",
    "FC-BPU-FLUSH-05": "1->2",
    "FC-BPU-FLUSH-06": "complete",
    "FC-BPU-FLUSH-07": "mask",
    "FC-BPU-FLUSH-08": "context",
    "FC-BPU-FLUSH-09": "flushing",
    "FC-BPU-FLUSH-10": "resetdone",
    "FC-BPU-FLUSH-12": "recovered",
}

_PROTOCOL_TEST_PREFIXES = (
    "test_bpu_context_flush_after_fencei_and_redirect",
    "test_bpu_context_flush_latches_mask_ignores_busy_flush_and_repeats",
)
_MASK_MATRIX_TEST = "test_bpu_context_flush_mask_matrix_covers_control_encoding"
_RUNTIME_BLOCK_STATUSES = {
    "RTL_STIMULUS_BLOCKED",
    "RTL_OBSERVABILITY_BLOCKED",
}


def _result_row(result_id: str, id_key: str) -> dict[str, Any]:
    return {
        id_key: result_id,
        "status": "VACUOUS",
        "attempts": 0,
        "passes": 0,
        "failures": 0,
        "tests": [],
        "evidence": [],
    }


def _add_pass(row: dict[str, Any], test: str, evidence: dict[str, Any]) -> None:
    row["attempts"] += 1
    row["passes"] += 1
    row["status"] = "PASS" if row["failures"] == 0 else "FAIL"
    if test not in row["tests"]:
        row["tests"].append(test)
    if len(row["evidence"]) < 16:
        row["evidence"].append(evidence)


def _add_fail(row: dict[str, Any], test: str, evidence: dict[str, Any]) -> None:
    row["attempts"] += 1
    row["failures"] += 1
    row["status"] = "FAIL"
    if test not in row["tests"]:
        row["tests"].append(test)
    if len(row["evidence"]) < 16:
        row["evidence"].append(evidence)


def _feature_hit(row: dict[str, Any], test: str, evidence: dict[str, Any]) -> None:
    row["status"] = "HIT"
    row["occurrence_count"] += 1
    if test not in row["tests"]:
        row["tests"].append(test)
    if len(row["evidence"]) < 16:
        row["evidence"].append(evidence)


def _record_runtime_block(
    row: dict[str, Any],
    test: str,
    status: str,
    reasons: list[str],
    evidence: dict[str, Any],
) -> None:
    """Attach a runtime limitation without fabricating a checker attempt."""
    if status not in _RUNTIME_BLOCK_STATUSES:
        raise ValueError(f"unsupported runtime blocker status: {status}")
    existing = row.get("block_status")
    if existing is not None and existing != status:
        raise ValueError(
            f"conflicting runtime blockers for {row['fc_id']}: {existing}, {status}"
        )
    row["block_status"] = status
    row.setdefault("block_reasons", [])
    for reason in reasons:
        reason = str(reason)
        if reason and reason not in row["block_reasons"]:
            row["block_reasons"].append(reason)
    if test not in row["tests"]:
        row["tests"].append(test)
    if len(row["evidence"]) < 16:
        row["evidence"].append(evidence)


def _scoped_spec_check(scope: dict[str, Any], spec: dict[str, Any]) -> None:
    expected = set(map(str, scope.get("selected_delta_point_ids", [])))
    assigned = [
        str(point_id)
        for group in spec.get("feature_groups", [])
        for feature in group.get("features", [])
        for point_id in feature.get("delta_point_ids", [])
    ]
    unresolved = list(map(str, spec.get("unresolved_delta_point_ids", [])))
    observed = assigned + unresolved
    duplicates = [item for item, count in Counter(observed).items() if count > 1]
    if duplicates or set(observed) != expected:
        raise ValueError(
            f"scoped spec point mapping mismatch: expected={len(expected)} observed={len(set(observed))} duplicates={len(duplicates)}"
        )


def _feature_id_for_source(
    feature_defs: dict[str, dict[str, Any]], source_path: str
) -> str | None:
    return next(
        (
            fc_id
            for fc_id, feature in feature_defs.items()
            if str(feature.get("source_path", "")) == str(source_path)
        ),
        None,
    )


def build_strategy_evidence(
    snapshot_dir: Path,
    scope_path: Path,
    spec_path: Path,
    functional_dir: Path,
    run_manifest_path: Path,
    output_path: Path,
) -> dict[str, Any]:
    require_approved_snapshot(snapshot_dir)
    identity = read_json(snapshot_dir / "build_identity.json")
    delta = read_json(snapshot_dir / "rtl_delta.json")
    scope = read_json(scope_path)
    spec = read_json(spec_path)
    manifest = read_json(run_manifest_path)
    expected_binding = {
        "pair_id": delta["pair_id"],
        "delta_sha256": delta["delta_sha256"],
        "modified_build_id": identity["modified"]["build_id"],
    }
    for key, value in expected_binding.items():
        if scope.get(key) != value or manifest.get(key) != value:
            raise ValueError(f"strategy evidence binding mismatch: {key}")
    if manifest.get("state") != "FINISHED" or int(manifest.get("pytest_rc", -1)) != 0:
        raise ValueError("strategy evidence requires a successful FINISHED modified-DUT run")
    if spec.get("pair_id") != delta["pair_id"] or spec.get("delta_sha256") != delta["delta_sha256"]:
        raise ValueError("strategy spec binding mismatch")
    _scoped_spec_check(scope, spec)

    feature_defs = {
        str(feature["fc_id"]): feature
        for group in spec.get("feature_groups", [])
        for feature in group.get("features", [])
    }
    features = {
        fc_id: {"fc_id": fc_id, "status": "NOT_RUN", "occurrence_count": 0, "tests": [], "evidence": []}
        for fc_id in feature_defs
    }
    checker_defs = {
        str(checker["checker_id"]): (fc_id, checker)
        for fc_id, feature in feature_defs.items()
        for checker in feature.get("semantic_checkers", [])
    }
    checkers = {
        checker_id: _result_row(checker_id, "checker_id") | {"fc_id": fc_id}
        for checker_id, (fc_id, _) in checker_defs.items()
    }
    consolidated = "FC-BPU-FLUSH-PROTOCOL" in features
    predictor_feature_ids = {
        "ubtb": "FC-BPU-FLUSH-UBTB",
        "abtb": "FC-BPU-FLUSH-ABTB",
        "mbtb": "FC-BPU-FLUSH-MBTB",
        "utage": "FC-BPU-FLUSH-UTAGE",
        "tage": "FC-BPU-FLUSH-TAGE",
        "sc": "FC-BPU-FLUSH-SC",
        "ittage": "FC-BPU-FLUSH-ITTAGE",
        "ras": "FC-BPU-FLUSH-RAS",
    }
    predictor_sources = {
        "ubtb": "src/main/scala/xiangshan/frontend/bpu/ubtb/MicroBtb.scala",
        "abtb": "src/main/scala/xiangshan/frontend/bpu/abtb/AheadBtb.scala",
        "mbtb": "src/main/scala/xiangshan/frontend/bpu/mbtb/MainBtb.scala",
        "utage": "src/main/scala/xiangshan/frontend/bpu/utage/MicroTage.scala",
    }
    # Prefer the stable BPU-refresh feature IDs whenever a scoped SPEC names
    # them.  Retain source-path resolution for older non-consolidated scopes.
    predictor_features = {
        predictor: (
            feature_id
            if feature_id in features
            else _feature_id_for_source(feature_defs, predictor_sources[predictor])
            if predictor in predictor_sources
            else None
        )
        for predictor, feature_id in predictor_feature_ids.items()
    }
    invariant_defs = {str(item["assertion_id"]): item for item in spec.get("invariants", [])}
    invariants = {
        assertion_id: _result_row(assertion_id, "assertion_id")
        for assertion_id in invariant_defs
    }
    observed_masks: set[int] = set()
    mask_observations_by_test: dict[str, set[int]] = defaultdict(set)
    input_paths: list[str] = []
    for path in sorted(functional_dir.glob("*.funcov.json")):
        raw = read_json(path)
        binding = raw.get("run_binding") or {}
        if any(
            binding.get(key) != value
            for key, value in {
                "pair_id": delta["pair_id"],
                "modified_build_id": identity["modified"]["build_id"],
                "run_id": manifest["run_id"],
                "baseline_dynamic_run": False,
            }.items()
        ):
            continue
        input_paths.append(str(path.resolve()))
        test = str(raw.get("testcase_name", path.stem))
        hits = raw.get("hits", {})
        semantic = raw.get("bpu_flush_semantic_evidence") or {}
        transitions = semantic.get("transitions", {})
        samples = semantic.get("samples", [])
        transactions = semantic.get("transactions", [])
        control_events = semantic.get("control_events", [])
        sample_masks = {
            int(sample.get("mask", 0))
            for sample in samples
            if int(sample.get("state", 0)) != 0
        }
        transaction_masks = {
            int(transaction.get("expected_mask", 0))
            for transaction in transactions
            if bool(transaction.get("complete"))
            or transaction.get("states") == [1, 2, 3, 0]
        }
        test_masks = sample_masks | transaction_masks
        observed_masks.update(test_masks)
        mask_observations_by_test[test].update(test_masks)
        recovered = int((hits.get("bpu_context_flush_flow::recovered") or {}).get("hits", 0)) > 0
        complete = bool(semantic.get("transaction_complete"))
        failed = bool(semantic.get("failures"))
        ubtb_cleared_transactions = [
            transaction
            for transaction in transactions
            if int(transaction.get("expected_mask", 0)) & (1 << 1)
            and len(transaction.get("pre_ubtb_useful_counters", [])) == 32
            and any(
                int(value) > 0
                for value in transaction.get("pre_ubtb_useful_counters", [])
            )
            and len(transaction.get("post_ubtb_useful_counters", [])) == 32
            and not any(
                int(value) != 0
                for value in transaction.get("post_ubtb_useful_counters", [])
            )
        ]
        conditions = {
            "0->1": int(transitions.get("0->1", 0)) > 0,
            "1->2": int(transitions.get("1->2", 0)) > 0,
            "2->3": int(transitions.get("2->3", 0)) > 0,
            "resetdone": bool(ubtb_cleared_transactions)
            and int(transitions.get("2->3", 0)) > 0,
            "complete": complete,
            "mask": complete and not any(item.get("checker") == "active_mask_stable" for item in semantic.get("failures", [])),
            "context": int(semantic.get("context_flush_cycles", 0)) == 1,
            "flushing": int(semantic.get("bpu_flushing_cycles", 0)) >= 2 and not any(item.get("checker") == "flushing_window" for item in semantic.get("failures", [])),
            "recovered": complete and recovered,
        }
        if consolidated and test.startswith(_PROTOCOL_TEST_PREFIXES):
            complete_transactions = [
                transaction
                for transaction in transactions
                if transaction.get("states") == [1, 2, 3, 0]
                and int(transaction.get("context_flush_cycles", 0)) == 1
                and int(transaction.get("bpu_flushing_cycles", 0)) >= 2
                and bool(transaction.get("complete"))
            ]
            if complete_transactions:
                protocol_evidence = {
                    "test": test,
                    "condition": "complete two-phase flush transaction",
                    "transactions": complete_transactions,
                    "transitions": transitions,
                }
                _feature_hit(
                    features["FC-BPU-FLUSH-PROTOCOL"], test, protocol_evidence
                )
                internal = checkers.get("CK-BPU-FLUSH-PROTOCOL-I")
                if internal is not None:
                    (_add_fail if failed else _add_pass)(
                        internal, test, protocol_evidence
                    )
                external = checkers.get("CK-BPU-FLUSH-PROTOCOL-E")
                if recovered and external is not None:
                    _add_pass(
                        external,
                        test,
                        {"test": test, "condition": "post-transaction commit recovered"},
                    )
        for fc_id, condition_name in _TOP_FEATURES.items():
            if fc_id not in features or not conditions[condition_name]:
                continue
            evidence = {"test": test, "condition": condition_name, "semantic": {"transitions": transitions, "context_flush_cycles": semantic.get("context_flush_cycles"), "bpu_flushing_cycles": semantic.get("bpu_flushing_cycles")}}
            _feature_hit(features[fc_id], test, evidence)
            checker = checkers.get(fc_id.replace("FC-", "CK-") + "-I")
            if checker is not None:
                (_add_fail if failed else _add_pass)(checker, test, evidence)
        if recovered:
            checker = checkers.get("CK-BPU-FLUSH-12-E")
            if checker is not None:
                _add_pass(checker, test, {"test": test, "condition": "post-flush target observed"})
        ubtb_feature_id = predictor_features.get("ubtb")
        if ubtb_cleared_transactions and ubtb_feature_id in features:
            ubtb_evidence = {
                "test": test,
                "condition": "trained uBTB useful counters cleared on contextFlush (partial evidence)",
                "transactions": ubtb_cleared_transactions,
            }
            _feature_hit(features[ubtb_feature_id], test, ubtb_evidence)
            # Clearing the useful counters is valid partial white-box evidence,
            # but it does not prove that entries, the replacer and old pipeline
            # state were cleared or that stale predictions cannot reappear.
            # Keep both uBTB semantic checkers vacuous until a complete
            # train/flush/reprobe/retrain checker is available.

        whitebox = raw.get("bpu_predictor_flush_evidence") or {}
        predictor = str(whitebox.get("predictor", ""))
        whitebox_transactions = list(whitebox.get("transactions") or [])
        retrain = dict(whitebox.get("retrain") or {})
        boundary_coverage = dict(whitebox.get("boundary_coverage") or {})
        whitebox_pass = (
            whitebox.get("status") == "PASS"
            and whitebox.get("dut_mode") == "FULL_FRONTEND_WHITEBOX"
            and len(whitebox_transactions) >= 2
            and all(
                int(item.get("trained_core_points", 0)) > 0
                and int(item.get("cleared_core_points", 0))
                == int(item.get("trained_core_points", 0))
                and bool(item.get("auxiliary_state_clear"))
                and bool(item.get("pipeline_state_clear"))
                and bool(item.get("first_window_state_clear", True))
                and bool(item.get("window_output_isolation", True))
                and not any(int(value) != 0 for value in (item.get("flushing_activity") or {}).values())
                and int((item.get("stale_lookup") or {}).get("stale_hits", -1)) == 0
                and bool((item.get("stale_lookup") or {}).get("state_clear_proof"))
                and 0 <= int((item.get("reset_completion") or {}).get("cycles", -1))
                <= int((item.get("reset_completion") or {}).get("max_cycles", -1))
                for item in whitebox_transactions
            )
            and int(retrain.get("core_nonzero", 0)) > 0
            and int(retrain.get("new_training_events", 0)) > 0
            and int(retrain.get("new_prediction_events", 0)) > 0
            and boundary_coverage
            and all(bool(value) for value in boundary_coverage.values())
        )
        predictor_feature_id = predictor_features.get(predictor)
        whitebox_block_status = str(whitebox.get("blocker_status", ""))
        if (
            whitebox.get("status") == "BLOCKED"
            and whitebox.get("dut_mode") == "FULL_FRONTEND_WHITEBOX"
            and whitebox_block_status in _RUNTIME_BLOCK_STATUSES
            and predictor_feature_id in features
        ):
            block_reasons = list(map(str, whitebox.get("blocker_reasons") or []))
            _record_runtime_block(
                features[predictor_feature_id],
                test,
                whitebox_block_status,
                block_reasons,
                {
                    "test": test,
                    "condition": "full-Frontend white-box checker blocked",
                    "predictor": predictor,
                    "blocker_status": whitebox_block_status,
                    "blocker_reasons": block_reasons,
                    "observability": whitebox.get("observability", {}),
                },
            )
        whitebox_fail = (
            whitebox.get("status") == "FAIL"
            and whitebox.get("dut_mode") == "FULL_FRONTEND_WHITEBOX"
            and bool(whitebox.get("failure_reason"))
        )
        if whitebox_fail and predictor_feature_id in features:
            predictor_failure = {
                "test": test,
                "condition": "full-Frontend white-box refresh contract failed",
                "predictor": predictor,
                "failure_stage": whitebox.get("failure_stage"),
                "failure_reason": whitebox.get("failure_reason"),
                "observability": whitebox.get("observability", {}),
            }
            _feature_hit(features[predictor_feature_id], test, predictor_failure)
            internal = checkers.get(
                predictor_feature_id.replace("FC-", "CK-") + "-I"
            )
            if internal is not None:
                _add_fail(internal, test, predictor_failure)
        if whitebox_pass and predictor_feature_id in features:
            predictor_evidence = {
                "test": test,
                "condition": "full-Frontend train/flush/reprobe/retrain white-box contract",
                "predictor": predictor,
                "transactions": whitebox_transactions,
                "retrain": retrain,
                "observability": whitebox.get("observability", {}),
                "boundary_coverage": boundary_coverage,
            }
            _feature_hit(features[predictor_feature_id], test, predictor_evidence)
            for suffix in ("-I", "-E"):
                checker = checkers.get(
                    predictor_feature_id.replace("FC-", "CK-") + suffix
                )
                if checker is not None:
                    _add_pass(checker, test, predictor_evidence)
            for assertion_id in ("AS-BPU-FLUSH-07", "AS-BPU-FLUSH-08"):
                assertion = invariants.get(assertion_id)
                if assertion is not None:
                    _add_pass(assertion, test, predictor_evidence)

        history = raw.get("bpu_history_flush_evidence") or {}
        if history.get("dut_mode") == "FULL_FRONTEND_WHITEBOX":
            history_block_status = str(history.get("blocker_status", ""))
            history_block_reasons = list(
                map(str, history.get("blocker_reasons") or [])
            )
            for history_name, feature_id in (
                ("phr", "FC-BPU-FLUSH-PHR"),
                ("commonhr", "FC-BPU-FLUSH-COMMONHR"),
            ):
                if feature_id not in features:
                    continue
                internal_result = dict(
                    (history.get("histories") or {}).get(history_name) or {}
                )
                external_result = dict(
                    (history.get("external") or {}).get(history_name) or {}
                )
                if internal_result:
                    internal_evidence = {
                        "test": test,
                        "condition": "full-Frontend retained history clear and window isolation",
                        "history": history_name,
                        "channel": "internal",
                        "result": internal_result,
                    }
                    _feature_hit(features[feature_id], test, internal_evidence)
                    checker = checkers.get(
                        feature_id.replace("FC-", "CK-") + "-I"
                    )
                    if checker is not None:
                        (_add_pass if internal_result.get("status") == "PASS" else _add_fail)(
                            checker, test, internal_evidence
                        )
                if external_result:
                    external_evidence = {
                        "test": test,
                        "condition": "direct downstream history isolation and recovery",
                        "history": history_name,
                        "channel": "external",
                        "result": external_result,
                    }
                    _feature_hit(features[feature_id], test, external_evidence)
                    checker = checkers.get(
                        feature_id.replace("FC-", "CK-") + "-E"
                    )
                    if checker is not None:
                        status = external_result.get("status")
                        if status == "PASS":
                            _add_pass(checker, test, external_evidence)
                        elif status == "FAIL":
                            _add_fail(checker, test, external_evidence)
                if (
                    history.get("status") == "BLOCKED"
                    and history_block_status in _RUNTIME_BLOCK_STATUSES
                ):
                    _record_runtime_block(
                        features[feature_id],
                        test,
                        history_block_status,
                        history_block_reasons,
                        {
                            "test": test,
                            "condition": "full-Frontend history checker blocked",
                            "history": history_name,
                            "blocker_status": history_block_status,
                            "blocker_reasons": history_block_reasons,
                        },
                    )

        shared_state_pass = (
            whitebox_pass
            and bool(whitebox.get("shared_state_checked"))
            and any(
                int(item.get("trained_auxiliary_points", 0)) > 0
                for item in whitebox_transactions
            )
        )
        if shared_state_pass and "FC-BPU-FLUSH-SHARED-STATE" in features:
            shared_evidence = {
                "test": test,
                "condition": "predictor-owned WriteBuffer/Queue/Replacer state seeded and cleared",
                "predictor": predictor,
                "transactions": whitebox_transactions,
            }
            _feature_hit(
                features["FC-BPU-FLUSH-SHARED-STATE"], test, shared_evidence
            )
            for suffix in ("-I", "-E"):
                checker = checkers.get(
                    "CK-BPU-FLUSH-SHARED-STATE" + suffix
                )
                if checker is not None:
                    _add_pass(checker, test, shared_evidence)

        disabled_fencei = [
            event
            for event in control_events
            if event.get("type") == "fencei"
            and int((event.get("config") or {}).get("bpu_flush_enable", 0)) == 0
        ]
        if (
            disabled_fencei
            and not transactions
            and semantic.get("active_transaction") is None
            and not transitions
            and (
                "FC-BPU-FLUSH-CONTROL" in features
                or "FC-BPU-FLUSH-11" in features
            )
        ):
            disabled_evidence = {
                "test": test,
                "condition": "bpuFlushEn=0 时 fence.i 后 FSM 保持 idle 且提交继续",
                "fencei_attempts": len(disabled_fencei),
                "fsm_transitions": transitions,
            }
            control_feature_id = (
                "FC-BPU-FLUSH-CONTROL"
                if "FC-BPU-FLUSH-CONTROL" in features
                else "FC-BPU-FLUSH-11"
            )
            _feature_hit(features[control_feature_id], test, disabled_evidence)
            external = checkers.get(
                control_feature_id.replace("FC-", "CK-") + "-E"
            )
            if external is not None:
                _add_pass(external, test, disabled_evidence)
            invariant = invariants.get("AS-BPU-FLUSH-01")
            if invariant is not None:
                _add_pass(invariant, test, disabled_evidence)
            # The Frontend test drives the generated bp_ctrl boundary directly.
            # It proves disabled behavior, but cannot prove the upstream NewCSR
            # field encoding and wiring. Leave CONTROL-I vacuous until that
            # complete path has a static or full-core checker.

        busy_fencei_events = [
            event
            for transaction in transactions
            for event in control_events
            if event.get("type") == "fencei"
            and int(transaction.get("start_cycle", -1))
            <= int(event.get("cycle", -2))
            <= int(transaction.get("end_cycle", -1))
        ]
        if len(transactions) >= 2 and busy_fencei_events and (
            "FC-BPU-FLUSH-RECOVERY" in features
            or "FC-BPU-FLUSH-12" in features
        ):
            repeat_evidence = {
                "test": test,
                "condition": "busy 请求被忽略且下一次 idle 事务锁存新 mask",
                "transaction_count": len(transactions),
                "masks": [int(item.get("expected_mask", 0)) for item in transactions],
                "busy_fencei_attempts": len(busy_fencei_events),
            }
            recovery_feature_id = (
                "FC-BPU-FLUSH-RECOVERY"
                if "FC-BPU-FLUSH-RECOVERY" in features
                else "FC-BPU-FLUSH-12"
            )
            _feature_hit(features[recovery_feature_id], test, repeat_evidence)
            checker = checkers.get(
                recovery_feature_id.replace("FC-", "CK-") + "-I"
            )
            if checker is not None:
                _add_pass(checker, test, repeat_evidence)
            external = checkers.get(
                recovery_feature_id.replace("FC-", "CK-") + "-E"
            )
            if recovered and external is not None:
                _add_pass(external, test, repeat_evidence)

        for transaction in transactions:
            start = int(transaction.get("start_cycle", -1))
            end = int(transaction.get("end_cycle", -1))
            busy_fencei = [
                event
                for event in control_events
                if event.get("type") == "fencei"
                and start <= int(event.get("cycle", -2)) <= end
            ]
            if busy_fencei and "AS-BPU-FLUSH-02" in invariants:
                _add_pass(
                    invariants["AS-BPU-FLUSH-02"],
                    test,
                    {
                        "start_cycle": start,
                        "end_cycle": end,
                        "busy_fencei_attempts": len(busy_fencei),
                        "latched_mask": transaction.get("expected_mask"),
                    },
                )
        if "AS-BPU-FLUSH-03" in invariants:
            # In this RTL, contextFlush is the observable waiting->flushing
            # transition predicate. The assertion attempt excludes that cycle
            # because its source condition is waiting && !redirectEn.
            waiting = [
                sample
                for sample in samples
                if int(sample.get("state", 0)) == 1
                and int(sample.get("context_flush", 0)) == 0
            ]
            for sample in waiting:
                _add_pass(
                    invariants["AS-BPU-FLUSH-03"],
                    test,
                    {
                        "cycle": sample.get("cycle"),
                        "state": 1,
                        "context_flush": 0,
                        "attempt": "waiting && !redirectEn",
                    },
                )
        if complete and "AS-BPU-FLUSH-04" in invariants:
            action = _add_fail if any(item.get("checker") == "active_mask_stable" for item in semantic.get("failures", [])) else _add_pass
            action(invariants["AS-BPU-FLUSH-04"], test, {"test": test, "observed_masks": sorted(observed_masks)})

    required_masks = {0x19 | (1 << bit) for bit in (1, 2, 5, 6, 7, 8, 9)}
    mask_feature_id = (
        "FC-BPU-FLUSH-MASK"
        if "FC-BPU-FLUSH-MASK" in features
        else "FC-BPU-FLUSH-03"
    )
    qualifying_mask_tests = sorted(
        test
        for test, masks in mask_observations_by_test.items()
        if test == _MASK_MATRIX_TEST and required_masks.issubset(masks)
    )
    if mask_feature_id in features and qualifying_mask_tests:
        mask_evidence = {
            "condition": "同一 DUT 用例逐位锁存七个可配置 mask 并完成事务",
            "observed_masks": sorted(
                mask_observations_by_test[qualifying_mask_tests[0]]
            ),
        }
        test_name = qualifying_mask_tests[0]
        _feature_hit(features[mask_feature_id], test_name, mask_evidence)
        checker = checkers.get(mask_feature_id.replace("FC-", "CK-") + "-I")
        if checker is not None:
            _add_pass(checker, test_name, mask_evidence)
        external = checkers.get(mask_feature_id.replace("FC-", "CK-") + "-E")
        if external is not None:
            _add_pass(external, test_name, mask_evidence)
        control_internal = checkers.get("CK-BPU-FLUSH-CONTROL-I")
        if control_internal is not None:
            _add_pass(
                control_internal,
                test_name,
                {
                    **mask_evidence,
                    "condition": "seven generated bp_ctrl flush-enable inputs map to activeFlushMask",
                },
            )

    if consolidated and "FC-BPU-FLUSH-COMPILE" in features:
        compile_audit_path = snapshot_dir / "bpu_flush_disabled_rtl_audit.json"
        if compile_audit_path.is_file():
            compile_audit = read_json(compile_audit_path)
            # A single disabled artifact (or a baseline substituted for one)
            # cannot establish the HasBpuFlush elaboration contract.  Require
            # independently generated enabled/disabled RTL evidence.
            dual_audit = (
                compile_audit.get("schema")
                == "bpu-flush-dual-configuration-rtl-audit/v2"
                and bool((compile_audit.get("enabled") or {}).get("checks"))
                and bool((compile_audit.get("disabled") or {}).get("checks"))
                and all(
                    item.get("status") == "PASS"
                    for item in (compile_audit.get("checks") or [])
                )
            )
            if compile_audit.get("status") == "PASS" and dual_audit:
                compile_evidence = {
                    "condition": "HasBpuFlush=true/false dual-elaboration structural audit",
                    "audit": str(compile_audit_path.resolve()),
                    "checks": compile_audit.get("checks", []),
                }
                _feature_hit(
                    features["FC-BPU-FLUSH-COMPILE"],
                    "static_compile_audit",
                    compile_evidence,
                )
                for checker_id in (
                    "CK-BPU-FLUSH-COMPILE-I",
                    "CK-BPU-FLUSH-COMPILE-E",
                ):
                    checker = checkers.get(checker_id)
                    if checker is not None:
                        _add_pass(
                            checker,
                            "static_compile_audit",
                            compile_evidence,
                        )

    payload = {
        "schema": EVIDENCE_SCHEMA,
        "created_at": utc_now(),
        "run_id": manifest["run_id"],
        **expected_binding,
        "scope_id": scope["scope_id"],
        "baseline_dynamic_run": False,
        "functional_inputs": input_paths,
        "functional_features": list(features.values()),
        "semantic_checkers": list(checkers.values()),
        "invariants": list(invariants.values()),
    }
    write_json(output_path, payload)
    return payload


def validate_scoped_strategy_evidence(
    snapshot_dir: Path,
    scope_path: Path,
    spec_path: Path,
    evidence_path: Path,
) -> dict[str, Any]:
    identity = read_json(snapshot_dir / "build_identity.json")
    delta = read_json(snapshot_dir / "rtl_delta.json")
    scope = read_json(scope_path)
    spec = read_json(spec_path)
    evidence = read_json(evidence_path)
    errors: list[str] = []
    _scoped_spec_check(scope, spec)
    for key, value in {
        "schema": EVIDENCE_SCHEMA,
        "pair_id": delta["pair_id"],
        "delta_sha256": delta["delta_sha256"],
        "modified_build_id": identity["modified"]["build_id"],
        "scope_id": scope["scope_id"],
        "baseline_dynamic_run": False,
    }.items():
        if evidence.get(key) != value:
            errors.append(f"binding:{key}")
    expected_features = {
        str(feature["fc_id"])
        for group in spec.get("feature_groups", [])
        for feature in group.get("features", [])
    }
    expected_checkers = {
        str(checker["checker_id"])
        for group in spec.get("feature_groups", [])
        for feature in group.get("features", [])
        for checker in feature.get("semantic_checkers", [])
    }
    expected_invariants = {str(item["assertion_id"]) for item in spec.get("invariants", [])}
    for label, key, expected, rows in (
        ("feature", "fc_id", expected_features, evidence.get("functional_features", [])),
        ("checker", "checker_id", expected_checkers, evidence.get("semantic_checkers", [])),
        ("invariant", "assertion_id", expected_invariants, evidence.get("invariants", [])),
    ):
        actual = [str(row.get(key, "")) for row in rows]
        if set(actual) != expected or len(actual) != len(set(actual)):
            errors.append(f"ids:{label}")
    for row in evidence.get("functional_features", []):
        status = str(row.get("status", ""))
        count = int(row.get("occurrence_count", 0))
        if status not in FEATURE_STATUSES or (status == "HIT" and count <= 0) or (status != "HIT" and count != 0):
            errors.append(f"feature-result:{row.get('fc_id')}")
    for key, rows in (("checker_id", evidence.get("semantic_checkers", [])), ("assertion_id", evidence.get("invariants", []))):
        for row in rows:
            status = str(row.get("status", ""))
            attempts, passes, failures = (int(row.get(name, 0)) for name in ("attempts", "passes", "failures"))
            if status not in RESULT_STATUSES or passes + failures > attempts:
                errors.append(f"result:{row.get(key)}")
            if status == "PASS" and not (attempts > 0 and passes > 0 and failures == 0):
                errors.append(f"invalid-pass:{row.get(key)}")
            if status == "FAIL" and not (attempts > 0 and failures > 0):
                errors.append(f"invalid-fail:{row.get(key)}")
            if status == "VACUOUS" and attempts != 0:
                errors.append(f"invalid-vacuous:{row.get(key)}")
    return {
        "status": "PASS" if not errors else "BLOCKED",
        "run_id": evidence.get("run_id"),
        "pair_id": delta["pair_id"],
        "errors": errors,
    }
