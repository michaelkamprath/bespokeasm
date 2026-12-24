import pytest
from bespokeasm.assembler.diagnostic_reporter import DiagnosticReporter
from bespokeasm.assembler.line_identifier import LineIdentifier
from bespokeasm.assembler.line_object.preprocessor_line.condition_line import ConditionLine
from bespokeasm.assembler.memory_zone import MemoryZone
from bespokeasm.assembler.preprocessor import Preprocessor
from bespokeasm.assembler.preprocessor.condition import IfPreprocessorCondition
from bespokeasm.assembler.preprocessor.condition_stack import ConditionStack


def _active_lines(source: list[str]) -> list[str]:
    """Return the non-directive lines of ``source`` that are active."""
    reporter = DiagnosticReporter()
    preprocessor = Preprocessor(diagnostic_reporter=reporter)
    stack = ConditionStack(reporter)
    memzone = MemoryZone(16, 0, 0xFFFF, 'GLOBAL')
    active = []
    for line_num, line in enumerate(source, 1):
        if line.startswith('#define '):
            if stack.currently_active(preprocessor):
                preprocessor.create_symbol(line.split()[1], '1')
        elif line.startswith('#'):
            ConditionLine(LineIdentifier(line_num, 'test'), line, '', memzone, preprocessor, stack)
        elif stack.currently_active(preprocessor):
            active.append(line)
    assert stack.open_conditions == []
    return active


@pytest.mark.parametrize('outer, inner, expected', [
    ('1 == 1', '1 == 1', ['before', 'inner', 'after']),
    ('1 == 1', '1 == 2', ['before', 'inner else', 'after']),
    ('1 == 2', '1 == 1', ['outer else']),
    ('1 == 2', '1 == 2', ['outer else']),
])
def test_nested_block_requires_active_enclosing_block(outer, inner, expected):
    assert _active_lines([
        f'#if {outer}', 'before',
        f'#if {inner}', 'inner', '#else', 'inner else', '#endif',
        'after', '#else', 'outer else', '#endif',
    ]) == expected


def test_inactive_outer_block_applies_at_every_depth():
    assert _active_lines([
        '#if 1 == 2', '#if 1 == 1', '#ifndef NOPE', 'deep', '#endif', '#endif', '#endif', 'end',
    ]) == ['end']


def test_conditions_that_cannot_matter_are_not_evaluated(monkeypatch):
    evaluated = []
    original = IfPreprocessorCondition._evaluate_condition

    def record(self, preprocessor):
        evaluated.append(self.lhs_expression)
        return original(self, preprocessor)

    monkeypatch.setattr(IfPreprocessorCondition, '_evaluate_condition', record)
    assert _active_lines([
        '#if 10 == 0',
        '#if 11 == 11', 'a', '#elif 12 == 12', 'b', '#endif',
        '#elif 13 == 13', 'c', 'd',
        '#elif 14 == 14', 'e',
        '#endif',
    ]) == ['c', 'd']
    assert evaluated == ['10', '13']


def test_include_guard_keeps_its_contents():
    guard = ['#ifndef GUARD', '#define GUARD', 'body', '#if 1 == 1', 'nested', '#endif', '#else', 'repeat', '#endif']
    assert _active_lines(guard + guard) == ['body', 'nested', 'repeat']


def test_symbol_defined_in_a_branch_does_not_select_a_later_branch():
    assert _active_lines([
        '#if SYM != 1', '#define SYM', 'first', '#elif SYM == 1', 'second', '#else', 'third', '#endif',
    ]) == ['first']
