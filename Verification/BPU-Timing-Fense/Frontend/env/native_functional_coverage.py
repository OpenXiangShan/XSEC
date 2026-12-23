"""Native VCS covergroups for freshly verified Python UT function-point verdicts.

This collector measures documented scenario acceptance. It is not RTL signal-bin
coverage. It stays alive during the campaign and samples only validated verdicts
from its own newly executed module runs; historical report import is unsupported.
"""
from __future__ import annotations

from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
from zoneinfo import ZoneInfo

from env.module_run_evidence import write_json


def stamp():
    return datetime.now(ZoneInfo('Asia/Shanghai')).isoformat()


def file_sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def generate_sv(points_by_module):
    """One covergroup type and instance per module, one explicit bin per point."""
    text = ['// Native coverage of verified Python UT scenario verdicts, not RTL signal coverage.',
            'module FrontendFunctionalCoverage;']
    for module, points in points_by_module.items():
        name = module.upper()
        text += [f'  covergroup {name} with function sample(int point_id);',
                 '    option.per_instance = 1;', f'    option.weight = {len(points)};',
                 '    option.comment = "Fresh VCS UT verified function-point acceptance";',
                 '    accepted_function_points: coverpoint point_id {']
        for number, point in enumerate(points, 1):
            ident = re.sub(r'[^A-Za-z0-9_]', '_', point['point'])
            text.append(f'      bins {ident} = {{{number}}};')
        text += ['    }', '  endgroup', f'  {name} cg_{module} = new;']
    text += ['  int rc, module_id, point_id;', '  int samples = 0;',
             '  initial begin']
    for module in points_by_module:
        text.append(f'    cg_{module}.set_inst_name("{module.upper()}");')
    text += ['    $display("NATIVE_FUNCOV_READY");', '    $fflush();',
             '    forever begin',
             '      rc = $fscanf(32\'h80000000, "%d %d", module_id, point_id);',
             '      if (rc != 2) $fatal(1, "Missing native functional coverage command");',
             '      if (module_id == 0 && point_id == 0) begin',
             '        $display("NATIVE_FUNCOV_DONE samples=%0d", samples);',
             '        $finish;', '      end', '      case (module_id)']
    for number, (module, points) in enumerate(points_by_module.items(), 1):
        text += [f'        {number}: begin',
                 f'          if (point_id < 1 || point_id > {len(points)}) $fatal(1, "Invalid point id");',
                 f'          cg_{module}.sample(point_id);', '        end']
    text += ['        default: $fatal(1, "Invalid module id");', '      endcase',
             '      samples++;', '      $display("NATIVE_FUNCOV_SAMPLE module=%0d point=%0d", module_id, point_id);',
             '      $fflush();', '      #1;', '    end', '  end', 'endmodule', '']
    return '\n'.join(text)


def accepted_points(report, module, run, expected_points):
    """Reject foreign, stale, failed, skipped, incomplete, or unbound verdicts."""
    run = Path(run).resolve()
    if (report.get('module') != module or report.get('run_id') != run.name
            or Path(report.get('run_directory', '/')).resolve() != run):
        raise ValueError('foreign module or run identity')
    binding = report.get('run_binding', {})
    if (binding.get('state') != 'FINISHED' or binding.get('pytest_rc') != 0
            or binding.get('frontend_simulator') != 'vcs'
            or binding.get('module_simulator') != 'vcs'):
        raise ValueError('unfinished or non-VCS test run')
    if report.get('status') != 'PASS' or report.get('errors'):
        raise ValueError('module did not satisfy the evidence gates')
    points = report.get('points', [])
    if [p['point'] for p in points] != [p['point'] for p in expected_points]:
        raise ValueError('function-point plan differs from compiled covergroup bins')
    tests = report.get('tests', {})
    if (not tests or report.get('executed_tests') != report.get('planned_tests')
            or report['executed_tests'] != len(tests)
            or any(t.get('status') != 'PASS' for t in tests.values())):
        raise ValueError('missing, failed, or skipped tests')
    for point in points:
        cases = point.get('tests', [])
        if (point.get('status') != 'PASS' or not cases
                or point.get('expected_test_count') != len(cases)
                or any(c.get('status') != 'PASS' for c in cases)
                or not any(c.get('dynamic_evidence') for c in cases)
                or point.get('missing_bins')):
            raise ValueError(f"point lacks completed verified dynamic evidence: {point['point']}")
        for case in cases:
            for simulation in case.get('simulations', []):
                record = Path(simulation['record']).resolve()
                if simulation.get('errors') or not record.is_relative_to(run) or not record.is_file():
                    raise ValueError('foreign or invalid simulation evidence')
    if report.get('hit') != len(points) or report.get('total') != len(points):
        raise ValueError('functional totals do not match the accepted point list')
    return points


