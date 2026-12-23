from __future__ import annotations

from typing import Any

from .schema import SCHEMA_VERSION, utc_now


def _contains_sequence(container: list[str], candidate: list[str]) -> bool:
    if not candidate or len(candidate) > len(container):
        return False
    width = len(candidate)
    return any(container[index : index + width] == candidate for index in range(len(container) - width + 1))


def _can_rebase(previous: dict[str, Any], current: dict[str, Any]) -> bool:
    if previous.get("path") != current.get("path"):
        return False
    before_old = list(previous.get("before_units", []))
    after_old = list(previous.get("after_units", []))
    before_new = list(current.get("before_units", []))
    after_new = list(current.get("after_units", []))
    before_matches = not before_old or _contains_sequence(before_new, before_old)
    after_matches = not after_old or _contains_sequence(after_new, after_old)
    return before_matches and after_matches


def build_impact(current: dict[str, Any], previous: dict[str, Any] | None) -> dict[str, Any]:
    current_points = {item["point_id"]: item for item in current["delta_points"]}
    previous_points = {
        item["point_id"]: item for item in (previous or {}).get("delta_points", [])
    }
    reused = sorted(set(current_points) & set(previous_points))
    unmatched_current = sorted(set(current_points) - set(previous_points))
    unmatched_previous = sorted(set(previous_points) - set(current_points))
    rebased: list[dict[str, str]] = []
    rebased_previous: set[str] = set()
    for previous_id in unmatched_previous:
        candidates = [
            current_id
            for current_id in unmatched_current
            if _can_rebase(previous_points[previous_id], current_points[current_id])
        ]
        if len(candidates) != 1:
            continue
        current_id = candidates[0]
        rebased.append(
            {
                "previous_point_id": previous_id,
                "current_point_id": current_id,
                "relationship": "PREVIOUS_CHANGE_CONTAINED_IN_CURRENT_HUNK",
                "asset_policy": "REUSE_AS_CANDIDATE_AND_REANALYZE_CURRENT_POINT",
            }
        )
        rebased_previous.add(previous_id)
    added = unmatched_current
    retired = sorted(set(unmatched_previous) - rebased_previous)
    affected_modules = sorted(
        {
            module
            for point_id in added + retired
            for module in (current_points.get(point_id) or previous_points.get(point_id) or {}).get(
                "modules", []
            )
        }
    )
    modified_changed = bool(previous) and (
        previous.get("modified_build_id") != current.get("modified_build_id")
    )
    return {
        "schema": SCHEMA_VERSION,
        "created_at": utc_now(),
        "previous_pair_id": previous.get("pair_id") if previous else None,
        "current_pair_id": current["pair_id"],
        "reused_delta_point_ids": reused,
        "rebased_delta_points": rebased,
        "new_delta_point_ids": added,
        "retired_delta_point_ids": retired,
        "affected_modules": affected_modules,
        "static_assets_reusable": bool(previous),
        "static_asset_policy": "exact IDs reuse; rebased points require semantic reanalysis",
        "dynamic_results_reusable": not modified_changed if previous else False,
        "dynamic_result_policy": (
            "STALE_DIFFERENT_MODIFIED_BUILD"
            if modified_changed
            else "SAME_MODIFIED_BUILD" if previous else "NO_PREVIOUS_BUILD"
        ),
        "required_actions": {
            "regenerate_for_new_points": added,
            "review_retired_points": retired,
            "rerun_targeted_modules": affected_modules if modified_changed else [],
            "signoff_requires_full_modified_regression": bool(modified_changed),
        },
    }
