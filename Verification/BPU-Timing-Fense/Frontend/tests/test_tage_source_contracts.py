"""Supplemental static source checks, separate from dynamic proof."""
import pytest
from env.bpu_tage_proof import REQUIREMENTS, MODULE_REQUIREMENTS, BPU_REQUIREMENTS, specification_points
from env.bpu_tage_directed_scenarios import TRAINING_PAYLOAD_FIELDS


def _mark_function_points(request, points, kind):
    request.node.user_properties.extend([('function_points', ','.join(points)), ('coverage_kind', kind)])


SOURCE_CHECKS = {
    "TAGE-02": [(
        "code",
        "tage/Tage.scala",
        (
            "table.io.contextFlush.get := contextFlush",
            "table.io.bpuFlushing.get := bpuFlushing",
        ),
    )],
    "TAGE-04": [(
        "code",
        "tage/TageTable.scala",
        (
            "sram.extra_reset.get := contextFlush",
            "io.entryResetDone.get := entrySram.flatten.map(_.io.resetDone).reduce(_ && _)",
        ),
    )],
    "TAGE-08": [(
        "code",
        "tage/Tage.scala",
        ("contextFlush || (t3_usefulResetStart && !bpuFlushing)",),
    )],
    "TAGE-09": [(
        "code",
        "tage/TageTable.scala",
        ("entryWriteBuffers.foreach(_.io.contextFlush.get := contextFlush)",),
    )],
    "TAGE-10": [(
        "code",
        "tage/TageTable.scala",
        ("usefulCtrWriteBuffers.flatten.foreach(_.io.flush.get := contextFlush)",),
    )],
    "TAGE-11": [(
        "code",
        "tage/TageTable.scala",
        (
            "bufferIn.valid := (if (HasBpuFlush) writeValid && !bpuFlushing else writeValid)",
            "wayBuffer.io.enq.valid := (if (HasBpuFlush) writeValid && !bpuFlushing else writeValid)",
        ),
    )],
    "TAGE-14": [(
        "clear",
        "tage/Tage.scala",
        ("s1_startPc", "s1_foldedHist", "s1_readRespHold", "s2_startPc", "s2_tag", "s2_readResp"),
    )],
    "TAGE-15": [(
        "code",
        "tage/Tage.scala",
        ("private val s0_sramReadValid = s0_fire && (if (HasBpuFlush) !bpuFlushing else true.B)",),
    )],
    "TAGE-16": [(
        "code",
        "tage/Tage.scala",
        (
            "if (HasBpuFlush) Mux(bpuFlushing, 0.U.asTypeOf(s1_heldReadResp), s1_heldReadResp) else "
            "s1_heldReadResp",
        ),
    )],
    "TAGE-17": [(
        "code",
        "tage/Tage.scala",
        (
            "if (HasBpuFlush) Mux(bpuFlushing, 0.U.asTypeOf(s1_heldReadResp), s1_heldReadResp) else "
            "s1_heldReadResp",
        ),
    )],
    "TAGE-18": [(
        "code",
        "tage/Tage.scala",
        ("private val s0_sramReadValid = s0_fire && (if (HasBpuFlush) !bpuFlushing else true.B)",),
    )],
    "TAGE-19": [(
        "code",
        "tage/Tage.scala",
        (
            "io.stageCtrl.t0_fire && t0_hasCond && io.enable && !bpuFlushing",
            "private val t1_fire = RegNext(t0_fire, init = false.B) && (if (HasBpuFlush) !bpuFlushing else true.B)",
            "private val t2_fire = RegNext(t1_fire, init = false.B) && (if (HasBpuFlush) !bpuFlushing else true.B)",
            "private val t3_fire = RegNext(t2_fire, init = false.B) && (if (HasBpuFlush) !bpuFlushing else true.B)",
        ),
    )],
    "TAGE-20": [
        (
            "code",
            "tage/Tage.scala",
            (
                "io.stageCtrl.t0_fire && t0_hasCond && io.enable && !bpuFlushing",
                "private val t1_fire = RegNext(t0_fire, init = false.B) && (if (HasBpuFlush) !bpuFlushing else true.B)",
                "private val t2_fire = RegNext(t1_fire, init = false.B) && (if (HasBpuFlush) !bpuFlushing else true.B)",
                "private val t3_fire = RegNext(t2_fire, init = false.B) && (if (HasBpuFlush) !bpuFlushing else true.B)",
            ),
        ),
        ("clear", "tage/Tage.scala", ("t1_useMeta", "t2_useMeta", "t3_useMeta")),
    ],
    "TAGE-21": [(
        "code",
        "tage/Tage.scala",
        ("usefulResetCtr.resetZero()", "useAltOnNaVec.foreach(_.resetZero())"),
    )],
    "TAGE-22": [(
        "code",
        "tage/Tage.scala",
        (
            "io.stageCtrl.t0_fire && t0_hasCond && io.enable && !bpuFlushing",
            "private val t1_fire = RegNext(t0_fire, init = false.B) && (if (HasBpuFlush) !bpuFlushing else true.B)",
            "private val t2_fire = RegNext(t1_fire, init = false.B) && (if (HasBpuFlush) !bpuFlushing else true.B)",
            "private val t3_fire = RegNext(t2_fire, init = false.B) && (if (HasBpuFlush) !bpuFlushing else true.B)",
        ),
    )],
    "TAGE-24": [(
        "code",
        "tage/Tage.scala",
        (
            "val allEntryResetDone = tables.map(_.io.entryResetDone.get).reduce(_ && _)",
            "val allUsefulResetDone = !tables.map(_.io.usefulResetInFlight).reduce(_ || _)",
            "val contextStorageDone = allEntryResetDone && allUsefulResetDone",
            "io.resetDone.get := !bpuFlushing || (!contextFlush && contextStorageDone)",
        ),
    )],
    "TAGE-25": [(
        "code",
        "tage/TageTable.scala",
        (
            "bufferIn.valid := (if (HasBpuFlush) writeValid && !bpuFlushing else writeValid)",
            "wayBuffer.io.enq.valid := (if (HasBpuFlush) writeValid && !bpuFlushing else writeValid)",
        ),
    )],
}


