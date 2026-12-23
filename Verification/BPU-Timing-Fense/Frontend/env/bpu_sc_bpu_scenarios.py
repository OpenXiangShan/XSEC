"""SC mask isolation through the real BPU controller and production ports."""
from __future__ import annotations

from .bpu_rtl_dut import ModuleDut
from .bpu_sc_observations import ScTopology
from .bpu_sc_scenarios import PC, training


def make_bpu_sc_dut(directory):
    topology = ScTopology()
    needed = {name for m in topology.memories for name in (m.bitmap, m.word)}
    needed.update(topology.name(p) for p in topology.paths(
        r'(?:scThreshold_\d+_value|t1_writeThresVec_\d+_value|t1_writeValid|t0_fire|s0_fire|io_contextFlush|io_bpuFlushing|.*writeBuffer_\d+\.(?:dirty|shadowValid)_\d+_\d+|.*\.io_(?:predictReadReq_valid|trainReadReq_valid|update_valid))'))
    needed.update(topology.name(p) for p in topology.paths(
        r'(?:io_(?:mbtbResult_.*|providerTakenCtrs_.*|stageCtrl_s[012]_fire|resetDone)|s2_(?:hitMask_.*|wayIdx_.*|providerValid_.*|providerCtr_.*)|metaTage(?:Pred(?:Valid)?|Ctr)Reg_.*)'))
    for m in topology.memories:
        raw = m.path.rsplit('.', 1)[0]
        for pin in ('RW0_en', 'RW0_wmode', 'RW0_addr', 'RW0_wdata', 'RW0_wmask'):
            if raw + '.' + pin in topology.signals:
                needed.add(topology.name(raw + '.' + pin))
        needed.add(topology.name(m.root + '._resetState'))
    observations = {}
    for name in needed:
        width, expression = topology.observations[name]
        observations[name] = (width, expression.replace('subject.', 'subject.sc.')
                              if expression.startswith('@') else 'sc.' + expression)
    for name, width, path in (
        ('state', 2, 'fc.flushState'), ('mask', 10, '_fc_io_activeFlushMask'),
        ('context', 1, '_fc_io_contextFlush'), ('window', 1, '_fc_io_bpuFlushing'),
        ('sram_ready', 1, 'sramResetDone'), ('override', 1, 's3_override'),
        ('mbtb_window', 1, 'mbtb.io_bpuFlushing'), ('tage_window', 1, 'tage.io_bpuFlushing'),
        ('mbtb_context', 1, 'mbtb.io_contextFlush'), ('tage_context', 1, 'tage.io_contextFlush')):
        observations['sc_bpu_' + name] = (width, path)
    dut = ModuleDut('Bpu', directory, observations, build_root=topology.build_root,
                    probe_inputs={'probe_memory_row': 7})
    topology.save(directory)
    return dut, topology


def _training(dut, *, bank=0, way=0, taken=1):
    event = {'io_fromFtq_train_valid': 1}
    for name, value in training(pc=PC + bank, way=way, taken=taken).items():
        if name.startswith('io_train_'):
            event['io_fromFtq_train_bits_' + name.removeprefix('io_train_')] = value
    for name in dut.inputs:
        if name.startswith('io_fromFtq_train_bits_startPcVec_'):
            event[name] = PC + bank
    return event


