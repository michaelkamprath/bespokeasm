#
# This expression parser was heavily inspired by:
#       https://github.com/gnebehay/parser
#
# To use this class, import the following:
#
#    from bespokeasm.expression import parse_expression, ExpressionNode
#
import enum
import operator
import re

from bespokeasm.assembler.diagnostic_reporter import AssemblerError
from bespokeasm.assembler.diagnostic_reporter import ExpressionSyntaxError
from bespokeasm.assembler.diagnostic_reporter import InternalAssemblerError
from bespokeasm.assembler.line_identifier import LineIdentifier
from bespokeasm.assembler.symbol_scope import SymbolScope
from bespokeasm.assembler.symbol_scope.flow_symbols import FlowSymbolError
from bespokeasm.assembler.symbol_scope.named_scope_manager import ActiveNamedScopeList
from bespokeasm.utilities import expression_syntax_of
from bespokeasm.utilities import ExpressionSyntax
from bespokeasm.utilities import is_explicit_numeric_string
from bespokeasm.utilities import is_unprefixed_numeric_string
from bespokeasm.utilities import is_valid_label
from bespokeasm.utilities import normalize_default_numeric_base
from bespokeasm.utilities import parse_numeric_string
from bespokeasm.utilities import PATTERN_CHARACTER_ORDINAL
from bespokeasm.utilities import PATTERN_HEX

EXPRESSION_PARTS_PATTERN = \
    r'(?:(?:\%|b)[01]+|{}|[\+\-\*\/\&\|\^\(\)\~]|>>|<<|%|COUNTER\(|LSB\(|BYTE\d\(|(?:\.|_)?\w+|{}|[><])'.format(
        PATTERN_HEX,
        PATTERN_CHARACTER_ORDINAL,
    )


class ExpressionUseContext(enum.Enum):
    """The assembly context in which an expression is consumed."""

    OPERAND_VALUE = 'operand_value'
    DATA_VALUE = 'data_value'
    FLOW_DIRECTIVE = 'flow_directive'
    LAYOUT = 'layout'
    PREPROCESSOR_CONDITION = 'preprocessor_condition'
    INSTRUCTION_SELECTION = 'instruction_selection'


class TokenType(enum.Enum):
    T_NUM = 0
    T_LABEL = 1
    T_LABEL_OR_NUM = 2
    T_NEGATION = 3
    T_RIGHT_SHIFT = 4
    T_LEFT_SHIFT = 5
    T_PLUS = 6
    T_MINUS = 7
    T_MULT = 8
    T_DIV = 9
    T_MOD = 10
    T_AND = 11
    T_OR = 12
    T_XOR = 13
    T_LSB = 14
    T_BYTE = 15
    T_LPAR = 16
    T_RPAR = 17
    T_END = 18
    T_COUNTER = 19
    T_COMPLEMENT = 20
    T_LOW_PART = 21
    T_HIGH_PART = 22
    T_CURRENT_ADDRESS = 23


# Prefix operators that apply to the single term after them.
_TERM_PREFIX_TOKENS = (TokenType.T_COMPLEMENT, TokenType.T_LOW_PART, TokenType.T_HIGH_PART)
_LOW_HIGH_TOKENS = (TokenType.T_LOW_PART, TokenType.T_HIGH_PART)
# Tokens that open a parenthesized scope, and the prefixes that may come before a whole-expression
# `<`/`>` at the start of one.
_SCOPE_OPENING_TOKENS = (TokenType.T_LPAR, TokenType.T_LSB, TokenType.T_BYTE, TokenType.T_COUNTER)
_SCOPE_START_PREFIX_TOKENS = (TokenType.T_COMPLEMENT, TokenType.T_MINUS, *_LOW_HIGH_TOKENS)
# After any of these tokens the next token must be a value (a term), not an operator.
_VALUE_EXPECTED_AFTER = {
    TokenType.T_PLUS, TokenType.T_MINUS, TokenType.T_MULT, TokenType.T_DIV, TokenType.T_MOD,
    TokenType.T_AND, TokenType.T_OR, TokenType.T_XOR, TokenType.T_LEFT_SHIFT, TokenType.T_RIGHT_SHIFT,
    TokenType.T_LPAR, TokenType.T_LSB, TokenType.T_BYTE, TokenType.T_COUNTER,
    TokenType.T_COMPLEMENT, TokenType.T_LOW_PART, TokenType.T_HIGH_PART,
}
CURRENT_ADDRESS_UNAVAILABLE_MESSAGE = (
    '"*" (the current address) is only available in instruction operands and data values; use a label'
)


