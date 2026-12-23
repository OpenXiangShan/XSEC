"""Native VCS executable backend for the existing module stimulus protocol."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess


def build(dut, ports, observations):
    from .bpu_rtl_dut import _manifest_source_root, _module_environment, SOURCE_ROOT
    directory = dut.directory.resolve()
    rtl = (dut.build_root / 'rtl').resolve()
    declarations = []
    for direction, width, name in ports:
        # FSDB setup can yield before the first stdin vector. Assert reset
        # before initial blocks run so DUT reset initializers see a defined 1.
        initial_value = " = 1'b1" if direction == 'input' and name == 'reset' else ''
        declarations.append(f"{'reg' if direction == 'input' else 'wire'} [{width-1}:0] {dut.wrapper_ports[name]}{initial_value};")
    for name, (width, _) in observations.items():
        declarations.append(f'wire [{width-1}:0] {dut.wrapper_ports[name]};')
    connections = ', '.join(f'.{wire}({wire})' for wire in dut.wrapper_ports.values())
    loads = []
    for name in dut.inputs:
        loads.append(f'rc = $fscanf(32\'h80000000, "%h", {dut.wrapper_ports[name]}); if (rc != 1) $finish;')
    sample = '$write("XS_SAMPLE ");\n' + '\n'.join(
        f'$write("%h ", {dut.wrapper_ports[name]});' for name in dut.outputs
    ) + '\n$write("\\n"); $fflush(32\'h80000001);'
    clock = dut.wrapper_ports['clock']
    text = '`timescale 1ns/1ps\nmodule ModuleVcsHarness;\n'
    text += '\n'.join(declarations) + f'\nBpuFunctionDut wrapper({connections});\ninteger rc; string wave;\n'
    text += 'initial begin\n'
    for direction, _, name in ports:
        if direction == 'input' and name != 'reset':
            text += f'{dut.wrapper_ports[name]} = 0;\n'
    if dut.waveform_enabled:
        text += 'if ($value$plusargs("XS_WAVE=%s", wave)) begin $fsdbDumpfile(wave); $fsdbDumpvars(0, ModuleVcsHarness); end\n'
    text += '#1;\n'  # Hold startup reset across the time-zero active region.
    text += 'forever begin\n' + '\n'.join(loads)
    text += f'\n{clock}=0; #1;\n{sample}\n{clock}=1; #1;\n{sample}\n{clock}=0; #1;\nend\nend\nendmodule\n'
    harness = directory / 'ModuleVcsHarness.sv'
    harness.write_text(text)
    obj = directory / 'obj'
    obj.mkdir(exist_ok=True)
    dut.binary = obj / 'simv'
    dut.vcs_template = obj / 'template.vdb'
    vcs_home = Path(os.environ['VCS_HOME'])
    command = ['/bin/bash', str(vcs_home / 'bin/vcs'), '-full64', '-sverilog', '-top', 'ModuleVcsHarness',
               '-timescale=1ns/1ps', '+vcs+initreg+random', '-assert', 'enable_diag',
               '-y', str(rtl), '+libext+.sv+.v', str(directory/'BpuFunctionDut.sv'),
               str(rtl/f'{dut.module}.sv'), str(harness), '-o', str(dut.binary)]
    if dut.coverage_enabled:
        command += ['-cm', 'line', '-cm_libs', 'yv', '-cm_dir', str(dut.vcs_template)]
    if dut.waveform_enabled:
        verdi = Path(os.environ['VERDI_HOME']) / 'share/PLI/VCS/LINUX64'
        command += ['-debug_access+all', '-P', str(verdi/'novas.tab'), str(verdi/'pli.a')]
    (directory/'build_command.json').write_text(json.dumps(command, indent=2)+'\n')
    result = subprocess.run(command, cwd=obj, env=_module_environment(), text=True,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            timeout=int(os.getenv('TB_BPU_BUILD_TIMEOUT_SECS', '1800')))
    (directory/'build.log').write_text(result.stdout)
    if result.returncode or not dut.binary.is_file():
        raise AssertionError(f'{dut.module}: VCS compilation failed: {directory / "build.log"}\n{result.stdout[-4000:]}')
    import hashlib
    (directory/'interface.json').write_text(json.dumps({
        'module': dut.module, 'simulator': 'vcs', 'rtl_root': str(rtl),
        'source_root': str(_manifest_source_root(dut.build_root) or SOURCE_ROOT),
        'module_sha256': hashlib.sha256((rtl/f'{dut.module}.sv').read_bytes()).hexdigest(),
        'observations': observations, 'wrapper_ports': dut.wrapper_ports, 'command': command,
        'coverage_enabled': dut.coverage_enabled, 'waveform_enabled': dut.waveform_enabled,
        'waveform_format': 'fsdb', 'initial_register_values': 'VCS +vcs+initreg+0',
        'startup_reset': {'asserted_before_initial': True, 'hold_time_ns': 1},
        'coverage_directory_override': str(dut.coverage_directory) if dut.coverage_directory else None,
    }, indent=2)+'\n')


def command(dut, coverage, waveform):
    result = [str(dut.binary), '+vcs+initreg+0']
    if coverage:
        shutil.copytree(dut.vcs_template, coverage)
        tests = coverage / 'snps/coverage/db/testdata'
        # Compilation template must not contribute any previous simulation.
        if tests.exists() and any(tests.iterdir()):
            raise RuntimeError(f'VCS compilation template unexpectedly contains runtime testdata: {tests}')
        result += ['-cm', 'line', '-cm_dir', str(coverage), '-cm_name', 'module_ut']
    if waveform:
        result.append('+XS_WAVE='+str(waveform))
    return result
