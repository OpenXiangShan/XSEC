"""Exercise artifact export through real batch and interactive simulators."""
import json
import shutil

import pytest

from env.bpu_rtl_dut import ModuleDut


@pytest.mark.skipif(shutil.which("verilator") is None, reason="requires Verilator")
@pytest.mark.parametrize("enabled,waves", [(True, True), (True, False), (False, True), (False, False)])
def test_module_coverage_export(tmp_path, monkeypatch, enabled, waves):
    monkeypatch.setenv("TB_MODULE_RUN_ROOT", str(tmp_path))
    monkeypatch.setenv("TB_ENABLE_DUT_COVERAGE", "1" if enabled else "0")
    monkeypatch.setenv("TB_ENABLE_FST_DUMP", "1" if waves else "0")
    coverage = tmp_path / "coverage with spaces"
    monkeypatch.setenv("TB_COVERAGE_DIR", str(coverage))
    waveforms = tmp_path / "waveforms with spaces"
    monkeypatch.setenv("TB_WAVEFORM_DIR", str(waveforms))
    rtl = tmp_path / "build/rtl"
    rtl.mkdir(parents=True)
    (rtl / "Counter.sv").write_text("""
module Counter(input clock, input reset, input enable, output reg [3:0] io_count);
    always @(posedge clock) begin
        if (reset) io_count <= 0;
        else if (enable) io_count <= io_count + 1;
    end
endmodule
""")
    dut = ModuleDut("Counter", tmp_path / "dut", {}, build_root=rtl.parent)
    cycles = [{"reset": 1}, {"enable": 1}, {"enable": 1}, {}]
    for _ in range(2):
        assert dut.run(cycles)[-1][1]["io_count"] == 2
    with dut.session() as session:
        for inputs in cycles:
            session.step(inputs)
        assert session.last[1]["io_count"] == 2
    session.close()  # Repeated close must leave the exported data intact.
    with pytest.raises(RuntimeError, match="test body failed"):
        with dut.session() as session:
            session.step({"reset": 1})
            session.step({"enable": 1})
            raise RuntimeError("test body failed")
    files = sorted(coverage.glob("*.dat"))
    if enabled:
        assert len(files) == 4  # Two batches and two sessions, without overwrites.
        for path in files:
            lines = path.read_text().splitlines()
            assert any(line.startswith("C ") and int(line.rsplit(" ", 1)[1]) > 0
                       for line in lines)
    else:
        assert not files
    fst_files = sorted(waveforms.glob("*.fst"))
    if waves:
        assert len(fst_files) == 4
        assert all(path.stat().st_size > 0 for path in fst_files)
    else:
        assert not fst_files
    for prefix in ("run_0001", "run_0002", "session_0003", "session_0004"):
        directory = tmp_path / "dut"
        record = json.loads((directory / f"{prefix}.exit.json").read_text())
        assert record["returncode"] == 0 and not record["timed_out"]
        manifest = json.loads((directory / f"{prefix}.artifacts.json").read_text())
        assert bool(manifest["waveform"]) == waves
        assert bool(manifest["coverage"]) == enabled
        assert (directory / f"{prefix}.stdout.log").stat().st_size > 0
        assert (directory / f"{prefix}.stderr.log").is_file()

    records = [json.loads(path.read_text()) for path in (tmp_path / 'proof/simulations').glob('*.json')]
    assert len(records) == 4
    assert all(record['status'] == 'PASS' and record['testcase'] for record in records)
    for record in records:
        assert set(record['files']) == {'stimulus', 'samples', 'exit', 'artifacts'} | (
            {'coverage'} if enabled else set()) | ({'waveform'} if waves else set())
        for ref in record['files'].values():
            from env.module_run_evidence import digest
            assert digest(ref['path']) == ref['sha256']
