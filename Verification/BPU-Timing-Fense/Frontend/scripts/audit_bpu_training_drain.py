"""Strict dynamic BPU training-drain audit for SPEC v3 01 section 5.2.3.

This supplements testcase-to-point mapping with real FTQ/BPU evidence. Missing
pressure or observations are UNCOVERED; actual protocol violations are FAIL.
"""
from __future__ import annotations
import json
import sys
from pathlib import Path


def _with_generations(trace):
    """Follow actual FTQ metadata rewrites, RQ slots and cache transfers.

    Circular FTQ pointers can be reused during a long window. Latch packet
    generation at queue entry creation and cache load so a new instruction
    using an old pointer is never confused with an old pending packet.
    """
    versions, slots = {}, {}
    previous = None
    for raw in trace:
        row = dict(raw)
        if row.get("meta_write"):
            prefix = "override_" if row["prediction_override"] else "prediction_"
            identity = (row[prefix + "flag"], row[prefix + "value"])
            versions[identity] = versions.get(identity, 0) + 1
        def current(prefix):
            return versions.get((row[prefix + "flag"], row[prefix + "value"]), 0)
        for index in range(16):
            prefix = f"rq_mem_{index}_"
            identity = (row[prefix + "flag"], row[prefix + "value"])
            old_identity = None if previous is None else (previous[prefix + "flag"], previous[prefix + "value"])
            if row[prefix + "valid"] and (previous is None or not previous[prefix + "valid"] or identity != old_identity):
                slots[index] = current(prefix)
            row[prefix + "epoch"] = slots.get(index, current(prefix))
        changed = previous is None or not previous["cache_valid"] or (
            row["cache_ftq_flag"], row["cache_ftq_value"]) != (
            previous["cache_ftq_flag"], previous["cache_ftq_value"])
        refill = previous is not None and previous["rq_valid"] and previous["rq_ready"]
        if row["cache_valid"] and (changed or refill or previous["train_valid"] and previous["train_ready"]):
            generation = current("cache_ftq_")
            if refill:
                index = previous["rq_deq_value"]
                prefix = f"rq_mem_{index}_"
                if (previous[prefix + "flag"], previous[prefix + "value"]) == (row["cache_ftq_flag"], row["cache_ftq_value"]):
                    generation = previous[prefix + "epoch"]
            row["cache_ftq_epoch"] = generation
        else:
            row["cache_ftq_epoch"] = previous["cache_ftq_epoch"] if previous is not None else current("cache_ftq_")
        for lane in range(3):
            row[f"backend_{lane}_epoch"] = current(f"backend_{lane}_")
        yield row
        previous = row


