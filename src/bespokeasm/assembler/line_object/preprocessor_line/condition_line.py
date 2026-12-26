from collections.abc import Callable

import bespokeasm.assembler.preprocessor.condition as condition
from bespokeasm.assembler.diagnostic_reporter import AssemblerError
from bespokeasm.assembler.line_identifier import LineIdentifier
from bespokeasm.assembler.line_object.preprocessor_line import PreprocessorLine
from bespokeasm.assembler.memory_zone import MemoryZone
from bespokeasm.assembler.preprocessor import Preprocessor
from bespokeasm.assembler.preprocessor.condition_stack import ConditionStack
from bespokeasm.assembler.symbol_scope import SymbolScope
from bespokeasm.assembler.symbol_scope.named_scope_manager import ActiveNamedScopeList


CONDITIONAL_LINE_PREFIX_LIST = ['#if ', '#ifdef ', '#ifndef ', '#elif ', '#else', '#endif', '#mute', '#emit', '#unmute']


class ConditionLine(PreprocessorLine):
    @staticmethod
    def _label_lookup(
        symbol_scope: SymbolScope | None,
        active_named_scopes: ActiveNamedScopeList | None,
    ) -> Callable[[str], bool] | None:
        """Return a test for whether a label or constant resolves at this line, or None without a scope."""
        if symbol_scope is None:
            return None
        if active_named_scopes is None:
            return symbol_scope.is_label_defined
        return lambda label: active_named_scopes.named_scope_manager.is_label_defined(
            label,
            symbol_scope,
            active_named_scopes,
        )

    def __init__(
                self,
                line_id: LineIdentifier,
                instruction: str,
                comment: str,
                memzone: MemoryZone,
                preprocessor: Preprocessor,
                condition_stack: ConditionStack,
                symbol_scope: SymbolScope | None = None,
                active_named_scopes: ActiveNamedScopeList | None = None,
            ):
        """``symbol_scope`` and ``active_named_scopes`` are the scope context at this line; with
        them, ``#ifdef`` and ``#ifndef`` also see the labels and constants defined so far."""
        super().__init__(line_id, instruction, comment, memzone)

        if instruction.startswith('#if '):
            self._condition = condition.IfPreprocessorCondition(instruction, line_id)
        elif instruction.startswith('#elif '):
            self._condition = condition.ElifPreprocessorCondition(instruction, line_id)
        elif instruction == '#else':
            self._condition = condition.ElsePreprocessorCondition(instruction, line_id)
        elif instruction == '#endif':
            self._condition = condition.EndifPreprocessorCondition(instruction, line_id)
        elif instruction.startswith('#ifdef ') or instruction.startswith('#ifndef '):
            self._condition = condition.IfdefPreprocessorCondition(
                instruction,
                line_id,
                ConditionLine._label_lookup(symbol_scope, active_named_scopes),
            )
        elif instruction == '#mute':
            self._condition = condition.MutePreprocessorCondition(instruction, line_id)
        elif instruction == '#unmute' or instruction == '#emit':
            self._condition = condition.UnmutePreprocessorCondition(instruction, line_id)
        else:
            raise AssemblerError(line_id, f'invalid conditional-compilation directive: {instruction}')

        if (
            isinstance(
                self._condition,
                (condition.IfPreprocessorCondition, condition.ElifPreprocessorCondition),
            )
            and not self._condition.is_complete
        ):
            preprocessor.diagnostic_reporter.error(
                line_id,
                f'invalid conditional-compilation directive syntax: {instruction}',
            )

        try:
            condition_stack.process_condition(self._condition, preprocessor)
        except IndexError:
            directive = instruction.split(None, 1)[0]
            preprocessor.diagnostic_reporter.error(
                line_id,
                f'{directive} has no matching #if, #ifdef, or #ifndef',
            )

    def __repr__(self) -> str:
        return f'ConditionLine<{self._line_id}>'

    @property
    def compilable(self) -> bool:
        return True
