from __future__ import annotations

import re
from collections.abc import Callable

from bespokeasm.assembler.diagnostic_reporter import AssemblerError
from bespokeasm.assembler.diagnostic_reporter import InternalAssemblerError
from bespokeasm.assembler.line_identifier import LineIdentifier
from bespokeasm.assembler.line_object import INSTRUCTION_EXPRESSION_PATTERN
from bespokeasm.assembler.preprocessor import Preprocessor
from bespokeasm.assembler.preprocessor.symbol import SYMBOL_PATTERN
from bespokeasm.assembler.symbol_scope.named_scope_manager import ActiveNamedScopeList
from bespokeasm.expression import ExpressionNode
from bespokeasm.expression import ExpressionUseContext
from bespokeasm.expression import parse_expression
from bespokeasm.utilities import PATTERN_CHARACTER_ORDINAL
from bespokeasm.utilities import PATTERN_SYMBOL


# NOTE: the order of the RHS expressions is important, as it determines the order of evaluation. Need to parse the
#       quoted strings first, then the expressions.
PREPROCESSOR_CONDITION_IF_PATTERN = re.compile(
    f'^(?:#if)\\s+({INSTRUCTION_EXPRESSION_PATTERN})\\s+(==|!=|>=|<=|>|<)\\s+'
    f"(?:(?:\\\')(.+)(?:\\\')|(?:\\\")(.+)(?:\\\")|({INSTRUCTION_EXPRESSION_PATTERN}))"
)

PREPROCESSOR_CONDITION_IMPLIED_IF_PATTERN = re.compile(
    fr'^(?:#if)\s+({INSTRUCTION_EXPRESSION_PATTERN})'
)

PREPROCESSOR_CONDITION_ELIF_PATTERN = re.compile(
    f'^(?:#elif)\\s+({INSTRUCTION_EXPRESSION_PATTERN})\\s+(==|!=|>=|<=|>|<)\\s+'
    f"(?:(?:\\\')(.+)(?:\\\')|(?:\\\")(.+)(?:\\\")|({INSTRUCTION_EXPRESSION_PATTERN}))"
)

PREPROCESSOR_CONDITION_IMPLIED_ELIF_PATTERN = re.compile(
    fr'^(?:#elif)\s+({INSTRUCTION_EXPRESSION_PATTERN})'
)

PREPROCESSOR_CONDITION_IFDEF_PATTERN = re.compile(
    fr'^(#ifdef|#ifndef)\s+({SYMBOL_PATTERN}|{PATTERN_SYMBOL})\b'
)

PREPROCESSOR_COMPARISON_OPERATOR_PATTERN = re.compile(
    r'\s+(?:==|!=|>=|<=|>|<)\s+',
)

_QUOTED_STRING_PATTERN = re.compile(r'^(?:"(.*)"|\'(.*)\')$', flags=re.DOTALL)
_CHARACTER_ORDINAL_PATTERN = re.compile(f'^{PATTERN_CHARACTER_ORDINAL}$')


class PreprocessorCondition:
    def __init__(self, line_str: str, line: LineIdentifier):
        self._line_str = line_str
        self._line = line
        self._parent = None

    def __repr__(self) -> str:
        raise NotImplementedError()

    def __str__(self) -> str:
        return self.__repr__()

    def evaluate(self, preprocessor: Preprocessor) -> bool:
        """Evaluates whether this condition is true or false."""
        raise NotImplementedError()

    def is_own_test_true(self, preprocessor: Preprocessor) -> bool:
        """Evaluates only this condition's own test, ignoring the branches before it."""
        return self.evaluate(preprocessor)

    def is_lineage_true(self, preprocessor: Preprocessor) -> bool:
        if self.parent is None:
            return self.evaluate(preprocessor)
        return self.parent.is_lineage_true(preprocessor) or self.evaluate(preprocessor)

    @property
    def parent(self) -> PreprocessorCondition:
        return self._parent

    @property
    def line_id(self) -> LineIdentifier:
        return self._line

    @property
    def directive(self) -> str:
        """The preprocessor directive that introduced this condition, such as ``#if``."""
        return self._line_str.strip().split(None, 1)[0]

    def _check_and_set_parent(self, parent: PreprocessorCondition):
        self._parent = parent

    @parent.setter
    def parent(self, parent: PreprocessorCondition):
        self._check_and_set_parent(parent)

    @property
    def is_dependent(self) -> bool:
        return False