def audit(run: Path) -> dict:
    transactions=[]; gaps=[]; violations=[]; maximum_rq=0; tage_conflicts=sc_conflicts=0; cache_full=window_fires=late_old_resolves=0
    window_tage_conflicts=window_sc_conflicts=0
    
    def tag(row,prefix): return (row[prefix+"flag"],row[prefix+"value"],row[prefix+"epoch"])
    def live(row):
        return {tag(row,f"rq_mem_{i}_") for i in range(16) if row.get(f"rq_mem_{i}_valid") and not row.get(f"rq_mem_{i}_flushed")}
    for path in sorted((run/"funcov").glob("test_bpu_*.funcov.json")):
        j=json.loads(path.read_text());e=j.get("bpu_flush_semantic_evidence") or {};drain=e.get("training_drain") or {};trace=list(_with_generations(drain.get("trace",[])))
        if not trace:
            if e.get("transactions"): gaps.append({"case":path.name,"reason":"training trace not exported"})
            continue
        if drain.get("missing"): gaps.append({"case":path.name,"missing":drain["missing"]})
        has_generation = "meta_write" in trace[0]
        if not has_generation: gaps.append({"case":path.name,"reason":"FTQ generation metadata unavailable"})
        for row in trace:
            rq=((row["rq_enq_flag"]*16+row["rq_enq_value"])-(row["rq_deq_flag"]*16+row["rq_deq_value"]))%32
            maximum_rq=max(maximum_rq,rq)
            cache_full+=int(bool(row["cache_valid"]))
            tage_conflicts+=int(row["train_valid"] and not row["tage_ready"])
            sc_conflicts+=int(row["train_valid"] and not row["sc_ready"])
        for start_index,start in enumerate(trace):
            if not start["context_flush"]:continue
            remaining=trace[start_index+1:]
            release=next((row for row in remaining if not row["flushing"]),None)
            if release is None:
                gaps.append({"case":path.name,"trigger":start["cycle"],"reason":"no release observed"});continue
            mask=next((tx["expected_mask"] for tx in e.get("transactions",[]) if tx["start_cycle"]<=start["cycle"]<=tx["end_cycle"]),None)
            old=live(start)
            if start["cache_valid"]:old.add(tag(start,"cache_ftq_"))
            for row in trace[max(0,start_index-8):start_index+1]:
                for lane in range(3):
                    if row.get(f"backend_{lane}_valid"):old.add(tag(row,f"backend_{lane}_"))
            # An executed reply deliberately held on the verification wire
            # carries its pre-trigger source generation. Verify its delivery
            # against the actual backend input pins, including the late cycle.
            delayed_deliveries = []
            controls = e.get("control_events", [])
            for event in controls:
                if event.get("type") != "delayed_resolve_delivery":
                    continue
                if not (event["origin_cycle"] <= start["cycle"] < event["cycle"] <= start["cycle"] + 3):
                    continue
                origin = next((source for source in controls if source.get("type") == "delayed_resolve_source"
                               and source["cycle"] == event["origin_cycle"]
                               and all(source[key] == event[key] for key in ("flag", "value", "epoch"))), None)
                if origin is None:
                    gaps.append({"case": path.name, "reason": "delayed reply origin unavailable"})
                    continue
                delayed_deliveries.append(event)
                old.add((event["flag"], event["value"], event["epoch"]))
            protected=[row for row in trace if start["cycle"]<=row["cycle"]<release["cycle"]]
            after=[row for row in trace if release["cycle"]<=row["cycle"]<=release["cycle"]+31]
            tx={"case":path.name,"mask":mask,"trigger":start["cycle"],"release":release["cycle"],"window_cycles":release["cycle"]-start["cycle"],"rq_live_at_trigger":len(live(start)),"cache_full_at_trigger":start["cache_valid"],"old_tags":sorted(old),"post_release_observed_cycles":len(after),"old_train_fires_in_window":0,"old_backend_resolves_in_window":0}
            if tx["window_cycles"]<257:violations.append({**tx,"reason":"early release"})
            if len(after)<32:gaps.append({"case":path.name,"trigger":start["cycle"],"reason":"less than 32 cycles after release"})
            for row in protected:
                fire=row["train_valid"] and row["train_ready"]
                window_tage_conflicts+=int(row["train_valid"] and not row["tage_ready"])
                window_sc_conflicts+=int(row["train_valid"] and not row["sc_ready"])
                window_fires+=int(bool(fire))
                tx["old_train_fires_in_window"]+=int(fire and tag(row,"cache_ftq_") in old)
                for lane in range(3):
                    if not row.get(f"backend_{lane}_valid", 0):
                        continue
                    direct_old = tag(row, f"backend_{lane}_") in old
                    held_old = any(event["cycle"] == row["cycle"]
                                   and (event["flag"], event["value"]) == (row[f"backend_{lane}_flag"], row[f"backend_{lane}_value"])
                                   for event in delayed_deliveries)
                    tx["old_backend_resolves_in_window"] += int(direct_old or held_old)
                for bit,signals in [(1,["ubtb_t0"]),(6,["tage_t0","tage_t1","tage_t2","tage_t3"]),(7,["sc_t0","sc_t1","sc_write"])]:
                    if mask is not None and mask&(1<<bit):
                        for signal in signals:
                            if row[signal]:violations.append({"case":path.name,"cycle":row["cycle"],"reason":"selected pipeline active in protected window","signal":signal})
            late_old_resolves+=tx["old_backend_resolves_in_window"]
            for row in after:
                if has_generation and row["train_valid"] and row["train_ready"] and tag(row,"cache_ftq_") in old:
                    violations.append({"case":path.name,"cycle":row["cycle"],"reason":"old train accepted after release","tag":tag(row,"cache_ftq_")})
                if has_generation and (live(row)&old or row["cache_valid"] and tag(row,"cache_ftq_") in old):
                    violations.append({"case":path.name,"cycle":row["cycle"],"reason":"old live packet remains after release"})
            transactions.append(tx)
    masks={tx["mask"] for tx in transactions}
    for mask in [0x19,0x1b,0x119,0x3ff]:
        if mask not in masks:gaps.append({"reason":"missing required integrated mask","mask":mask})
    for ok,reason in [(maximum_rq>=2,"ResolveQueue backlog >= 2 not exercised"),(cache_full>0,"trainCache full not exercised"),(tage_conflicts>0,"TAGE real train backpressure not exercised"),(sc_conflicts>0,"SC real train backpressure not exercised"),(window_fires>0,"real training fire within window not exercised"),(window_tage_conflicts>0,"TAGE train backpressure in protected window not exercised"),(window_sc_conflicts>0,"SC train backpressure in protected window not exercised"),(any(t["rq_live_at_trigger"] or t["cache_full_at_trigger"] for t in transactions),"no old pending training at trigger"),(late_old_resolves>0,"late old resolve after trigger not exercised")]:
        if not ok:gaps.append({"reason":reason})
    result={"status":"FAIL" if violations else "UNCOVERED" if gaps else "PASS","transactions":transactions,"metrics":{"max_resolve_queue_depth":maximum_rq,"cache_full_cycles":cache_full,"tage_conflict_cycles":tage_conflicts,"sc_conflict_cycles":sc_conflicts,"training_fires_in_window":window_fires,"tage_conflicts_in_window":window_tage_conflicts,"sc_conflicts_in_window":window_sc_conflicts,"late_old_resolves_in_window":late_old_resolves},"gaps":gaps,"violations":violations,"limits":["Default HasBpuFlush=true build only","32-cycle post-release observation; old source generations follow actual FTQ rewrites and real queue/cache loads","CommitQueue is outside SPEC 01 section 5.2.3"]}
    
    return result


def main():
    run = Path(sys.argv[1])
    output = Path(sys.argv[2]) if len(sys.argv) > 2 else run / "bpu_training_audit.json"
    result = audit(run)
    output.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps({"status": result["status"], "metrics": result["metrics"],
                      "gaps": result["gaps"], "violations": result["violations"][:12]}, indent=2))
    return 0 if result["status"] == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
