#!/usr/bin/env python3
"""Report the selected uTAGE configuration, keeping dynamic/static scope explicit."""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import xml.etree.ElementTree as ET

FRONTEND = Path(__file__).resolve().parents[1]
WORKSPACE = FRONTEND.parents[4]
DOC = WORKSPACE / 'XiangShan-BPU/function-list/utage.md'
SPEC = WORKSPACE / 'XiangShan-BPU/XiangShan-BPU/BPUFlush/RTL-SPEC-v3/05-uTAGE设计分析与刷新方案.md'
CHECKLIST = WORKSPACE / 'XiangShan-BPU/XiangShan-BPU/CheckList/BPUFlush-kmh-v3/05-uTAGECheckList.md'


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load(path):
    return json.loads(path.read_text())


def record_command(directory, extra):
    from env.bpu_rtl_dut import BUILD_ROOT, SOURCE_ROOT, SOURCE_ROOT_PROVENANCE
    files = [FRONTEND / rel for rel in (
        'tests/test_utage_functions.py', 'tests/test_utage_scenarios_unit.py', 'tests/conftest.py', 'env/fixtures.py',
        'env/bpu_flush_scenarios.py', 'env/bpu_predictor_flush_whitebox.py',
        'env/bpu_utage_directed.py', 'env/bpu_utage_component_scenarios.py', 'env/bpu_utage_frontend.py',
        'env/bpu_rtl_dut.py', 'env/bpu_sram_scenarios.py', 'env/bpu_tage_observations.py',
        'env/bpu_source_contracts.py', 'env/bpu_config_contracts.py',
        'scripts/run_utage_function_proof.sh', 'scripts/report_utage_function_proof.py')]
    # Include every generated dependency and the Frontend executable libraries.
    files += list((BUILD_ROOT / 'rtl').glob('*.sv'))
    files += list((Path(os.environ['TB_DUT_BUILD_ROOT']) / 'pylib').rglob('*.so'))
    files += [SOURCE_ROOT / 'src/main/scala/xiangshan/frontend/bpu' / rel for rel in (
        'utage/Parameters.scala', 'utage/MicroTage.scala', 'utage/MicroTageTable.scala',
        'utage/BypassShadowBuffer.scala', 'BpuFlushCtrl.scala')]
    files += [DOC, SPEC, CHECKLIST]
    for variable in ('TB_BPU_DISABLED_BUILD_ROOT', 'TB_BPU_BASELINE_BUILD_ROOT'):
        if os.getenv(variable):
            files += list((Path(os.environ[variable]) / 'rtl').glob('*.sv'))
    if os.getenv('TB_BPU_EQUIVALENCE_VECTORS'):
        files.append(Path(os.environ['TB_BPU_EQUIVALENCE_VECTORS']) / 'MicroTage.json')
    build_metadata_path = BUILD_ROOT / 'bpu_function_build.json'
    build_metadata = load(build_metadata_path) if build_metadata_path.is_file() else None
    if build_metadata is not None:
        files.append(build_metadata_path)
    snapshots = {}
    for source in files:
        if source.is_relative_to(FRONTEND):
            target = directory / 'proof/test_sources' / source.relative_to(FRONTEND)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
            snapshots[str(source)] = str(target.relative_to(directory))
    data = {'schema': 'utage-run-command/v1', 'source': SOURCE_ROOT_PROVENANCE,
            'build_metadata': build_metadata,
            'test_source_snapshots': snapshots,
            'pytest_argv': ['python', '-m', 'pytest', '-p', 'no:rerunfailures', '-q',
                            str(FRONTEND / 'tests/test_utage_functions.py'),
                            '--junitxml=' + str(directory / 'junit/utage.xml')] + extra,
            'environment': {k: os.getenv(k) for k in (
                'TB_BPU_RTL_BUILD_ROOT', 'TB_DUT_BUILD_ROOT', 'TB_ENABLE_DUT_TESTS',
                'TB_FUNCOV_DIR', 'TB_UTAGE_MODULE_DIR', 'TB_UTAGE_PROOF_DIR',
                'TB_ENABLE_FST_DUMP', 'TB_ENABLE_DUT_COVERAGE', 'TB_BPU_SAMPLE_FORMAT',
                'TB_BPU_DISABLED_BUILD_ROOT', 'TB_BPU_BASELINE_BUILD_ROOT', 'TB_BPU_EQUIVALENCE_VECTORS')},
            'sha256': {str(p): sha256(p) for p in files}}
    (directory / 'command.json').write_text(json.dumps(data, indent=2) + '\n')