class IfPreprocessorCondition(PreprocessorCondition):
    def __init__(self, line_str: str, line: LineIdentifier):
        super().__init__(line_str, line)
        self._handle_matching(
            line_str, line,
            PREPROCESSOR_CONDITION_IF_PATTERN,
            PREPROCESSOR_CONDITION_IMPLIED_IF_PATTERN,
        )

    def _handle_matching(
                self,
                line_str: str,
                line: LineIdentifier,
                compare_pattern: re.Pattern[str],
                implied_pattern: re.Pattern[str],
            ) -> None:
        stripped_line = line_str.strip()
        match = (
            compare_pattern.match(stripped_line)
            if PREPROCESSOR_COMPARISON_OPERATOR_PATTERN.search(stripped_line)
            else None
        )
        self._warned_undefined_symbols = False
        if match is None:
            match2 = implied_pattern.match(stripped_line)
            if match2 is None:
                raise AssemblerError(line, f'invalid conditional-compilation directive syntax: {line_str}')
            self._matched_length = match2.end()
            self._lhs_expression = match2.group(1)
            self._operator = '!='
            self._rhs_expression = '0'
            self._rhs_quoted = False
        else:
            self._matched_length = match.end()
            self._lhs_expression = match.group(1)
            self._operator = match.group(2)
            self._rhs_expression = next(
                value
                for value in (match.group(3), match.group(4), match.group(5))
                if value is not None
            )
            self._rhs_quoted = match.group(5) is None

    def _warn_undefined_symbols(self, preprocessor: Preprocessor) -> None:
        """Warn once about bare names in the condition that are not preprocessor symbols.

        An undefined name is compared as its own literal text, which is almost never what
        the user meant. Quoted right-hand sides are deliberate text and are not checked.
        """
        if self._warned_undefined_symbols:
            return
        self._warned_undefined_symbols = True
        sides = [self._lhs_expression]
        if not self._rhs_quoted:
            sides.append(self._rhs_expression)
        undefined: list[str] = []
        for side in sides:
            try:
                names = parse_expression(self._line, side, preprocessor.default_numeric_base).contained_labels()
            except AssemblerError:
                continue
            for name in sorted(names):
                if preprocessor.get_symbol(name) is None and name not in undefined:
                    undefined.append(name)
        for name in undefined:
            preprocessor.diagnostic_reporter.warn(
                self._line,
                f'preprocessor symbol "{name}" is not defined; {self.directive} compares it as the literal '
                f'text "{name}" (use #ifdef or #ifndef to test whether a symbol is defined)',
            )

    def __repr__(self) -> str:
        return f'IfPreprocessorCondition<#if {self._lhs_expression} {self._operator} {self._rhs_expression}>'

    @property
    def lhs_expression(self) -> str:
        """Return the source expression on the left side of the comparison."""
        return self._lhs_expression

    @property
    def operator(self) -> str:
        """Return the normalized comparison operator."""
        return self._operator

    @property
    def rhs_expression(self) -> str:
        """Return the source expression on the right side of the comparison."""
        return self._rhs_expression

    @property
    def is_complete(self) -> bool:
        """Return whether parsing consumed the complete condition string."""
        return self._matched_length == len(self._line_str.strip())

    def _check_and_set_parent(self, parent: PreprocessorCondition):
        raise AssemblerError(self._line, '#if cannot follow #else or #elif without a closing #endif')

    def _evaluate_condition(self, preprocessor: Preprocessor) -> bool:
        # Check if this is a PURE language version expression (not mixed with other symbols)
        from bespokeasm.assembler.preprocessor.language_version_evaluator import LanguageVersionEvaluator

        # Check for mixed expressions by examining LHS and RHS separately
        lhs_has_lang_symbols = LanguageVersionEvaluator.contains_language_version_symbols(self._lhs_expression)
        rhs_has_lang_symbols = LanguageVersionEvaluator.contains_language_version_symbols(self._rhs_expression)

        # Check for mixed indicators in LHS or RHS
        mixed_indicators = ['&&', '||', '&', '|', '^', '(', ')']
        lhs_has_mixed = any(indicator in self._lhs_expression for indicator in mixed_indicators)
        rhs_has_mixed = any(indicator in self._rhs_expression for indicator in mixed_indicators)

        if (lhs_has_lang_symbols or rhs_has_lang_symbols) and (lhs_has_mixed or rhs_has_mixed):
            # Mixed expression detected - provide helpful error message
            expression = f'{self._lhs_expression} {self._operator} {self._rhs_expression}'
            preprocessor.diagnostic_reporter.error(
                self._line,
                'Mixed expressions containing language version symbols are not supported. '
                f'Expression "{expression}" contains both language version symbols and complex operators/grouping. '
                'Use separate #if blocks for each condition instead.',
            )

        expression = f'{self._lhs_expression} {self._operator} {self._rhs_expression}'
        if LanguageVersionEvaluator.contains_language_version_symbols(expression):
            # Check if it's a pure language version expression or mixed
            if LanguageVersionEvaluator.is_pure_language_version_expression(expression):
                # Use the shared language version evaluator for pure expressions
                return LanguageVersionEvaluator.evaluate_expression(expression, preprocessor, self._line)

        # Fall back to original evaluation logic for non-language-version expressions
        self._warn_undefined_symbols(preprocessor)
        lhs_resolved = preprocessor.resolve_symbols(self._line, self._lhs_expression)
        rhs_resolved = preprocessor.resolve_symbols(self._line, self._rhs_expression)

        # Quoted text is a string: a quoted right-hand side as written (its quotes were removed
        # when the directive was parsed), or a side whose symbol's value is quoted, as in
        # `#define NAME "text"`. A string is compared as text and never parsed as an expression.
        lhs_string = self._quoted_string_value(lhs_resolved)
        rhs_string = rhs_resolved if self._rhs_quoted else self._quoted_string_value(rhs_resolved)
        if lhs_string is not None or rhs_string is not None:
            lhs_value = lhs_string if lhs_string is not None else self._comparison_text(lhs_resolved)
            rhs_value = rhs_string if rhs_string is not None else self._comparison_text(rhs_resolved)
            return self._compare(lhs_value, rhs_value)

        lhs_expression: ExpressionNode = parse_expression(
            self._line,
            lhs_resolved,
            preprocessor.default_numeric_base,
            context=ExpressionUseContext.PREPROCESSOR_CONDITION,
        )
        rhs_expression: ExpressionNode = parse_expression(
            self._line,
            rhs_resolved,
            preprocessor.default_numeric_base,
            context=ExpressionUseContext.PREPROCESSOR_CONDITION,
        )

        if len(lhs_expression.contained_labels()) > 0 or len(rhs_expression.contained_labels()) > 0:
            # must do a string comparison
            lhs_value = lhs_resolved
            rhs_value = rhs_resolved
        else:
            # can do a numeric comparison. Note that label scopes and active named scopes are not used here as
            # preprocessor conditions are not evaluated in a specific context.
            active_scopes = ActiveNamedScopeList.empty(preprocessor.diagnostic_reporter)
            lhs_value = lhs_expression.get_value(None, active_scopes, self._line)
            rhs_value = rhs_expression.get_value(None, active_scopes, self._line)
        return self._compare(lhs_value, rhs_value)

    def _compare(self, lhs_value, rhs_value) -> bool:
        if self._operator == '==':
            return lhs_value == rhs_value
        elif self._operator == '!=':
            return lhs_value != rhs_value
        elif self._operator == '>':
            return lhs_value > rhs_value
        elif self._operator == '>=':
            return lhs_value >= rhs_value
        elif self._operator == '<':
            return lhs_value < rhs_value
        elif self._operator == '<=':
            return lhs_value <= rhs_value
        else:
            raise InternalAssemblerError(self._line, f'Unknown operator {self._operator}')

    def evaluate(self, preprocessor: Preprocessor) -> bool:
        return self._evaluate_condition(preprocessor)

    @staticmethod
    def _quoted_string_value(text: str) -> str | None:
        """Return the text inside a quoted string, or None if ``text`` is not one.

        A single-quoted single character, such as ``'A'``, is a character ordinal in
        expressions, so it is not a string here.
        """
        stripped = text.strip()
        if _CHARACTER_ORDINAL_PATTERN.match(stripped):
            return None
        match = _QUOTED_STRING_PATTERN.match(stripped)
        if match is None:
            return None
        return match.group(1) if match.group(1) is not None else match.group(2)

    @staticmethod
    def _comparison_text(text: str) -> str:
        """Return a side's text for a string comparison, without the quotes of a character ordinal."""
        stripped = text.strip()
        if _CHARACTER_ORDINAL_PATTERN.match(stripped):
            return stripped[1:-1]
        return stripped


