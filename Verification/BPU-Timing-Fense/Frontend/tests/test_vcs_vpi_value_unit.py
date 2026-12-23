"""Native ABI regression for wide VPI reads, live values and X/Z detection."""
import ctypes
from types import SimpleNamespace
import pytest
import frontend_sim as sim


@pytest.mark.parametrize('number', [1, 0x40000052, (1 << 48) + 0xCAFE, (1 << 111) + 0xC001F07E000000])
def test_native_vpi_reads_every_bit_and_refreshes(number):
    data = {'raw': format(number, 'x')}
    buffers = []
    @ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.POINTER(sim._VpiValue))
    def read(handle, output):
        assert handle == 123
        assert output.contents.format == 4
        buffer = ctypes.create_string_buffer(data['raw'].encode())
        buffers.append(buffer)
        output.contents.value.string = ctypes.cast(buffer, ctypes.c_char_p)
    native = SimpleNamespace(GetVPIHandleObj=lambda name: 123,
        GetVPIFuncPtr=lambda name: ctypes.cast(read, ctypes.c_void_p).value)
    # The old wrapper returning zero reproduces the observed integration defect.
    pin = sim._VcsVpiSignal(SimpleNamespace(dut=native), 'test.vector', SimpleNamespace(value=0))
    assert pin.value == number
    data['raw'] = 'fedcba98765432100123456789ab'
    assert pin.value == int(data['raw'], 16)
    data['raw'] = 'x000'
    with pytest.raises(ValueError, match='unknown bits'):
        _ = pin.value


def test_optional_coverage_payload_unknown_is_not_a_zero_hit():
    from env.functional_coverage import FunctionalCoverageRecorder
    class Unknown:
        @property
        def value(self):
            raise sim.VcsUnknownValueError('inactive payload is X')
    recorder = object.__new__(FunctionalCoverageRecorder)
    recorder._lookup_dut_signal = lambda dut, name: Unknown()
    assert recorder._try_read_dut_signal(None, 'inactive.target') is None


def test_uninitialized_ras_payload_is_not_a_training_witness_and_flush_stays_strict():
    from env.bpu_predictor_flush_whitebox import FullFrontendPredictorFlushProbe, PROFILES
    class Unknown:
        @property
        def value(self):
            raise sim.VcsUnknownValueError('uninitialized bypass payload')
    probe = object.__new__(FullFrontendPredictorFlushProbe)
    probe.profile = PROFILES['ras']
    name = 'RasStack.writeBypassEntry_retAddr_addr'
    probe._core_scalars = {name: Unknown()}
    probe._core_scalar_baseline = {name: 0}
    probe._core_arrays = {}
    assert probe._core_changed_points() == []
    with pytest.raises(sim.VcsUnknownValueError):
        probe._point_value({'signal': name, 'index': None})
