"""Acceptance-boundary tests for semantic coverage; not RTL evidence."""
import pytest
from env.bpu_commonhr_reference import CommonHRReference
from env.bpu_commonhr_coverage import collect_commonhr_bins, required_commonhr_bins, unreachable_r1_s3


def reference_samples(cycles):
    model = CommonHRReference()
    return [model.step(c) for c in cycles]


def test_nonzero_clear_required_not_just_zero_after():
    cycles = [{'reset': 1}, {'io_contextFlush': 1, 'io_bpuFlushing': 1}, {'io_bpuFlushing': 1}]
    hits = collect_commonhr_bins(cycles, reference_samples(cycles))
    assert 'clear:imli' not in hits
    assert 'clear:predPtr_flag' not in hits
    assert 'pc:retained_A_B' not in hits
    assert required_commonhr_bins('CHR-03') - hits.keys()


def test_bad_dut_result_cannot_contribute_bins():
    cycles = [{'reset': 1}, {'io_contextFlush': 1, 'io_bpuFlushing': 1}]
    samples = reference_samples(cycles)
    samples[1][1]['observe_imli'] = 7
    with pytest.raises(AssertionError):
        collect_commonhr_bins(cycles, samples)


def test_partial_pc_inventory_rejected():
    cycles = [{'reset': 1}, {'io_contextFlush': 1, 'io_bpuFlushing': 1, 'io_stageCtrl_s0_fire': 1, 'io_s0_startPc_addr': 0xa000}]
    samples = reference_samples(cycles)
    samples[1][1]['observe_histQueue_0_predStartPc_addr'] = 0xa000
    with pytest.raises(AssertionError, match='partial PC inventory'):
        collect_commonhr_bins(cycles, samples)


def test_unreachable_claim_requires_actual_wiring(tmp_path):
    assert unreachable_r1_s3(tmp_path) is None
    bpu = tmp_path / 'src/main/scala/xiangshan/frontend/bpu/Bpu.scala'
    common = bpu.parent / 'history/commonhr/CommonHR.scala'
    bpu.parent.mkdir(parents=True)
    common.parent.mkdir(parents=True)
    bpu.write_text('s3_flush := redirect.valid\nwhen(s3_flush)(s3_valid := false.B)\ns3_fire := s3_valid\nstageCtrl.s3_fire := s3_fire\ncommonHR.io.stageCtrl := stageCtrl\ncommonHR.io.redirect.valid := redirect.valid')
    common.write_text('private val r0_valid = io.redirect.valid && !contextFlush\nRegNext(r0_valid, false.B)')
    assert unreachable_r1_s3(tmp_path)['classification'] == 'UNREACHABLE_UNDER_RECORDED_TOPLEVEL'
    bpu.write_text(bpu.read_text().replace('s3_fire := s3_valid', 's3_fire := rawS3'))
    assert unreachable_r1_s3(tmp_path) is None
