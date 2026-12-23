"""Unit checks for the current checklist parser and standalone RTL adapter."""
import pytest
import hashlib
import json

from bpu8.contracts import Rule, blocks, compact, source, assert_testcase_keys
from bpu8.runtime import driver, validate_build
from bpu8.runtime import restored, RestoreCoverage


@pytest.mark.parametrize('before,after,target', [
    ({'a': 1, 'b': 0}, {'a': 0, 'b': 0}, 0),  # any(nonzero) is insufficient.
    ({'a': 1130}, {'a': 1130}, 1130),  # An already-reset nonzero field is insufficient.
    ({'a': 1131}, {'a': 0}, 1130),  # Clearing to zero is wrong for this register.
])
def test_restore_check_rejects_vacuous_or_wrong_transitions(before, after, target):
    with pytest.raises(AssertionError):
        restored(before, after, r'a|b', target)


def test_restore_check_accepts_distinct_nonzero_initial_values():
    restored({'a': 7, 'b': 31}, {'a': 1130, 'b': 0}, r'a|b', {'a': 1130, 'b': 0})


def test_restore_check_requires_real_observed_fields():
    with pytest.raises(AssertionError, match='Missing required observation'):
        restored({'a': 1}, {'a': 0}, r'missing')


def test_restore_coverage_requires_every_field_to_have_a_real_transition():
    coverage = RestoreCoverage({'push': 0, 'pop': 0, 'threshold': 1130})
    coverage.check({'push': 1, 'pop': 0, 'threshold': 1131},
                   {'push': 0, 'pop': 0, 'threshold': 1130})
    with pytest.raises(AssertionError, match='pop'):
        coverage.require_complete()
    coverage.check({'push': 0, 'pop': 1, 'threshold': 1130},
                   {'push': 0, 'pop': 0, 'threshold': 1130})
    assert set(coverage.require_complete()) == {'push', 'pop', 'threshold'}


def test_scala_flush_blocks_do_not_accept_comments_or_else_branches():
    text = 'when(contextFlush) { a := 0.U; for(i <- 0 until 2) { b(i) := 0.U } }.otherwise { old := 1.U }'
    body = compact(''.join(blocks(text)))
    assert 'b(i):=0.U' in body
    assert 'old:=' not in body
    assert compact('// x := 0.U\n a := 1.U /* a := 0.U */') == 'a:=1.U'


@pytest.mark.parametrize('comment_only', [False, True])
def test_rule_rejects_missing_clear_and_wrong_condition(tmp_path, monkeypatch, comment_only):
    import bpu8.contracts as contracts
    target = tmp_path / 'src/main/scala/sample.scala'
    target.parent.mkdir(parents=True)
    target.write_text('when(contextFlush) { /* a := 0.U */ b := 0.U }' if comment_only
                      else 'when(reset) { a := 0.U }')
    monkeypatch.setattr(contracts, 'SOURCE_ROOT', tmp_path)
    source.cache_clear()
    try:
        with pytest.raises(AssertionError):
            Rule('sample.scala', 'flush', ('a := 0.U',)).check()
    finally:
        source.cache_clear()


def test_ports_parse_grouped_declarations_and_comments(tmp_path):
    rtl = tmp_path / 'rtl'
    rtl.mkdir()
    (rtl / 'Demo.sv').write_text('''module Demo(
      input clock, reset, // no width
      input [7:0] first, second, // both 8 bits
      output wire [2:0] result, extra,
      output ready
    ); endmodule''')
    assert driver().module_ports('Demo', tmp_path) == [
        ('input', 1, 'clock'), ('input', 1, 'reset'), ('input', 8, 'first'),
        ('input', 8, 'second'), ('output', 3, 'result'), ('output', 3, 'extra'), ('output', 1, 'ready')]


def test_build_guard_rejects_unidentified_rtl(tmp_path):
    with pytest.raises(AssertionError, match='manifest'):
        validate_build(tmp_path)


def test_duplicate_case_cannot_silently_remove_an_assertion():
    with pytest.raises(AssertionError, match='Duplicate'):
        assert_testcase_keys("CASES = {'UBTB8-01': [original], 'UBTB8-01': [replacement]}")


@pytest.mark.parametrize('changed', ['source', 'rtl', 'disabled'])
def test_build_guard_rejects_stale_or_wrong_configuration(tmp_path, monkeypatch, changed):
    import bpu8.runtime as runtime
    root, src = tmp_path / 'build', tmp_path / 'source'
    (root / 'rtl').mkdir(parents=True)
    src.mkdir()
    source_file, rtl_file = src / 'Test.scala', root / 'rtl/Test.sv'
    source_file.write_text('current source')
    rtl_file.write_text('current RTL')
    digest = lambda path: hashlib.sha256(path.read_bytes()).hexdigest()
    metadata = {'schema': 'bpu8-build/v1', 'source_root': str(src), 'has_bpu_flush': True,
                'source_sha256': {'Test.scala': digest(source_file)},
                'rtl_sha256': {'Test.sv': digest(rtl_file)}}
    monkeypatch.setattr(runtime, 'SOURCE_ROOT', src)
    if changed == 'source':
        source_file.write_text('changed source')
    elif changed == 'rtl':
        rtl_file.write_text('changed RTL')
    else:
        metadata['has_bpu_flush'] = False
    (root / 'bpu8-build.json').write_text(json.dumps(metadata))
    with pytest.raises(AssertionError):
        validate_build(root)
