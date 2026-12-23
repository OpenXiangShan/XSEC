"""Synthetic observer samples verify cold-response acceptance/rejection only."""
from types import SimpleNamespace

import pytest

from env.bpu_predictor_flush_whitebox import FullFrontendPredictorFlushProbe, PredictorFlushStimulusBlocked


def edge(cycle, **values):
    return dict({'cycle': cycle, 's0_fire': 0, 's1_fire': 0, 's2_fire': 0,
                 'io_startPc_addr': 0x81000800, 's2_startPc_addr': 0x81000800,
                 'io_meta_valid': 0, 'prediction': 0,
                 **{f't{s}_fire': 0 for s in range(3)},
                 **{f'banks_{b}.io_readReq_valid': 0 for b in range(4)}}, **values)


def samples():
    return [edge(10, s0_fire=1, **{'banks_0.io_readReq_valid': 1}),
            edge(11, s1_fire=1), edge(12, s2_fire=1, io_meta_valid=1)]


def probe_with(edges):
    probe = object.__new__(FullFrontendPredictorFlushProbe)
    probe._abtb_cold_edges = edges
    return probe


def test_abtb_cold_response_uses_actual_endpoint_and_stops_at_response():
    probe = probe_with(samples() + [edge(13, t0_fire=1)])
    result = probe._assert_abtb_cold_lookup(SimpleNamespace(step=lambda n: None), 1)
    assert result['training_events'] == result['stale_hits'] == 0
    assert result['aligned_responses'] == 1 and result['edges'][-1]['cycle'] == 12


@pytest.mark.parametrize('stage', [0, 1, 2])
def test_abtb_cold_response_rejects_any_training_stage(stage):
    values = samples()
    values[1][f't{stage}_fire'] = 1
    with pytest.raises(PredictorFlushStimulusBlocked, match='training overlaps'):
        probe_with(values)._assert_abtb_cold_lookup(SimpleNamespace(step=lambda n: None), 1)


@pytest.mark.parametrize('mutation', ['no_read', 'no_response', 'wrong_pc', 'stale_hit', 'same_edge_only'])
def test_abtb_cold_response_requires_aligned_miss(mutation):
    values = samples()
    if mutation == 'no_read':
        values[0]['banks_0.io_readReq_valid'] = 0
    elif mutation == 'no_response':
        values[2]['io_meta_valid'] = 0
    elif mutation == 'wrong_pc':
        values[2]['s2_startPc_addr'] += 64
    elif mutation == 'same_edge_only':
        values[1]['s1_fire'] = 0
        values[2]['s1_fire'] = 1
    else:
        values[2]['prediction'] = 1
    with pytest.raises((PredictorFlushStimulusBlocked, AssertionError)):
        probe_with(values)._assert_abtb_cold_lookup(SimpleNamespace(step=lambda n: None), 1)