def point_evidence(point, outcomes):
    related = [o for o in outcomes if point in o['points']]
    static = [o for o in related if 'source_contract' in o['testcase']]
    compiled = [o for o in related if 'enabled_generated_rtl' in o['testcase']]
    config = [o for o in related if 'disabled_' in o['testcase']]
    dynamic = [o for o in related if o not in static + compiled + config]
    required = compiled if point == 'UTAGE-28' else config if point in ('UTAGE-29', 'UTAGE-30') else dynamic
    return {'status': 'PASS' if required and all(o['outcome'] == 'passed' for o in related) else 'INCOMPLETE',
            'dynamic_cases': len(dynamic), 'source_cases': len(static),
            'compile_cases': len(compiled), 'configuration_cases': len(config),
            'tests': '; '.join(o['testcase'].split('::')[-1] for o in related)}


def report(directory):
    command = load(directory / 'command.json')
    cases = ET.parse(directory / 'junit/utage.xml').findall('.//testcase')
    def status(case):
        if case.find('failure') is not None or case.find('error') is not None:
            return 'FAIL'
        return 'SKIP' if case.find('skipped') is not None else 'PASS'
    counts = {k: sum(status(c) == k for c in cases) for k in ('PASS', 'FAIL', 'SKIP')}
    outcomes = load(directory / 'funcov/pytest_outcomes.json')
    checks = {p.stem: load(p) for p in (directory / 'proof/checks').glob('*.json')}
    top = checks.get('MicroTage_directed', {})
    top_transactions = top.get('transactions', [])
    configuration = top.get('configuration', {})
    integration_files = list((directory / 'funcov').glob('test_utage_train_flush_retrain*.funcov.json'))
    integration = load(integration_files[0]).get('bpu_predictor_flush_evidence', {}) if len(integration_files) == 1 else {}
    transactions = integration.get('transactions', [])
    rows = []
    notes = {
        'UTAGE-19': 'buffer 内优化消失的 fire 以源码检查补充；窗口内 alloc/update 副作用由真实 RTL 检查。',
        'UTAGE-21': '两表配置：lowTickCounter 非零前置、T 拍末清零、窗口保持零及两路 usefulReset=0 动态验证；highTickCounter 不适用。',
        'UTAGE-24': '独立 MicroTage 对同一旧 ABTB 分支执行 8 拍无训练 lookup；Frontend 冷查找位于 parking 区。',
        'UTAGE-27': '全 Frontend 关闭刷新后 180 拍检查无事务、无扫描且读/训/预测继续；未强迫周期 tick 溢出。',
        'UTAGE-28': '仅 enabled 生成 RTL 的编译检查，不计为动态仿真。',
        'UTAGE-29': '独立 disabled 生成 RTL 的结构检查，不计为动态仿真或等价证明。',
        'UTAGE-30': '独立 disabled/baseline 的明确向量回放；不等同于形式等价。',
        'UTAGE-31': '独立 MicroTage 覆盖完整输入/控制矩阵；真实 Frontend 另验 aBTB 参与/保留两种 mask 与窗口隔离。',
    }
    for point, title in re.findall(r'^\|\s*(UTAGE-\d+)\s+([^|]+)\|', DOC.read_text(), re.M):
        rows.append({'point': point, 'title': title.strip(),
                     **point_evidence(point, outcomes), 'limits': notes.get(point, '')})

    replay = {}
    for module in ('MicroTage', 'MicroTageTable', 'MicroTageTable_1', 'BypassShadowBuffer', 'BypassShadowBuffer_1'):
        root = directory / 'proof/modules' / module
        files = [root / 'interface.json']
        stimuli = list(root.glob('stimulus_*.json')) + list(root.glob('session_*.stimulus.jsonl'))
        samples = list(root.glob('samples_*.jsonl')) + list(root.glob('session_*.samples.jsonl.gz'))
        replay[module] = bool(stimuli) and len(stimuli) == len(samples) and all(
            p.is_file() and p.stat().st_size > 0 for p in files + stimuli + samples)
    buffer_checks = [checks.get(name + '_flush', {}) for name in ('BypassShadowBuffer', 'BypassShadowBuffer_1')]
    disabled = checks.get('Frontend_disabled', {})
    matrix = checks.get('MicroTage_allocation_matrix', {})
    upstream = [checks.get('Frontend_external_' + mode, {}) for mode in ('participating', 'retained')]
    upstream_verified = all(check.get('status') == 'PASS'
        and check.get('source_mode') == mode and check.get('mask') == (0x1D if mode == 'participating' else 0x19)
        and check.get('context_pulses') == 1 and check.get('window_cycles', 0) > 129
        and check.get('preflush_source_valid_cycles', 0) > 0
        and (mode != 'retained' or check.get('raw_valid_window_cycles', 0) > 0)
        and check.get('rtl_bpu_sha256') == command['sha256'].get(
            str(Path(command['source']['build_root']) / 'rtl/Bpu.sv'))
        for mode, check in zip(('participating', 'retained'), upstream, strict=True))
    if not upstream_verified:
        for row in rows:
            if row['point'] == 'UTAGE-31' and row['status'] == 'PASS':
                row['status'] = 'PARTIAL'
    acceptance = {
        'all_collected_tests_pass_without_skips': bool(cases) and counts['FAIL'] == counts['SKIP'] == 0,
        'all_outcomes_pass': bool(outcomes) and all(o['outcome'] == 'passed' for o in outcomes),
        'all_document_points_have_required_evidence': len(rows) == 29 and all(r['status'] == 'PASS' for r in rows),
        'external_source_mask_integration': upstream_verified,
        'external_input_port_contract': all(
            checks.get('MicroTage_external_' + mode, {}).get('status') == 'PASS'
            and checks['MicroTage_external_' + mode].get('source_mode') == mode
            and checks['MicroTage_external_' + mode].get('control_combinations') == 4
            and checks['MicroTage_external_' + mode].get('window_cycles') == 580
            and checks['MicroTage_external_' + mode].get('rtl_module_sha256') == command['sha256'].get(
                str(Path(command['source']['build_root']) / 'rtl/MicroTage.sv'))
            for mode in ('participating', 'retained')),
        'same_build_pending_training_and_output_isolation': top.get('status') == 'PASS' and len(top_transactions) == 2
            and all(t['pending_training_tokens_at_T'] > 0 and t['output_endpoints'] == 8
                    and t['scan_arrays'] == 8 and t['rows_per_array'] == 128
                    and t['reset_done_offset'] == 129 and t['held_cycles'] > 129
                    and t.get('t_edge_tick_zero') is True and t.get('bank_read_gates_checked') == 8
                    and t.get('sram_zero_response_endpoints') == 8
                    and t['cold_lookup_cycles'] == 8 and t['training_events'] == t['stale_hits'] == 0
                    for t in top_transactions)
            and top.get('rtl_module_sha256') == command['sha256'].get(
                str(Path(command['source']['build_root']) / 'rtl/MicroTage.sv')),
        'two_table_configuration_scope_recorded': configuration.get('table_count') == 2
            and configuration.get('banks_per_table') == 4
            and configuration.get('high_tick_counter', {}).get('status') == 'NOT_APPLICABLE'
            and bool(configuration.get('high_tick_counter', {}).get('reason'))
            and isinstance(configuration.get('high_tick_counter', {}).get('retained_in_rtl'), bool),
        'low_tick_nonzero_clear_and_window_isolation': top.get('status') == 'PASS'
            and len(top_transactions) == 2
            and all(t.get('low_tick_counter', {}).get('before_flush', 0) > 0
                    and t.get('low_tick_counter', {}).get('after_flush') == 0
                    and t.get('low_tick_counter', {}).get('window_cycles_checked', 0) > 129
                    and t.get('low_tick_counter', {}).get('window_value') == 0
                    and t.get('low_tick_counter', {}).get('useful_reset_endpoints') == 2
                    and t.get('low_tick_counter', {}).get('useful_reset_value') == 0
                    for t in top_transactions),
        'both_buffers_clear_age_isolate_and_rebuild': all(b.get('status') == 'PASS'
            and b.get('useful_cells_seeded') == b.get('normal_aging_cells_checked') == 512
            and b.get('isolation_cycles') == 150 and b.get('same_address_new_tag') == 0x52 for b in buffer_checks),
        'allocation_useful_matrix_pass': matrix.get('status') == 'PASS' and set(matrix.get('cases', {})) == {
            'base_wrong', 'provider_wrong', 'useful_blocks_allocation'},
        'frontend_two_real_flushes_and_retraining': integration.get('status') == 'PASS' and len(transactions) == 2
            and all(t['full_array_clear'] is True and t['reset_completion']['cycles'] == 129
                    and t['auxiliary_state_clear'] and t['pipeline_state_clear']
                    and t['stale_lookup']['training_events'] == t['stale_lookup']['stale_hits'] == 0 for t in transactions)
            and integration.get('directed_boundary_evidence') == top
            and all(integration.get('retrain', {}).get(k, 0) > 0 for k in (
                'core_nonzero', 'new_training_events', 'new_prediction_events')),
        'frontend_disable_negative_pass': disabled.get('status') == 'PASS' and disabled.get('scan_endpoints') == 16
            and disabled.get('retained_core_points', 0) > 0 and all(disabled.get('new_activity', {}).get(k, 0) > 0
                for k in ('lookup', 'training', 'prediction')),
        'all_five_modules_have_replay_artifacts': all(replay.values()),
        'static_source_matches_compiled_build_metadata': bool(command.get('build_metadata'))
            and command['source']['source_root'] == command['build_metadata']['source_root']
            and command['source']['source_head'] == command['build_metadata']['source_commit']
            and Path(command['source']['build_root'], 'rtl').resolve() == Path(command['build_metadata']['rtl_root']).resolve(),
        'frontend_library_matches_build_metadata': bool(command.get('build_metadata'))
            and command['build_metadata']['dut_library_sha256'] in {
                digest for name, digest in command['sha256'].items() if name.endswith('.so')},
        'test_source_snapshots_match_recorded_hashes': bool(command.get('test_source_snapshots'))
            and all(sha256(directory / target) == command['sha256'][source]
                    for source, target in command.get('test_source_snapshots', {}).items()),
        'recorded_sources_unchanged_during_run': all(Path(p).is_file() and sha256(Path(p)) == digest
            for p, digest in command['sha256'].items()),
    }
    limits = [
        'PASS 表示所选两表、每表四 bank、每 bank 128 行构建的这组测试通过；不等同于形式化证明或所有配置穷尽。',
        'UTAGE-21 按两表实现验收 lowTickCounter；highTickCounter 无 table 2/3 消费者，标记不适用，不作为源码或动态覆盖通过，也不要求四表构建。',
        'UTAGE-19 部分 buffer 内部 fire 被常量优化，使用源码门控检查及真实 RTL 无副作用检查联合验证。',
        'Frontend 在 contextFlush 前停止训练；T 拍训练在途和 8 个预测输出隔离由同构建的独立 MicroTage 补充。',
        '全数组非零预置使用既有 MBIST 输入；分配、命中、buffer/useful 更新与重建使用正常输入，观测端均只读。',
        '全局关闭用例未强迫周期 tick 溢出；正常 useful 衰减另在两个 buffer 的 512 单元上逐值验证。',
        '通用 funcov 未命中项不直接代表 utage.md 缺项；UTAGE-28 单列开启配置编译，关闭配置 UTAGE-29/30 排除。',
        'UTAGE-31 组合独立模块输入端口矩阵和真实 Frontend 来源 mask 联调；仅两类证据齐备时完整通过。关闭配置生成不在本轮范围。',
    ]
    result = {'schema': 'utage-function-proof/v1', 'status': 'PASS' if all(acceptance.values()) else 'INCOMPLETE',
              'requirements': str(DOC), 'requirements_sha256': sha256(DOC),
              'design_inputs': {str(p): sha256(p) for p in (SPEC, CHECKLIST)}, 'counts': counts,
              'configuration': configuration,
              'acceptance': acceptance, 'points': rows, 'replay_artifacts': replay, 'limits': limits}
    (directory / 'utage_proof.json').write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n')
    with (directory / 'utage_coverage_matrix.csv').open('w', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    lines = ['# uTAGE 测试结果', '', f"验收：{result['status']}；pytest：{counts['PASS']} passed / {counts['FAIL']} failed / {counts['SKIP']} skipped。", '',
             '本轮 HasBpuFlush=true 的 29 个活动功能点逐项验收；UTAGE-28 要求编译证据，其余要求动态测试；UTAGE-29/30 不在本轮范围。', '',
             '范围：2 张表 × 4 bank；UTAGE-21 动态检查 lowTickCounter，highTickCounter 为不适用，不计为已验证。', '',
             '| 验收检查 | 结果 |', '| --- | --- |']
    lines += [f"| {key} | {'PASS' if value else 'INCOMPLETE'} |" for key, value in acceptance.items()]
    lines += ['', '| 功能点 | 内容 | 动态用例数 | 源码检查数 | 编译/配置用例数 | 结果 |', '| --- | --- | --- | --- | --- | --- |']
    lines += [f"| {r['point']} | {r['title']} | {r['dynamic_cases']} | {r['source_cases']} | {r['compile_cases'] + r['configuration_cases']} | {r['status']} |" for r in rows]
    lines += ['', '证据：`junit/utage.xml`、`logs/pytest.log`、`proof/checks/`、`proof/modules/`、`command.json`；完整用例映射见 `utage_coverage_matrix.csv`。', '',
              '## 范围与限制', ''] + ['- ' + limit for limit in limits] + ['']
    (directory / 'utage_proof.md').write_text('\n'.join(lines))
    print(f"uTAGE: {result['status']} — {directory / 'utage_proof.md'}")
    return 0 if result['status'] == 'PASS' else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    parser.add_argument('--record-command', action='store_true')
    args, extra = parser.parse_known_args()
    if args.record_command:
        record_command(args.directory, extra)
        return 0
    return report(args.directory)


if __name__ == '__main__':
    raise SystemExit(main())
