"""8b59bf5 checklist/source contracts; never counts as RTL simulation proof.

Rules live beside their module tests.  Whitespace and comments are ignored;
flush rules inspect the actual brace-delimited assignment block.  The table
mapping is exact, so deleting a checklist row cannot silently delete a test.
"""
from __future__ import annotations

from dataclasses import dataclass
import ast
from functools import lru_cache
import hashlib
import os
from pathlib import Path
import re

WORKSPACE = Path(__file__).resolve().parents[6]
SOURCE_ROOT = Path(os.getenv('TB_BPU8_SOURCE_ROOT', WORKSPACE / 'XiangShan-timing-fense-8b59bf5')).resolve()
PLAN_ROOT = WORKSPACE / 'XiangShan-BPU/function-list/BPUFlush-kmh-v3-8b59bf5'
MODULES = ('fallthrough', 'ubtb', 'abtb', 'utage', 'uras', 'mbtb', 'tage', 'sc',
           'ittage', 'ras', 'phr', 'commonhr', 'bpu')


def strip_comments(text):
    # Preserve quoted Scala strings, including URLs containing //.
    return re.sub(r'"(?:\\.|[^"\\])*"|/\*[\s\S]*?\*/|//[^\n]*',
                  lambda m: m[0] if m[0].startswith('"') else ' ', text)


def compact(text):
    return re.sub(r'\s+', '', strip_comments(text))


@lru_cache(maxsize=None)
def source(relative):
    path = SOURCE_ROOT / 'src/main/scala' / relative
    assert path.is_file(), f'Missing selected source: {path}'
    return strip_comments(path.read_text(encoding='utf-8'))


def blocks(text, condition='contextFlush'):
    """Find when(condition) bodies, excluding the following elsewhen/otherwise."""
    result = []
    for match in re.finditer(r'when\(\s*' + re.escape(condition) + r'\s*\)\s*\{', text):
        start, depth = match.end(), 1
        for end in range(start, len(text)):
            depth += (text[end] == '{') - (text[end] == '}')
            if not depth:
                result.append(text[start:end])
                break
        else:
            raise AssertionError('Unterminated Scala when block')
    return result


@dataclass(frozen=True)
class Rule:
    file: str
    kind: str
    terms: tuple[str, ...]
    condition: str = 'contextFlush'

    def check(self):
        assert self.kind in ('contains', 'absent', 'flush', 'not_flush'), self.kind
        text = source(self.file)
        if self.kind in ('flush', 'not_flush'):
            actual = compact('\n'.join(blocks(text, self.condition)))
            assert actual, f'{self.file}: missing when({self.condition}) block'
        else:
            actual = compact(text)
        for term in self.terms:
            present = compact(term) in actual
            assert present == (self.kind not in ('absent', 'not_flush')), (
                f'{self.file}: {self.kind}({self.condition}) failed for {term!r}')


def rule(file, *terms):
    return Rule('xiangshan/frontend/' + file, 'contains', terms)


def flush(file, *terms, condition='contextFlush'):
    return Rule('xiangshan/frontend/' + file, 'flush', terms, condition)


def absent(file, *terms):
    return Rule('xiangshan/frontend/' + file, 'absent', terms)


def retained(file, *terms, condition='contextFlush'):
    return Rule('xiangshan/frontend/' + file, 'not_flush', terms, condition)


def external(file, *terms):
    return Rule(file, 'contains', terms)


def rows(module):
    result = {}
    path = PLAN_ROOT / (module + '.md')
    for number, line in enumerate(path.read_text(encoding='utf-8').splitlines(), 1):
        match = re.match(r'^\|\s*([A-Z]+8-\d+)\s+(.+)', line)
        if match:
            point = match[1]
            assert point not in result, f'{path}:{number}: duplicate {point}'
            result[point] = {'line': number, 'requirement': line}
    assert result, f'{path}: no current checklist rows'
    return result


def assert_testcase_keys(text):
    assignments = [node for node in ast.parse(text).body if isinstance(node, ast.Assign)
                   and any(isinstance(target, ast.Name) and target.id == 'CASES' for target in node.targets)]
    assert len(assignments) == 1 and isinstance(assignments[0].value, ast.Dict), 'Expected one literal CASES map'
    keys = assignments[0].value.keys
    assert all(isinstance(key, ast.Constant) and isinstance(key.value, str) for key in keys), 'Nonliteral CASES key'
    values = [key.value for key in keys]
    assert len(values) == len(set(values)), 'Duplicate CASES keys would silently discard assertions'


def assert_mapping(module, cases):
    path = Path(__file__).parents[1] / 'tests' / f'test_{module}_functions.py'
    assert_testcase_keys(path.read_text(encoding='utf-8'))
    expected = set(rows(module))
    assert expected == set(cases), {'module': module, 'missing': sorted(expected - cases.keys()),
                                    'obsolete': sorted(cases.keys() - expected)}
    assert all(checks and all(isinstance(c, Rule) for c in checks) for checks in cases.values())


def check_case(module, point, checks, request):
    row = rows(module)[point]
    request.node.user_properties.extend([
        ('function_points', point), ('coverage_kind', 'source_only'),
        ('function_list', str(PLAN_ROOT / (module + '.md'))),
        ('function_list_line', row['line']), ('requirement', row['requirement']),
        ('source_root', str(SOURCE_ROOT)),
    ])
    assert checks, f'{point}: no executable assertions'
    for check in checks:
        check.check()


def write_buffer_rules():
    f = 'bpu/WriteBuffer.scala'
    return {
        'clear': (flush(f, 'nextShadowValid(nRows)(i) := false.B'),
                  flush(f, 'nextDirty(nRows)(i) := false.B', condition='flush || contextFlush')),
        'payload': (retained(f, 'entries :=', 'plru'), rule(f, 'shadowValid')),
        'optional': (rule(f, 'Option.when(hasContextFlush)', 'hasContextFlush: Boolean = false'),),
    }


def replacer_rules():
    return (flush('bpu/replacer/ReplacerState.scala', 'states.foreach(_ := 0.U)'),)


def plan_hash(module):
    return hashlib.sha256((PLAN_ROOT / (module + '.md')).read_bytes()).hexdigest()