class NativeFunctionalCoverage:
    """Run a native VCS sampling process alongside a fresh all-module campaign."""
    def __init__(self, root, modules):
        from ucagent_delta.module_campaign import definitions
        self.root = Path(root).resolve()
        self.directory = self.root / 'native_funcov'
        self.directory.mkdir(exist_ok=False)
        self.points = {m: definitions(m) for m in modules}
        if 'fencetime' in self.points:
            raise ValueError('This view explicitly excludes FENCE.TIME')
        self.module_ids = {m: i for i, m in enumerate(modules, 1)}
        self.modules = []
        self.sampled = 0
        self.started_at = stamp()
        self.source = self.directory / 'FrontendFunctionalCoverage.sv'
        self.source.write_text(generate_sv(self.points))
        write_json(self.directory / 'point_bin_mapping.json', {
            'definition': 'Native SV bins of freshly validated Python UT function-point acceptance; not direct RTL signal coverage',
            'modules': {m: {'module_id': self.module_ids[m],
                            'bins': [dict(point=p['point'], title=p['title'], point_id=i)
                                     for i, p in enumerate(points, 1)]}
                        for m, points in self.points.items()}})
        self.vcs_home = Path(os.environ['VCS_HOME']).resolve()
        self.simv = self.directory / 'simv'
        self.vdb = self.directory / 'frontend_functional.vdb'
        command = ['/bin/bash', str(self.vcs_home / 'bin/vcs'), '-full64', '-sverilog',
                   '-top', 'FrontendFunctionalCoverage', '-timescale=1ns/1ps',
                   '-o', str(self.simv), str(self.source)]
        write_json(self.directory / 'build_command.json', {'argv': command, 'source_sha256': file_sha(self.source)})
        with (self.directory / 'build.log').open('w') as log:
            subprocess.run(command, cwd=self.directory, stdout=log, stderr=subprocess.STDOUT,
                           check=True, timeout=300)
        self.output = (self.directory / 'simulation.log').open('w')
        self.events = (self.directory / 'samples.jsonl').open('w', buffering=1)
        self.process = subprocess.Popen([str(self.simv), '-cm_dir', str(self.vdb),
                                         '-cm_name', 'fresh_12_module_verdicts'],
                                        cwd=self.directory, stdin=subprocess.PIPE,
                                        stdout=self.output, stderr=subprocess.STDOUT, text=True)
        write_json(self.directory / 'collector_session.json', {
            'started_at': self.started_at, 'pid': self.process.pid,
            'simv_sha256': file_sha(self.simv), 'source_sha256': file_sha(self.source),
            'definition': 'Samples current campaign verified acceptance events. No historical input mode.',
            'vdb': str(self.vdb)})

    def record_module(self, module, entry):
        run = Path(entry['run_dir']).resolve()
        result = {'module': module, 'run': str(run), 'accepted': False, 'samples': 0}
        try:
            if not run.is_relative_to(self.root) or run == self.root:
                raise ValueError('module run is outside this newly created campaign')
            if entry.get('exit_code') != 0 or entry.get('state') != 'FINISHED':
                raise ValueError(f"module launcher failed: {entry.get('exit_code')}")
            report_path = run / 'module_report.json'
            report = json.loads(report_path.read_text())
            points = accepted_points(report, module, run, self.points[module])
            if report_path.stat().st_mtime < self.source.stat().st_mtime:
                raise ValueError('report predates collector creation')
            # The launcher already verified all retained source/build/simulation
            # hashes. Keep that exact verdict and its hash beside native samples.
            saved = self.directory / 'accepted_reports' / f'{module}.json'
            saved.parent.mkdir(exist_ok=True)
            saved.write_bytes(report_path.read_bytes())
            report_sha = file_sha(saved)
            if report_sha != file_sha(report_path):
                raise ValueError('report changed while binding native sampling')
            for number, point in enumerate(points, 1):
                if self.process.poll() is not None:
                    raise RuntimeError('native VCS collector exited before sampling completed')
                event = {'sampled_at': stamp(), 'module': module, 'point': point['point'],
                         'module_id': self.module_ids[module], 'point_id': number,
                         'report': str(report_path), 'report_sha256': report_sha,
                         'evidence': [s['record'] for c in point['tests']
                                      for s in c.get('simulations', [])]}
                self.process.stdin.write(f'{self.module_ids[module]} {number}\n')
                self.process.stdin.flush()
                self.events.write(json.dumps(event, ensure_ascii=False) + '\n')
                self.sampled += 1
            result.update(accepted=True, samples=len(points), report_sha256=report_sha)
        except (OSError, ValueError, KeyError, RuntimeError) as exc:
            result['error'] = str(exc)
        self.modules.append(result)
        write_json(self.directory / 'module_sampling_status.json', self.modules)
        return result

    def finish(self):
        if self.process.poll() is None:
            self.process.stdin.write('0 0\n')
            self.process.stdin.flush()
            self.process.stdin.close()
        try:
            rc = self.process.wait(timeout=60)
        except subprocess.TimeoutExpired:
            self.process.terminate()
            rc = self.process.wait(timeout=15)
        self.output.close()
        self.events.close()
        log = (self.directory / 'simulation.log').read_text()
        native_samples = log.count('NATIVE_FUNCOV_SAMPLE ')
        clean = rc == 0 and f'NATIVE_FUNCOV_DONE samples={self.sampled}' in log and native_samples == self.sampled
        command = [str(self.vcs_home / 'linux64/bin/urg1'), '-full64', '-dir', str(self.vdb),
                   '-metric', 'group', '-format', 'both', '-report', str(self.directory / 'urg')]
        write_json(self.directory / 'urg_command.json', {'argv': command})
        with (self.directory / 'urg.log').open('w') as output:
            urg = subprocess.run(command, cwd=self.directory, stdout=output, stderr=subprocess.STDOUT,
                                 timeout=120)
        expected = sum(map(len, self.points.values()))
        passed = (clean and urg.returncode == 0 and len(self.modules) == len(self.points)
                  and all(m['accepted'] for m in self.modules) and self.sampled == expected)
        summary = {'schema': 'native-functional-point-coverage/v1', 'status': 'PASS' if passed else 'INCOMPLETE',
                   'started_at': self.started_at, 'completed_at': stamp(),
                   'definition': 'Native SystemVerilog covergroup coverage of freshly validated Python UT function-point acceptance; not direct RTL signal-bin coverage.',
                   'hit': self.sampled, 'total': expected, 'modules': self.modules,
                   'native_vdb': str(self.vdb), 'vcs_rc': rc, 'urg_rc': urg.returncode,
                   'native_sample_messages': native_samples, 'clean_finish': clean,
                   'excluded_modules': ['fencetime']}
        write_json(self.directory / 'summary.json', summary)
        self._write_view_commands()
        return summary

    def _write_view_commands(self):
        launcher = self.root / 'open_dve_functional.sh'
        # Use installed Tcl APIs to open the native Function Groups map. No VDB
        # with code coverage is loaded, so Line cannot be mistaken for this view.
        setup = self.directory / 'open_functional_map.tcl'
        setup.write_text('''gui_open_window CoverageMap
set coverage_map [gui_get_current_view]
gui_covmap_show -id $coverage_map -show { Function Groups }
# Enter the group children; the initial view only draws the aggregate tile.
gui_covmap_setroot -id $coverage_map {/<Function Groups>} -type {Function Groups}
''')
        import shlex
        env = Path(__file__).resolve().parents[6] / 'frontend_runs/vcs-all-control-20261113/environment.sh'
        launcher.write_text('#!/usr/bin/env bash\nset -euo pipefail\n'
                            + f'source {shlex.quote(str(env))}\n'
                            + f'cd {shlex.quote(str(self.directory))}\n'
                            + 'exec /bin/bash "$VCS_HOME/bin/dve" -full64 -cov '
                            + f'-covdir {shlex.quote(str(self.vdb))} -metric group '
                            + f'-script {shlex.quote(str(setup))}\n')
        launcher.chmod(0o755)
