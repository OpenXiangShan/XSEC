"""Per-consumer PHR source/sink and real completion-window checks on Frontend."""
from __future__ import annotations
from collections import Counter
from .bpu_signal_access import BpuObservationAccess
from .bpu_rtl_dut import instance_modules, module_ports


class PhrFrontendContract:
    PREFIX = 'Frontend_top.Frontend.inner_bpu.'
    GROUPS = {
        'tage_prediction': ('tage', 'io_fromPhr_foldedPathHist_', 'io_s0_foldedPhr_', ('tage.s0_fire',)),
        'tage_training': ('tage', 'io_fromPhr_foldedPathHistForTrain_', 'io_trainFoldedPhr_', ('tage.t0_fire',)),
        'sc_prediction': ('sc', 'io_foldedPathHist_', 'io_s0_foldedPhr_', ('sc.s0_fire',)),
        'sc_training': ('sc', 'io_trainFoldedPathHist_', 'io_trainFoldedPhr_', ('sc.t0_fire',)),
        'ittage_prediction': ('ittage', 'io_s1_foldedPhr_', 'io_s1_foldedPhr_', ('ittage.s1_fire',)),
        'ittage_training': ('ittage', 'io_trainFoldedPhr_', 'io_trainFoldedPhr_', ('ittage.t0_fire',)),
        'utage_normal': ('utage', 'io_normalPathHist_', 'io_oldFoldedPhr_', ('utage.io_stageCtrl_s0_fire',)),
        'utage_s1': ('utage', 'io_s1PathHist_', 'io_s1_foldedPhr_', ('utage.io_stageCtrl_s1_fire',)),
        'utage_override': ('utage', 'io_overridePathHist_', 'io_s3_foldedPhr_', ('utage.io_overrideValid',)),
    }

    def __init__(self, dut):
        from .bpu_source_contracts import require_code
        require_code('ittage/Ittage.scala', 'private val s1_isIndirect = true.B')
        require_code('Bpu.scala', 'utage.io.enable := true.B')
        self.access = BpuObservationAccess(dut)
        self.signals = {}
        self.groups = {}
        self.counts = Counter()
        self.samples = []
        self.seen_window = False
        def bind(relative):
            if relative not in self.signals:
                signal = self.access.GetInternalSignal(self.PREFIX + relative)
                assert signal is not None, ('PHR required Frontend signal not observable', relative)
                self.signals[relative] = signal
            return relative
        for name in ('phr.io_contextFlush', 'phr.io_bpuFlushing', 'phr.io_resetDone', 'tage.io_resetDone', 'fc.io_resetDone'):
            bind(name)
        for name, (unit, sink_prefix, source_prefix, active) in self.GROUPS.items():
            modules = instance_modules('Bpu', unit)
            assert len(modules) == 1
            pins = [port for direction, _, port in module_ports(modules[0]) if direction == 'input' and port.startswith(sink_prefix)]
            assert pins, ('empty PHR consumer interface', name)
            pairs = [(bind('phr.' + source_prefix + pin.removeprefix(sink_prefix)), bind(unit + '.' + pin)) for pin in pins]
            self.groups[name] = (pairs, [bind(path) for path in active])

    def on_cycle(self, cycle):
        values = {name: int(signal.value) for name, signal in self.signals.items()}
        context = values['phr.io_contextFlush']
        flushing = values['phr.io_bpuFlushing']
        done = values['phr.io_resetDone']
        assert done == int(not context), ('PHR resetDone', cycle, context, done)
        if flushing:
            self.seen_window = True
            if not context and done and not values['tage.io_resetDone']:
                self.counts['local_done_waiting_global'] += 1
                assert values['fc.io_resetDone'] == 0, ('global aggregate released early', cycle)
                if len(self.samples) < 16:
                    self.samples.append({'cycle': cycle, 'phr_done': done, 'tage_done': 0, 'flushing': 1, 'aggregate_done': values['fc.io_resetDone']})
        for group, (pairs, active) in self.groups.items():
            for source, sink in pairs:
                assert values[source] == values[sink], ('PHR source/sink mismatch', cycle, group, source, sink)
                if flushing:
                    assert values[source] == 0, ('old PHR source during window', cycle, source)
            if self.seen_window and not flushing and all(values[path] for path in active):
                self.counts['post:' + group] += 1
                if any(values[source] for source, _ in pairs):
                    self.counts['nonzero:' + group] += 1
        if context:
            self.counts['context'] += 1

    def evaluate(self):
        missing = ['post:' + group for group in self.GROUPS if not self.counts['post:' + group]]
        assert self.counts['context'] == 1, ('PHR pulse count', dict(self.counts))
        assert self.counts['local_done_waiting_global'] > 0, ('no real local/global wait overlap', dict(self.counts))
        assert not missing, ('PHR consumers never valid after flush', missing, dict(self.counts))
        return {'status': 'PASS', 'required_groups': sorted(self.GROUPS),
                'bound_field_counts': {name: len(pairs) for name, (pairs, _) in self.groups.items()},
                'events': dict(self.counts), 'completion_samples': self.samples,
                'checker': 'per-required-consumer-interface-and-validity-with-real-global-wait'}