@pytest.mark.parametrize("point,rules", SOURCE_CHECKS.items(), ids=list(SOURCE_CHECKS))
def test_tage_source_contract(point, rules, request):
    from env.bpu_source_contracts import check_rules

    _mark_function_points(request, [point], "source_contract")
    check_rules(rules)



def test_tage_function_point_mapping_complete():
    assert set(specification_points()) == {f'TAGE-{n:02d}' for n in REQUIREMENTS}
    assert set(MODULE_REQUIREMENTS) == set(range(1, 29)) | {30}
    assert set(BPU_REQUIREMENTS) == {29}
    assert all(REQUIREMENTS.values())


@pytest.mark.parametrize('stage,fields', TRAINING_PAYLOAD_FIELDS.items())
def test_tage_training_payload_clear_source(stage, fields, request):
    from env.bpu_source_contracts import require_clear_fields
    _mark_function_points(request, ['TAGE-19'], 'source_contract')
    require_clear_fields('tage/Tage.scala', tuple(f't{stage}_{field}' for field in fields))


@pytest.mark.parametrize('field', ['result', 's1_positions'])
def test_tage_external_input_isolation_source(field, request):
    """Supplemental consumer audit; dynamic witnesses remain mandatory."""
    import re
    from env.bpu_source_contracts import bpu_source
    _mark_function_points(request, ['TAGE-30'], 'source_contract')
    text = bpu_source('tage/Tage.scala')
    compact = re.sub(r'\s+', '', text)
    raw = 'io.fromMainBtb.' + field
    # Accept block or single-expression Scala branches, independent of
    # alias names. Reject any raw functional consumers outside this alias.
    pattern = (r'(?:private)?val(\w+)=if\(HasBpuFlush\)\{?'
               r'Mux\(bpuFlushing,0\.U\.asTypeOf\(' + re.escape(raw) + r'\),'
               + re.escape(raw) + r'\)\}?else\{?' + re.escape(raw) + r'\}?')
    match = re.search(pattern, compact)
    assert match, f'SPEC 4.4.1: {raw} has no whole-bundle receiver isolation'
    remaining = compact[:match.start()] + compact[match.end():]
    assert raw not in remaining, f'SPEC 4.4.1: raw {raw} still reaches a consumer'
    assert len(re.findall(r'\b' + re.escape(match[1]) + r'\b', text)) > 1, 'unused isolation alias'