class ElifPreprocessorCondition(IfPreprocessorCondition):
    def __init__(self, line_str: str, line: LineIdentifier):
        # skipping the super() init here as we need for it to not do the matching
        self._line_str = line_str
        self._line = line

        self._handle_matching(
            line_str, line,
            PREPROCESSOR_CONDITION_ELIF_PATTERN,
            PREPROCESSOR_CONDITION_IMPLIED_ELIF_PATTERN,
        )

    def __repr__(self) -> str:
        return f'ElifPreprocessorCondition<#elif {self._lhs_expression} {self._operator} {self._rhs_expression}>'

    def _check_and_set_parent(self, parent: PreprocessorCondition):
        if isinstance(parent, ElifPreprocessorCondition) or isinstance(parent, IfPreprocessorCondition):
            self._parent = parent
        else:
            raise AssemblerError(self._line, '#elif must follow an #if, #ifdef, #ifndef, or #elif; it cannot follow #else')

    @property
    def is_dependent(self) -> bool:
        return True

    def evaluate(self, preprocessor: Preprocessor) -> bool:
        # if the parent is true, this should be false regardless
        # if its condition evaluates true. If the parent lineage is false,
        # this should evaluate to true if its condition evaluates true.
        if self.parent is None:
            raise InternalAssemblerError(self._line, f'parent condition not set for {self}')
        if self.parent.is_lineage_true(preprocessor):
            return False
        return self._evaluate_condition(preprocessor)

    def is_own_test_true(self, preprocessor: Preprocessor) -> bool:
        return self._evaluate_condition(preprocessor)


