"""本轮整体报告的去重和配置隔离检查。"""
import importlib.util
from pathlib import Path


def test_source_line_detail_keeps_same_named_rtl_builds_separate(tmp_path):
    xs = Path(__file__).resolve().parents[5]
    script = xs / 'ucagent_frontend/tools/generate_bpu_line_dashboard.py'
    spec = importlib.util.spec_from_file_location('bpu_line_dashboard', script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    first, second = tmp_path / 'build_a/Bpu.sv', tmp_path / 'build_b/Bpu.sv'
    for file in (first, second):
        file.parent.mkdir()
        file.write_text('module Bpu;\nendmodule\n')
    info = tmp_path / 'coverage.info'
    info.write_text(f'SF:{first}\nDA:1,5\nend_of_record\nSF:{second}\nDA:1,0\nend_of_record\n')
    report = module.build_details(tmp_path, info)
    assert len(report['modules']) == 2
    assert report['hit'] == 1 and report['total'] == 2
    assert {row['path'] for row in report['modules']} == {str(first), str(second)}


def test_dashboard_uses_explicit_module_junit_selection(tmp_path):
    import json
    import sys
    xs = Path(__file__).resolve().parents[5]
    script = xs / 'ucagent_frontend/tools/generate_bpu_dashboard.py'
    spec = importlib.util.spec_from_file_location('bpu_dashboard_selection', script)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    (tmp_path / 'bpu_junit.xml').write_text('<testsuite><testcase name="module_case" /></testsuite>')
    (tmp_path / 'l0_junit.xml').write_text('<testsuite><testcase name="environment_case" /></testsuite>')
    (tmp_path / 'dashboard_junit_selection.json').write_text(json.dumps(['bpu_junit.xml']))
    assert [row.nodeid for row in module.parse_junit(tmp_path)] == ['module_case']


def test_batched_native_merge_retains_cross_batch_hits_and_point_identity(tmp_path):
    import subprocess
    xs = Path(__file__).resolve().parents[5]
    script = xs / 'src/test/python/Frontend/scripts/report_campaign_code_coverage.py'
    spec = importlib.util.spec_from_file_location('campaign_native_merge', script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    # The same point is cold in batch 1 and hit in batch 2. A different source
    # with the same basename must retain its own cold denominator.
    first = "C '\x01f\x02/build_a/Bpu.sv\x01l\x021\x01t\x02line\x01h\x02TOP.dut' "
    second = first.replace('/build_a/', '/build_b/')
    paths = []
    for i, data in enumerate((first+'0\n', second+'0\n', first+'7\n')):
        p = tmp_path / f'input_{i}.dat'
        p.write_text('# SystemC::Coverage-3\n'+data)
        paths.append(str(p))
    merged = tmp_path / 'merged.dat'
    module.merge_native_coverage(paths, merged, batch_size=2)
    direct = tmp_path / 'direct.dat'
    subprocess.run(['verilator_coverage', '--write', str(direct), *paths], check=True, capture_output=True)
    assert merged.read_bytes() == direct.read_bytes()
    rows = [row for row in merged.read_text().splitlines() if row.startswith('C ')]
    assert len(rows) == 2
    assert any('/build_a/' in row and row.endswith(' 7') for row in rows)
    assert any('/build_b/' in row and row.endswith(' 0') for row in rows)


def test_lcov_source_aliases_merge_without_collapsing_distinct_builds(tmp_path):
    import pytest
    xs = Path(__file__).resolve().parents[5]
    script = xs / 'src/test/python/Frontend/scripts/normalize_lcov_sources.py'
    spec = importlib.util.spec_from_file_location('normalize_lcov_sources', script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    first, second = tmp_path/'build_a/Bpu.sv', tmp_path/'build_b/Bpu.sv'
    for file in (first,second):
        file.parent.mkdir()
        file.write_text('module Bpu;\nendmodule\n')
    alias = tmp_path/'alias.sv'
    alias.symlink_to(first)
    info=tmp_path/'raw.info'
    info.write_text(''.join(f'SF:{p}\nDA:1,{count}\nend_of_record\n' for p,count in ((first,0),(alias,3),(second,0))))
    output=tmp_path/'canonical.info'
    result=module.normalize(info,output,tmp_path/'normalization.json')
    assert result['raw']=={'files':3,'hit':1,'total':3}
    assert result['canonical']=={'files':2,'hit':1,'total':2}
    assert str(alias) not in output.read_text()
    assert str(first) in output.read_text() and str(second) in output.read_text()
    info.write_text(f'SF:{first}\nDA:1,0\nBRDA:1,0,if,1\nend_of_record\n'
                    f'SF:{alias}\nDA:1,0\nBRDA:1,0,if,2\nend_of_record\n')
    module.normalize(info,output,tmp_path/'normalization.json')
    assert 'BRDA:1,0,if,3' in output.read_text()
    info.write_text(f'SF:{first}\nFN:1,unsupported_function\nend_of_record\n')
    with pytest.raises(ValueError,match='Unexpected non-line'):
        module.normalize(info,output,tmp_path/'normalization.json')