def run_bpu_case(bundle, active, evidence):
    dut, topology = bundle
    read = topology.read
    config = {'io_ctrl_bpuFlushEn': 1, 'io_ctrl_ubtbFlushEnable': 1,
              'io_ctrl_scFlushEnable': 0, 'io_ctrl_scEnable': 1,
              'io_ctrl_tageEnable': 1, 'io_resetVector_addr': PC}
    expected = None
    counters = {'global_window': 0, 'context': 0, 'lookup': 0, 'training': 0, 'write': 0}
    threshold_paths = topology.paths(r'scThreshold_\d+_value')
    flags = topology.paths(r'.*writeBuffer_\d+\.(?:dirty|shadowValid)_\d+_\d+')
    with dut.session() as session:
        def step(event=None, monitor=False):
            before, after = session.step(config | (event or {}))
            if not monitor:
                return before, after
            evidence.check('unselected_SC_flush_inputs_zero',
                           read(before, 'io_contextFlush') == read(before, 'io_bpuFlushing') == 0)
            evidence.check('unselected_SC_no_reset_scan', all(read(before, m.root + '._resetState') == 0 for m in topology.memories))
            if before['sc_bpu_context']:
                counters['context'] += 1
            if before['sc_bpu_window']:
                counters['global_window'] += 1
                evidence.check('real_other_predictor_mask_latched', before['sc_bpu_mask'] == 0x1B)
                counters['lookup'] += read(before, 's0_fire')
                counters['training'] += read(before, 't0_fire')
            for i, path in enumerate(threshold_paths):
                old = read(before, path)
                want = read(before, f't1_writeThresVec_{i}_value') if read(before, 't1_writeValid') else old
                evidence.check(path + ':only_ordinary_update', read(after, path) == want)
            if expected is not None:
                for m in topology.memories:
                    raw = m.path.rsplit('.', 1)[0]
                    if not (read(before, raw + '.RW0_en') and read(before, raw + '.RW0_wmode')):
                        continue
                    row, value = read(before, raw + '.RW0_addr'), read(before, raw + '.RW0_wdata')
                    mask_path = raw + '.RW0_wmask'
                    mask = (1 << m.width) - 1
                    if mask_path in topology.signals:
                        bits = read(before, mask_path)
                        lanes = topology.widths[mask_path]
                        lane_width = m.width // lanes
                        mask = sum(((1 << lane_width) - 1) << (lane * lane_width)
                                   for lane in range(lanes) if bits & (1 << lane))
                    expected[m.path][row] = (expected[m.path][row] & ~mask) | (value & mask)
                    counters['write'] += int(bool(before['sc_bpu_window']))
            return before, after

        def words(monitor=False):
            values = {m.path: [] for m in topology.memories}
            for row in range(topology.rows):
                _, sample = step({'probe_memory_row': row}, monitor=monitor)
                for m in topology.memories:
                    values[m.path].append(sample[m.word])
            return values

        step({'reset': 1})
        step({'reset': 1})
        for _ in range(4096):
            _, sample = step()
            if sample['sc_bpu_sram_ready']:
                break
        else:
            evidence.precondition('BPU_power_on_scan_completed', False)
        initial_thresholds = {p: read(sample, p) for p in threshold_paths}
        for bank in range(2):
            for way in range(8):
                # ready is combinational in the actual request and can drop
                # when that request creates a bank conflict. Hold the entire
                # Decoupled packet until a before-edge handshake occurs.
                accepted = False
                for _ in range(64):
                    before, _ = step(_training(dut, bank=bank, way=way))
                    if before['io_fromFtq_train_ready']:
                        accepted = True
                        break
                evidence.precondition('training_accepted_before_isolation', accepted)
                for _ in range(12):
                    step()
        config['io_ctrl_scEnable'] = 0
        for _ in range(24):
            step()
        expected = words()
        evidence.precondition('SC_real_training_populated_all_tables', all(any(values) for values in expected.values()))
        auxiliary_before = {p: read(session.last[1], p) for p in flags + threshold_paths}
        evidence.precondition('noninitial_thresholds_before_unselected_flush',
                              any(auxiliary_before[p] != initial_thresholds[p] for p in threshold_paths))
        config['io_ctrl_scEnable'] = int(active)
        config['io_toFtq_prediction_ready'] = int(active)
        _, armed = step({'io_flush': 1}, monitor=True)
        evidence.precondition('real_BPU_controller_armed', armed['sc_bpu_state'] == 1)
        before, _ = step({'io_fromFtq_redirect_valid': 1, 'io_fromFtq_redirect_bits_target_addr': PC}, monitor=True)
        evidence.precondition('real_context_pulse_for_other_predictor', before['sc_bpu_context'] == 1)
        pending = None
        for tick in range(4096):
            config['io_toFtq_prediction_ready'] = int(active and tick % 16 >= 6)
            if active and tick % 16 == 3 and pending is None:
                pending = _training(dut, bank=(tick // 16) % 2, taken=(tick // 16) % 2)
            event = pending or {}
            before, after = step(event, monitor=True)
            if event and before['io_fromFtq_train_ready']:
                pending = None
            if before['sc_bpu_window'] == 0 and pending is None:
                break
        else:
            evidence.precondition('real_global_flush_completed', False)
        config['io_ctrl_scEnable'] = 0
        for _ in range(24):
            step(monitor=True)
        actual = words(monitor=True)
        evidence.check('all_SRAM_words_equal_ordinary_write_scoreboard', actual == expected)
        if active:
            for name in ('lookup', 'training', 'write'):
                evidence.precondition('unselected_SC_' + name + '_continues', counters[name] > 0)
        else:
            evidence.check('quiet_WriteBuffer_and_threshold_preserved',
                           all(read(session.last[1], p) == value for p, value in auxiliary_before.items()))
        evidence.event('real_other_predictor_context_pulse', counters['context'])
        evidence.event('real_other_predictor_window', counters['global_window'])
        evidence.details(activity=counters, expected_mask='0x1b', SC_selected=False)


SOURCE_MASK_CASES = [(False, False), (True, False), (False, True), (True, True)]


def source_mask_scenario(mbtb_selected, tage_selected):
    return f'external_sources_mbtb{int(mbtb_selected)}_tage{int(tage_selected)}'


def run_bpu_external_case(bundle, mbtb_selected, tage_selected, evidence):
    """Check source-mask routing and receiver isolation in the production Bpu.

    Train through FTQ ports, recover to trained/untrained PCs to vary real
    source results, and retain each actual source/consumer sample. No internal
    state writes or additional stage gates are used.
    """
    dut, topology = bundle
    read = topology.read
    config = {'io_ctrl_bpuFlushEn': 1, 'io_ctrl_scFlushEnable': 1,
              'io_ctrl_mbtbFlushEnable': int(mbtb_selected),
              'io_ctrl_tageFlushEnable': int(tage_selected),
              'io_ctrl_scEnable': 1, 'io_ctrl_tageEnable': 1,
              'io_ctrl_mbtbEnable': 1, 'io_resetVector_addr': PC}
    expected_mask = 0x99 | (int(mbtb_selected) << 5) | (int(tage_selected) << 6)
    raw_paths = {family: topology.paths(pattern) for family, pattern in (
        ('mbtb', r'io_mbtbResult_.*'), ('provider', r'io_providerTakenCtrs_.*'))}
    consumers = topology.paths(r's2_(?:hitMask_.*|wayIdx_.*|providerValid_.*|providerCtr_.*)')
    meta = topology.paths(r'metaTage(?:Pred(?:Valid)?|Ctr)Reg_.*')
    evidence.precondition('all_raw_and_consumer_lanes_bound',
                          len(consumers) == 32 and len(meta) == 24
                          and all(len(raw_paths[f]) >= 16 for f in raw_paths))
    counts = {'window': 0, 'tail_after_local_done': 0, 's2_advance': 0,
              's2_stall': 0, 'override': 0, 'redirect': 0,
              'mbtb_active': 0, 'provider_active': 0,
              'mbtb_changes': 0, 'provider_changes': 0}
    previous = {}
    violations = []
    with dut.session() as session:
        def step(event=None):
            return session.step(config | (event or {}))

        step({'reset': 1})
        step({'reset': 1})
        for _ in range(4096):
            _, sample = step()
            if sample['sc_bpu_sram_ready']:
                break
        else:
            evidence.precondition('BPU_power_on_scan_completed', False)
        # Allocate an actual mBTB entry, then use its recorded hit in training
        # packets to make TAGE read/allocate a real provider. Hold packets until
        # the complete BPU Decoupled training interface accepts them.
        for packet in range(48):
            event = _training(dut, way=7, taken=1)
            event.update({'io_fromFtq_train_bits_branches_0_bits_mispredict': 1,
                          'io_fromFtq_train_bits_branches_0_bits_target_addr': PC,
                          'io_fromFtq_train_bits_meta_mbtb_entries_0_0_rawHit': int(packet >= 4)})
            for _ in range(64):
                before, _ = step(event)
                if before['io_fromFtq_train_ready']:
                    break
            else:
                evidence.precondition('source_training_accepted', False)
            for _ in range(12):
                step()
        warm = {'mbtb': 0, 'provider': 0, 'override': 0}
        for tick in range(160):
            event = {'io_toFtq_prediction_ready': int(tick % 16 >= 4)}
            if tick % 24 == 0:
                event.update({'io_fromFtq_redirect_valid': 1,
                              'io_fromFtq_redirect_bits_target_addr': PC})
            before, _ = step(event)
            warm['mbtb'] += int(any(read(before, f'io_mbtbResult_{i}_valid') for i in range(8)))
            warm['provider'] += int(any(read(before, f'io_providerTakenCtrs_{i}_valid') for i in range(8)))
            warm['override'] += int(before['sc_bpu_override'])
        evidence.details(warmup_activity=warm, expected_mask=hex(expected_mask))
        evidence.precondition('real_mbtb_hit_before_flush', warm['mbtb'] > 0)
        evidence.precondition('real_TAGE_provider_before_flush', warm['provider'] > 0)
        _, armed = step({'io_flush': 1})
        evidence.precondition('real_BPU_controller_armed', armed['sc_bpu_state'] == 1)
        for offset in range(8192):
            event = {'io_toFtq_prediction_ready': int(offset % 20 >= 8)}
            if offset == 0 or offset % 24 == 0:
                event.update({'io_fromFtq_redirect_valid': 1,
                              'io_fromFtq_redirect_bits_target_addr': PC + (128 if (offset // 24) % 2 else 0)})
            before, after = step(event)
            if not before['sc_bpu_window']:
                evidence.precondition('real_window_started_on_context', offset > 0)
                break
            counts['window'] += 1
            counts['tail_after_local_done'] += read(before, 'io_resetDone')
            counts['s2_advance' if read(before, 'io_stageCtrl_s2_fire') else 's2_stall'] += 1
            counts['override'] += before['sc_bpu_override']
            counts['redirect'] += int(bool(event.get('io_fromFtq_redirect_valid')))
            evidence.check('real_selected_source_mask', before['sc_bpu_mask'] == expected_mask)
            evidence.check('SC_local_window_selected', read(before, 'io_bpuFlushing') == 1)
            evidence.check('source_local_windows_match_mask',
                           before['sc_bpu_mbtb_window'] == int(mbtb_selected)
                           and before['sc_bpu_tage_window'] == int(tage_selected))
            evidence.check('context_routes_only_to_selected_sources',
                           before['sc_bpu_context'] == int(offset == 0)
                           and read(before, 'io_contextFlush') == int(offset == 0)
                           and before['sc_bpu_mbtb_context'] == int(offset == 0 and mbtb_selected)
                           and before['sc_bpu_tage_context'] == int(offset == 0 and tage_selected))
            evidence.check('SC_local_completion_remains_T129',
                           read(before, 'io_resetDone') == int(offset >= topology.completion_offset))
            bad = {p: read(before, p) for p in consumers if read(before, p)}
            bad.update({p + ':after': read(after, p) for p in meta if read(after, p)})
            if bad:
                violations.append({'offset': offset, 'nonzero_consumers': bad})
            for family, paths in raw_paths.items():
                raw = tuple(read(before, p) for p in paths)
                counts[family + '_active'] += int(any(read(before, f'io_{"mbtbResult" if family == "mbtb" else "providerTakenCtrs"}_{i}_valid') for i in range(8)))
                counts[family + '_changes'] += int(family in previous and previous[family] != raw)
                previous[family] = raw
        else:
            evidence.precondition('real_global_flush_completed', False)
        evidence.details(activity=counts, violation_count=len(violations), first_violations=violations[:16],
                         source_selection={'mbtb': mbtb_selected, 'tage': tage_selected},
                         consumer_paths=consumers, raw_paths=raw_paths)
        evidence.check('receiver_isolated_for_full_real_BPU_window', not violations)
        for name in ('window', 'tail_after_local_done', 's2_advance', 's2_stall', 'redirect'):
            evidence.event(name, counts[name])
        if not mbtb_selected:
            evidence.event('unflushed_mbtb_remains_active', counts['mbtb_active'])
            evidence.event('unflushed_mbtb_changes_raw_input', counts['mbtb_changes'])
        if not mbtb_selected and not tage_selected:
            evidence.event('unflushed_provider_remains_active', counts['provider_active'])
            evidence.event('unflushed_provider_changes_raw_input', counts['provider_changes'])
        evidence.precondition('override_exercised_without_new_control_gate', warm['override'] + counts['override'] > 0)