class ExpressionNode:
    _operations = {
        TokenType.T_PLUS: operator.add,
        TokenType.T_MINUS: operator.sub,
        TokenType.T_MULT: operator.mul,
        TokenType.T_DIV: operator.truediv,
        TokenType.T_MOD: operator.mod,
        TokenType.T_AND: operator.and_,
        TokenType.T_OR: operator.or_,
        TokenType.T_XOR: operator.xor,
        TokenType.T_RIGHT_SHIFT: operator.rshift,
        TokenType.T_LEFT_SHIFT: operator.lshift,
        TokenType.T_NEGATION: operator.neg,
        TokenType.T_COMPLEMENT: operator.invert,
    }

    def __init__(self, token_type: TokenType, value=None, default_numeric_base: str = 'decimal'):
        self.token_type = token_type
        self.value = value
        self.default_numeric_base = normalize_default_numeric_base(default_numeric_base)
        self.left_child: ExpressionNode = None
        self.right_child: ExpressionNode = None
        # Set on a `<`/`>` that applies to the rest of its scope rather than one term.
        self.applies_to_rest = False
        self._is_unary = token_type in [
            TokenType.T_BYTE,
            TokenType.T_LSB,
            TokenType.T_COUNTER,
        ]

    def __repr__(self):
        return str(self)

    def __str__(self):
        return f'<ExpressionNode: type={self.token_type}, value="{self.value}">'

    @property
    def is_unary(self) -> bool:
        return self.token_type in [
            TokenType.T_BYTE,
            TokenType.T_LSB,
            TokenType.T_COUNTER,
            TokenType.T_NEGATION,
            TokenType.T_COMPLEMENT,
            TokenType.T_LOW_PART,
            TokenType.T_HIGH_PART,
        ]

    @property
    def expression_context(self) -> ExpressionUseContext | None:
        """Return the use context attached by deferred analysis parsing."""
        return getattr(self, '_expression_context', None)

    def deferred_flow_nodes(self) -> tuple:
        """Return deferred flow-expression nodes in source-tree order."""
        nodes = []
        if self.token_type == TokenType.T_COUNTER:
            nodes.append(self)
        if self.left_child is not None:
            nodes.extend(self.left_child.deferred_flow_nodes())
        if not self.is_unary and self.right_child is not None:
            nodes.extend(self.right_child.deferred_flow_nodes())
        return tuple(nodes)

    def coordinate_candidate_nodes(self) -> tuple:
        """Return label leaves that may name counter coordinates.

        A bare counter-coordinate reference is lexically indistinguishable
        from an ordinary label, so candidacy is decided by the analysis pass
        via scope lookup; non-coordinate labels pass through untouched.
        ``T_LABEL_OR_NUM`` tokens are excluded because their numeric fallback
        outranks any coordinate interpretation.
        """
        if self.token_type == TokenType.T_COUNTER:
            # The argument is a counter name operand, never a value.
            return ()
        nodes = []
        if (
            self.token_type == TokenType.T_LABEL
            and self.left_child is None
            and self.right_child is None
        ):
            nodes.append(self)
        if self.left_child is not None:
            nodes.extend(self.left_child.coordinate_candidate_nodes())
        if not self.is_unary and self.right_child is not None:
            nodes.extend(self.right_child.coordinate_candidate_nodes())
        return tuple(nodes)

    def resolve_flow_value(self, value: int) -> None:
        """Attach the value computed by the static-analysis pass."""
        if self.token_type not in [TokenType.T_COUNTER, TokenType.T_LABEL]:
            raise TypeError('only flow-expression nodes can receive a flow value')
        self._resolved_flow_value = value

    def _numeric_value(
        self,
        symbol_scope: SymbolScope | None,
        active_named_scopes: ActiveNamedScopeList,
        line_id: LineIdentifier,
    ) -> int:
        if self.token_type == TokenType.T_NUM:
            return self.value
        elif self.token_type in [TokenType.T_LABEL, TokenType.T_LABEL_OR_NUM]:
            if symbol_scope is None:
                if self.token_type == TokenType.T_LABEL_OR_NUM:
                    return parse_numeric_string(self.value, self.default_numeric_base)
                raise InternalAssemblerError(line_id, f'Label {self.value} has no symbol scope = {self}')
            # in ths case value is a label
            if active_named_scopes is not None:
                val = active_named_scopes.named_scope_manager.get_label_value(
                    self.value, symbol_scope, active_named_scopes, line_id
                )
            else:
                val = symbol_scope.get_label_value(self.value, line_id)
            if val is None:
                # The numeric fallback must win before any coordinate lookup:
                # a token that is a valid numeral in the default base resolved
                # numerically before flow counters existed, and strip
                # equivalence requires it to keep doing so. Coordinate
                # diagnostics apply only to otherwise-unresolvable references.
                if self.token_type == TokenType.T_LABEL_OR_NUM:
                    return parse_numeric_string(self.value, self.default_numeric_base)
                if hasattr(self, '_resolved_flow_value'):
                    return self._resolved_flow_value
                coordinate = (
                    active_named_scopes.named_scope_manager.get_counter_coordinate(
                        self.value,
                        symbol_scope,
                        active_named_scopes,
                    )
                    if active_named_scopes is not None
                    else symbol_scope.get_counter_coordinate(self.value)
                )
                if coordinate is not None:
                    raise FlowSymbolError(
                        f'counter coordinate "{self.value}" resolves only in '
                        'instruction operand values, data values, and flow '
                        'directives'
                    )
                raise AssemblerError(line_id, self._unknown_label_message(self.value, symbol_scope))
            return val
        else:
            # this wasn't a numeric value
            raise AssemblerError(line_id, f'"{self.value}" does not have a numeric value')

    def _compute(
        self,
        symbol_scope: SymbolScope,
        active_named_scopes: ActiveNamedScopeList,
        line_id: LineIdentifier,
        current_address: int | None = None,
    ) -> int:
        if self.token_type in [TokenType.T_NUM, TokenType.T_LABEL, TokenType.T_LABEL_OR_NUM]:
            return self._numeric_value(symbol_scope, active_named_scopes, line_id)
        if self.token_type == TokenType.T_CURRENT_ADDRESS:
            if current_address is None:
                raise AssemblerError(line_id, CURRENT_ADDRESS_UNAVAILABLE_MESSAGE)
            return current_address
        if self.token_type == TokenType.T_COUNTER:
            if hasattr(self, '_resolved_flow_value'):
                return self._resolved_flow_value
            # DiagnosticReporter is fail-fast, so ordinary compilation never
            # reaches this backstop after analysis reports an unresolved flow
            # operand. If reporting becomes accumulating, the assembler must
            # skip byte generation whenever recorded errors remain; this
            # RuntimeError intentionally continues to guard against emitting a
            # guessed value in the meantime.
            raise RuntimeError(
                'deferred flow expression reached numeric evaluation before '
                'the static-analysis pass resolved it'
            )
        if self.token_type in [TokenType.T_LOW_PART, TokenType.T_HIGH_PART]:
            # `<` is the low word of the value and `>` the word above it; a `<`/`>` node's value
            # is the instruction set's word size. With 8-bit words these are the low and high byte.
            word_size = self.value
            arg_value = int(self.left_child._compute(symbol_scope, active_named_scopes, line_id, current_address))
            if self.token_type == TokenType.T_HIGH_PART:
                arg_value >>= word_size
            return arg_value & ((1 << word_size) - 1)
        if self.token_type in [TokenType.T_LSB, TokenType.T_BYTE]:
            byte_idx = 0
            if self.token_type == TokenType.T_BYTE:
                byte_idx = int(self.value[4])
            arg_value = int(self.left_child._compute(symbol_scope, active_named_scopes, line_id, current_address))
            byte_count = max(((abs(arg_value).bit_length() + 7) // 8), byte_idx+1)
            masked_arg = arg_value & (2**(8 * byte_count) - 1)
            try:
                arg_value_bytes = masked_arg.to_bytes(byte_count, byteorder='little', signed=False)
            except OverflowError as oe:
                raise AssemblerError(
                    line_id,
                    f'could not convert value "{arg_value}" to bytes (masked value = {masked_arg}): {oe}',
                ) from oe
            return arg_value_bytes[byte_idx]
        elif self.token_type == TokenType.T_NEGATION:
            arg_value = self.left_child._compute(symbol_scope, active_named_scopes, line_id, current_address)
            operation = ExpressionNode._operations[self.token_type]
            return operation(arg_value)
        elif self.token_type == TokenType.T_COMPLEMENT:
            arg_value = int(self.left_child._compute(symbol_scope, active_named_scopes, line_id, current_address))
            return ~arg_value
        else:
            left_result = self.left_child._compute(symbol_scope, active_named_scopes, line_id, current_address)
            right_result = self.right_child._compute(symbol_scope, active_named_scopes, line_id, current_address)
            operation = ExpressionNode._operations[self.token_type]
            if self.token_type in [
                        TokenType.T_AND,
                        TokenType.T_OR,
                        TokenType.T_XOR,
                        TokenType.T_LEFT_SHIFT,
                        TokenType.T_RIGHT_SHIFT
                    ]:
                left_result = int(left_result)
                right_result = int(right_result)
            elif self.token_type in [TokenType.T_DIV, TokenType.T_MOD]:
                left_result = float(left_result)
                right_result = float(right_result)
                if right_result == 0:
                    raise AssemblerError(line_id, f'division by zero in expression ({self.value} by 0)')
            return operation(left_result, right_result)

    def get_value(
        self,
        symbol_scope: SymbolScope,
        active_named_scopes: ActiveNamedScopeList,
        line_id: LineIdentifier,
        current_address: int | None = None,
    ) -> int:
        """Evaluate the expression. ``current_address`` is the value of ``*``; when it is
        ``None`` (constants, directives, preprocessor conditions) ``*`` is an error."""
        calculated_value = self._compute(symbol_scope, active_named_scopes, line_id, current_address)
        return int(calculated_value)

    def uses_current_address(self) -> bool:
        """Whether the expression refers to ``*``, the current address."""
        if self.token_type == TokenType.T_CURRENT_ADDRESS:
            return True
        return any(
            child is not None and child.uses_current_address()
            for child in (self.left_child, self.right_child)
        )

    def contains_register_labels(self, register_labels: set[str]) -> bool:
        if self.token_type == TokenType.T_COUNTER:
            return False
        if self.token_type in [TokenType.T_LABEL, TokenType.T_LABEL_OR_NUM]:
            return self.value in register_labels
        if self.token_type == TokenType.T_NUM:
            return False
        if self.left_child is not None and self.left_child.contains_register_labels(register_labels):
            return True
        if not self.is_unary and self.right_child is not None:
            return self.right_child.contains_register_labels(register_labels)
        return False

    def contained_labels(self) -> set[str]:
        if self.token_type == TokenType.T_COUNTER:
            return set()
        if self.token_type == TokenType.T_LABEL:
            return {self.value}
        elif self.token_type in [TokenType.T_NUM, TokenType.T_LABEL_OR_NUM, TokenType.T_CURRENT_ADDRESS]:
            return set()
        left_result: set[str] = self.left_child.contained_labels()
        right_result: set[str] = set()
        if not self.is_unary:
            right_result = self.right_child.contained_labels()
        return left_result.union(right_result)

    @staticmethod
    def _unknown_label_message(label: str, symbol_scope: SymbolScope | None = None) -> str:
        """Describe an unresolved label, with a hint about scope rules when the prefix implies one."""
        message = f'unknown label "{label}"'
        formats = symbol_scope.format_scoped_constant_formats(label) if symbol_scope is not None else []
        if formats:
            from bespokeasm.assembler.output_format.defined import format_scoped_hint
            return f'{message}; {format_scoped_hint(formats, "a constant")}'
        if label.startswith('.'):
            message += (
                '; local labels (starting with ".") are only visible between the global label '
                'that precedes them and the next global label'
            )
        elif label.startswith('_'):
            message += (
                '; file-scoped labels (starting with "_") are only visible within the file that defines them'
            )
        else:
            message += '; it is not defined in any source file, predefined constant, or data block'
        return message


def parse_expression(
    line_id: LineIdentifier,
    expression: str,
    default_numeric_base: str | ExpressionSyntax = 'decimal',
    *,
    context: ExpressionUseContext | None = None,
) -> ExpressionNode:
    """Parse a source numeric expression with deferred flow-value support.

    ``default_numeric_base`` is a base name or the instruction set's ``ExpressionSyntax``, which
    also turns on the ``<``/``>`` byte operators and ``*`` (the current address).
    """
    ast = _parse_expression_ast(line_id, expression, default_numeric_base)
    flow_nodes = ast.deferred_flow_nodes()
    if flow_nodes and context is None:
        raise ExpressionSyntaxError(
            line_id,
            'flow expression has no tagged use context',
        )
    if flow_nodes and context not in {
        ExpressionUseContext.OPERAND_VALUE,
        ExpressionUseContext.DATA_VALUE,
        ExpressionUseContext.FLOW_DIRECTIVE,
    }:
        raise ExpressionSyntaxError(
            line_id,
            f"flow expressions are not allowed in {context.value.replace('_', ' ')} expressions",
        )
    for node in flow_nodes:
        node._expression_context = context
    return ast


def parse_deferred_flow_expression(
    line_id: LineIdentifier,
    expression: str,
    context: ExpressionUseContext,
    default_numeric_base: str | ExpressionSyntax = 'decimal',
) -> ExpressionNode:
    """Parse and context-tag flow operators without evaluating or exposing them.

    This analysis-only M0 entry point gives later milestones a stable parsed
    representation. Normal source parsing continues through ``parse_expression``
    and rejects these operators until their semantics ship.
    """
    if not isinstance(context, ExpressionUseContext):
        raise TypeError('context must be an ExpressionUseContext')
    ast = _parse_expression_ast(line_id, expression, default_numeric_base)
    for node in ast.deferred_flow_nodes():
        node._expression_context = context
    return ast


def _parse_expression_ast(
    line_id: LineIdentifier,
    expression: str,
    default_numeric_base: str | ExpressionSyntax,
) -> ExpressionNode:
    syntax = expression_syntax_of(default_numeric_base)
    tokens = _lexical_analysis(line_id, expression, syntax)
    ast = _parse_e(line_id, tokens)
    _match(line_id, tokens, TokenType.T_END)
    return ast


TOKEN_MAPPINGS = {
    '<<': TokenType.T_LEFT_SHIFT,
    '>>': TokenType.T_RIGHT_SHIFT,
    '+': TokenType.T_PLUS,
    '-': TokenType.T_MINUS,
    '*': TokenType.T_MULT,
    '/': TokenType.T_DIV,
    '%': TokenType.T_MOD,
    '&': TokenType.T_AND,
    '|': TokenType.T_OR,
    '^': TokenType.T_XOR,
    '(': TokenType.T_LPAR,
    ')': TokenType.T_RPAR,
    '~': TokenType.T_COMPLEMENT,
    'LSB(': TokenType.T_LSB,
    'COUNTER(': TokenType.T_COUNTER,
}


def _lexical_analysis(
    line_id: LineIdentifier,
    s: str,
    default_numeric_base: str | ExpressionSyntax = 'decimal',
) -> list[ExpressionNode]:
    syntax = expression_syntax_of(default_numeric_base)
    expression_without_char_literals = _strip_character_ordinals_for_validation(line_id, s)
    normalized_base = normalize_default_numeric_base(syntax)
    tokens = []
    if '&&' in expression_without_char_literals or '||' in expression_without_char_literals:
        raise ExpressionSyntaxError(
            line_id,
            "boolean operators '&&' and '||' are not supported in expressions",
        )
    if '[' in expression_without_char_literals or ']' in expression_without_char_literals:
        raise ExpressionSyntaxError(
            line_id,
            'brackets are not supported in numeric expressions',
        )
    if expression_without_char_literals.count('"') % 2 != 0:
        raise ExpressionSyntaxError(
            line_id,
            'unterminated string literal (double quotes are not valid in expressions)',
        )
    if re.search(r'"[^"]*"', expression_without_char_literals):
        raise ExpressionSyntaxError(
            line_id,
            "double-quoted strings are not valid in expressions (use single-character ordinals like 'A')",
        )
    last_end = 0
    for match in re.finditer(EXPRESSION_PARTS_PATTERN, s):
        if match.start() > last_end:
            gap = s[last_end:match.start()]
            if gap.strip():
                gap_str = gap.strip()
                raise ExpressionSyntaxError(line_id, f'invalid token: {gap_str}')
        part = match.group(0)
        expects_value = not tokens or tokens[-1].token_type in _VALUE_EXPECTED_AFTER
        if part == '*' and expects_value and syntax.current_address is not None:
            token = ExpressionNode(TokenType.T_CURRENT_ADDRESS, value=part)
        elif part in ('<', '>'):
            token = _low_high_operator_token(
                line_id, part, syntax, expects_value, at_scope_start=_at_scope_start(tokens),
            )
        elif part in TOKEN_MAPPINGS:
            token_type = TOKEN_MAPPINGS[part]
            token = ExpressionNode(token_type, value=part)
        elif re.match(r'^BYTE\d\(', part):
            token = ExpressionNode(TokenType.T_BYTE, value=part)
        elif is_explicit_numeric_string(part, normalized_base):
            token = ExpressionNode(TokenType.T_NUM, value=parse_numeric_string(part))
        elif is_unprefixed_numeric_string(part, normalized_base):
            if is_valid_label(part):
                token = ExpressionNode(
                    TokenType.T_LABEL_OR_NUM,
                    value=part,
                    default_numeric_base=normalized_base,
                )
            else:
                token = ExpressionNode(
                    TokenType.T_NUM,
                    value=parse_numeric_string(part, normalized_base),
                    default_numeric_base=normalized_base,
                )
        elif is_valid_label(part):
            token = ExpressionNode(TokenType.T_LABEL, value=part)
        elif re.fullmatch(r'[\da-zA-Z]+', part) is not None:
            raise ExpressionSyntaxError(
                line_id,
                f'invalid {normalized_base} numeric literal: {part}',
            )
        else:
            raise ExpressionSyntaxError(line_id, f'invalid token: {part}')
        tokens.append(token)
        last_end = match.end()
    if s[last_end:].strip():
        gap_str = s[last_end:].strip()
        raise ExpressionSyntaxError(line_id, f'invalid token: {gap_str}')
    tokens.append(ExpressionNode(TokenType.T_END))
    return tokens


def low_high_operator_name(part: str, word_size: int) -> str:
    """What ``<`` or ``>`` gives in an instruction set with ``word_size``-bit words: with 8-bit
    words, the low or high byte."""
    unit = 'byte' if word_size == 8 else 'word'
    return f'{"low" if part == "<" else "high"} {unit}'


def _low_high_operator_token(
    line_id: LineIdentifier,
    part: str,
    syntax: ExpressionSyntax,
    expects_value: bool,
    at_scope_start: bool,
) -> ExpressionNode:
    """Return the token for a ``<`` (low word) or ``>`` (high word) prefix operator, or raise if
    the instruction set doesn't allow one here."""
    name = low_high_operator_name(part, syntax.word_size)
    if syntax.low_high_operators is None:
        hint = f'; use {"BYTE0" if part == "<" else "BYTE1"}(...)' if syntax.word_size == 8 else ''
        raise ExpressionSyntaxError(
            line_id,
            f'"{part}" ({name}) is not available in this instruction set{hint}',
        )
    if not expects_value:
        raise ExpressionSyntaxError(
            line_id,
            f'unexpected "{part}" in expression; "{part}" ({name}) goes before a value, and '
            'comparisons are only available in preprocessor conditions',
        )
    if syntax.low_high_operators == 'whole_expression' and not at_scope_start:
        raise ExpressionSyntaxError(
            line_id,
            f'"{part}" ({name}) applies to everything after it in this instruction set, so it may '
            'only start an expression or a parenthesis, optionally after "~" or "-"',
        )
    token_type = TokenType.T_LOW_PART if part == '<' else TokenType.T_HIGH_PART
    # The node carries the word size, so a copy of the expression (flow analysis keeps
    # frozen copies) evaluates the same way.
    node = ExpressionNode(token_type, value=syntax.word_size)
    node.applies_to_rest = syntax.low_high_operators == 'whole_expression'
    return node


def _at_scope_start(tokens: list[ExpressionNode]) -> bool:
    """True when the next token starts an expression or a parenthesis, after nothing but
    prefix operators: `<x`, `~>x`, `(<x)`, `-(>x)`. A whole-expression `<`/`>` is only allowed
    there, since it applies to everything after it up to the end of that scope."""
    for token in reversed(tokens):
        if token.token_type in _SCOPE_OPENING_TOKENS:
            return True
        if token.token_type not in _SCOPE_START_PREFIX_TOKENS:
            return False
    return True


def _strip_character_ordinals_for_validation(line_id: LineIdentifier, expression: str) -> str:
    stripped_expression: list[str] = []
    index = 0
    while index < len(expression):
        if expression[index] != "'":
            stripped_expression.append(expression[index])
            index += 1
            continue

        index += 1
        if index >= len(expression):
            raise ExpressionSyntaxError(
                line_id,
                "unterminated character literal (use single quotes like 'A')",
            )
        if expression[index] == "'":
            raise ExpressionSyntaxError(
                line_id,
                "empty character literal is not valid (use single-character ordinals like 'A')",
            )

        if expression[index] == '\\':
            index += 1
            if index >= len(expression):
                raise ExpressionSyntaxError(
                    line_id,
                    "unterminated character literal (use single quotes like 'A')",
                )
        index += 1

        if index >= len(expression):
            raise ExpressionSyntaxError(
                line_id,
                "unterminated character literal (use single quotes like 'A')",
            )
        if expression[index] != "'":
            if "'" in expression[index:]:
                raise ExpressionSyntaxError(
                    line_id,
                    "only single-character ordinals are supported (use 'A')",
                )
            raise ExpressionSyntaxError(
                line_id,
                "unterminated character literal (use single quotes like 'A')",
            )
        index += 1
        stripped_expression.append('0')

    return ''.join(stripped_expression)


def _parse_e(line_id: LineIdentifier, tokens: list[ExpressionNode]) -> ExpressionNode:
    left_node = _parse_e1(line_id, tokens)
    while tokens[0].token_type in [TokenType.T_AND, TokenType.T_OR, TokenType.T_XOR]:
        node = tokens.pop(0)
        node.left_child = left_node
        node.right_child = _parse_e1(line_id, tokens)
        left_node = node
    return left_node


def _parse_e1(line_id: LineIdentifier, tokens: list[ExpressionNode]) -> ExpressionNode:
    left_node = _parse_e2(line_id, tokens)
    while tokens[0].token_type in [TokenType.T_LEFT_SHIFT, TokenType.T_RIGHT_SHIFT]:
        node = tokens.pop(0)
        node.left_child = left_node
        node.right_child = _parse_e2(line_id, tokens)
        left_node = node
    return left_node


def _parse_e2(line_id: LineIdentifier, tokens: list[ExpressionNode]) -> ExpressionNode:
    left_node = _parse_e3(line_id, tokens)
    while tokens[0].token_type in [TokenType.T_PLUS, TokenType.T_MINUS]:
        node = tokens.pop(0)
        node.left_child = left_node
        node.right_child = _parse_e3(line_id, tokens)
        left_node = node
    return left_node


def _parse_e3(line_id: LineIdentifier, tokens: list[ExpressionNode]) -> ExpressionNode:
    left_node = _parse_e4(line_id, tokens)
    while tokens[0].token_type in [TokenType.T_MULT, TokenType.T_DIV, TokenType.T_MOD]:
        node = tokens.pop(0)
        node.left_child = left_node
        node.right_child = _parse_e4(line_id, tokens)
        left_node = node
    return left_node


def _parse_e4(line_id: LineIdentifier, tokens: list[ExpressionNode]) -> ExpressionNode:
    if tokens[0].token_type in [
        TokenType.T_NUM,
        TokenType.T_LABEL,
        TokenType.T_LABEL_OR_NUM,
        TokenType.T_CURRENT_ADDRESS,
    ]:
        return tokens.pop(0)

    if tokens[0].token_type in _LOW_HIGH_TOKENS and tokens[0].applies_to_rest:
        # A whole-expression `<`/`>` applies to everything after it, up to the end of the
        # expression or of the enclosing parenthesis: `~>x+1` is `~(>(x+1))`.
        node = tokens.pop(0)
        node.left_child = _parse_e(line_id, tokens)
        return node

    if tokens[0].token_type in _TERM_PREFIX_TOKENS:
        # `~`, and `<`/`>` when they bind tightly, apply to the single term that follows.
        node = tokens.pop(0)
        node.left_child = _parse_e4(line_id, tokens)
        return node

    if tokens[0].token_type in [
        TokenType.T_LSB,
        TokenType.T_BYTE,
        TokenType.T_COUNTER,
    ]:
        node = tokens.pop(0)
        node.left_child = _parse_e(line_id, tokens)
        _match(line_id, tokens, TokenType.T_RPAR)
        return node
    elif tokens[0].token_type == TokenType.T_MINUS:
        # if we are here, this should be a negation, which applies to the single term that
        # follows: `-1+2` is `(-1)+2`.
        node = ExpressionNode(TokenType.T_NEGATION, value=tokens[0].value)
        tokens.pop(0)
        node.left_child = _parse_e4(line_id, tokens)
        return node
    else:
        _match(line_id, tokens, TokenType.T_LPAR)
        expression = _parse_e(line_id, tokens)
        _match(line_id, tokens, TokenType.T_RPAR)
        return expression


_EXPECTED_TOKEN_DESCRIPTIONS = {
    TokenType.T_END: 'the end of the expression',
    TokenType.T_RPAR: 'a closing parenthesis ")"',
    TokenType.T_LPAR: 'a number, label, or "("',
}


def _match(line_id: LineIdentifier, tokens: list[ExpressionNode], token: TokenType) -> ExpressionNode:
    if tokens[0].token_type == token:
        return tokens.pop(0)
    expected = _EXPECTED_TOKEN_DESCRIPTIONS.get(token, token.name)
    found = tokens[0]
    if found.token_type == TokenType.T_END:
        raise ExpressionSyntaxError(line_id, f'expression ends unexpectedly; expected {expected}')
    if token == TokenType.T_END:
        raise ExpressionSyntaxError(
            line_id,
            f'unexpected "{found.value}" after the end of the expression',
        )
    raise ExpressionSyntaxError(line_id, f'unexpected "{found.value}" in expression; expected {expected}')