class IfdefPreprocessorCondition(PreprocessorCondition):
    def __init__(
        self,
        line_str: str,
        line: LineIdentifier,
        is_label_defined: Callable[[str], bool] | None = None,
    ):
        """``is_label_defined`` says whether a label or constant of that name is defined on a line
        read before this one. Without it, only preprocessor symbols are tested."""
        super().__init__(line_str, line)
        self._is_label_defined = is_label_defined

        match = PREPROCESSOR_CONDITION_IFDEF_PATTERN.match(line_str.strip())
        if match is None:
            raise AssemblerError(line, f'invalid conditional-compilation directive syntax: {line_str}')
        self._is_ifndef = match.group(1) == '#ifndef'
        self._symbol = match.group(2)

    def __repr__(self) -> str:
        return f'IfdefPreprocessorCondition<{"#ifndef" if self._is_ifndef else "#ifdef"} {self._symbol}>'

    def _check_and_set_parent(self, parent: PreprocessorCondition):
        raise AssemblerError(self._line, '#ifdef/#ifndef cannot follow #else or #elif without a closing #endif')

    def evaluate(self, preprocessor: Preprocessor) -> bool:
        is_defined = preprocessor.get_symbol(self._symbol) is not None or (
            self._is_label_defined is not None and self._is_label_defined(self._symbol)
        )
        return is_defined != self._is_ifndef


class ElsePreprocessorCondition(PreprocessorCondition):
    def __init__(self, line_str: str, line: LineIdentifier):
        super().__init__(line_str, line)

    def __repr__(self) -> str:
        return 'ElsePreprocessorCondition<#else>'

    def _check_and_set_parent(self, parent: PreprocessorCondition):
        if isinstance(parent, ElsePreprocessorCondition) or isinstance(parent, EndifPreprocessorCondition):
            raise AssemblerError(
                self._line,
                '#else must follow an #if, #ifdef, #ifndef, or #elif; only one #else is allowed per conditional block',
            )
        self._parent = parent

    @property
    def is_dependent(self) -> bool:
        return True

    def evaluate(self, preprocessor: Preprocessor) -> bool:
        if self.parent is None:
            raise InternalAssemblerError(self._line, f'parent condition not set for {self}')
        return not self.parent.is_lineage_true(preprocessor)

    def is_own_test_true(self, preprocessor: Preprocessor) -> bool:
        return True


class EndifPreprocessorCondition(PreprocessorCondition):
    def __init__(self, line_str: str, line: LineIdentifier):
        super().__init__(line_str, line)

    def __repr__(self) -> str:
        return 'EndifPreprocessorCondition<#endif>'

    def _check_and_set_parent(self, parent: PreprocessorCondition):
        if isinstance(parent, EndifPreprocessorCondition):
            raise AssemblerError(self._line, '#endif has no matching #if, #ifdef, or #ifndef')
        self._parent = parent

    @property
    def is_dependent(self) -> bool:
        return True

    def evaluate(self, preprocessor: Preprocessor) -> bool:
        return True


class MutePreprocessorCondition(PreprocessorCondition):
    def __init__(self, line_str: str, line: LineIdentifier):
        super().__init__(line_str, line)

    def __repr__(self) -> str:
        return f'MutePreprocessorCondition<{self.self._line_str}>'

    def evaluate(self, preprocessor: Preprocessor) -> bool:
        return True


class UnmutePreprocessorCondition(PreprocessorCondition):
    def __init__(self, line_str: str, line: LineIdentifier):
        super().__init__(line_str, line)

    def __repr__(self) -> str:
        return f'UnmutePreprocessorCondition<{self.self._line_str}>'

    def evaluate(self, preprocessor: Preprocessor) -> bool:
        return True
