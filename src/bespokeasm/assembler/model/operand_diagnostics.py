"""Explain why an instruction's operands matched none of its configured forms.

Operand matching is a search: every variant of an instruction, and every operand
definition at every position, is tried in turn and silently rejected until one
accepts. When nothing accepts, the search alone cannot say why. This module re-walks
the candidates for the failed instruction and produces a message that names the first
operand the user got wrong and what would have been accepted in its place.
"""
from __future__ import annotations

from collections.abc import Iterable

from bespokeasm.assembler.diagnostic_reporter import ExpressionSyntaxError
from bespokeasm.assembler.line_identifier import LineIdentifier
from bespokeasm.assembler.memory_zone.manager import MemoryZoneManager
from bespokeasm.assembler.model.operand import allowed_by_enclosure
from bespokeasm.assembler.model.operand import EnclosureRequirement
from bespokeasm.assembler.model.operand import Operand
from bespokeasm.assembler.model.operand import OperandType
from bespokeasm.assembler.model.operand_parser import OperandParser
from bespokeasm.assembler.parsing import encloses_whole
from bespokeasm.assembler.parsing import split_operands
from bespokeasm.expression import parse_expression
from bespokeasm.utilities import ENCLOSURES
from bespokeasm.utilities import IMMEDIATE_PREFIX

_EXPRESSION_OPERAND_TYPES = {
    OperandType.NUMERIC,
    OperandType.NUMERIC_BYTECODE,
    OperandType.ADDRESS,
    OperandType.RELATIVE_ADDRESS,
    OperandType.INDIRECT_NUMERIC,
    OperandType.DEFERRED_NUMERIC,
    OperandType.INDIRECT_INDEXED_NUMERIC,
}


def _join_or(items: list[str]) -> str:
    if len(items) <= 1:
        return ''.join(items)
    return ', '.join(items[:-1]) + f', or {items[-1]}'


def describe_operands(operands: list[Operand]) -> str:
    """Return a human-readable summary of the forms a set of operand definitions accepts."""
    registers: list[str] = []
    others: list[str] = []
    for operand in operands:
        kind = operand.type
        if kind == OperandType.EMPTY:
            continue
        if kind == OperandType.REGISTER:
            name = operand.register
            if getattr(operand, 'has_decorator', False):
                decorator = operand.config['decorator'].get('type', '')
                name = f'{decorator}{name}' if operand.decorator_is_prefix else f'{name}{decorator}'
            if name not in registers:
                registers.append(name)
            continue
        opener, closer = operand.enclosure_delimiters
        if kind == OperandType.INDIRECT_REGISTER:
            text = f'{opener}{operand.register}{closer}'
            if getattr(operand, 'has_offset', False):
                text = f'{text} or {opener}{operand.register} + offset{closer}'
        elif kind == OperandType.INDEXED_REGISTER:
            text = f'{operand.register} + index'
        elif kind == OperandType.INDIRECT_INDEXED_REGISTER:
            text = f'{opener}{operand.register} + index{closer}'
        elif kind == OperandType.NUMERIC:
            text = (
                f'a "{operand.prefix}" immediate value' if getattr(operand, 'prefix', None)
                else 'a numeric value or expression'
            )
        elif kind == OperandType.NUMERIC_BYTECODE:
            text = f'a numeric value from {operand.bytecode_min} to {operand.bytecode_max}'
        elif kind == OperandType.ADDRESS:
            text = 'an address'
        elif kind == OperandType.RELATIVE_ADDRESS:
            text = f'{opener}relative address{closer}' if operand.enclosure_depth else 'a relative address'
        elif kind == OperandType.INDIRECT_NUMERIC:
            text = f'{opener}address{closer}'
        elif kind == OperandType.INDIRECT_INDEXED_NUMERIC:
            indexes = operand.index_operands
            index = (
                ' or '.join(index.register for index in indexes)
                if all(index.type == OperandType.REGISTER and not index.has_decorator for index in indexes)
                else 'index'
            )
            separator = ', ' if operand.index_separator == ',' else ' + '
            text = f'{opener}address{separator}{index}{closer}'
        elif kind == OperandType.DEFERRED_NUMERIC:
            text = f'{opener * 2}address{closer * 2}'
        elif kind == OperandType.DICTIONARY_KEY:
            keys = (
                operand.argument_value_dict if operand.has_argument_value_dict
                else operand.bytecode_value_dict
            ) or {}
            text = f'one of {", ".join(str(key) for key in keys)}'
        else:
            text = str(operand)
        if text not in others:
            others.append(text)
    parts: list[str] = []
    if registers:
        parts.append(f'register {", ".join(registers)}' if len(registers) == 1 else f'a register ({", ".join(registers)})')
    parts.extend(others)
    return _join_or(parts)


class OperandMismatchExplainer:
    def __init__(
        self,
        kind: str,
        mnemonic: str,
        variants: Iterable,
        line_id: LineIdentifier,
        operands: list[str],
        registers: set[str],
        memzone_manager: MemoryZoneManager,
        default_numeric_base: str,
    ) -> None:
        self._kind = kind
        self._mnemonic = mnemonic
        self._parsers: list[OperandParser | None] = [variant._operand_parser for variant in variants]
        self._line_id = line_id
        self._operands = operands
        self._registers = registers
        self._memzone_manager = memzone_manager
        self._default_numeric_base = default_numeric_base

    @property
    def _subject(self) -> str:
        return f'{self._kind} "{self._mnemonic}"'

    def explain(self) -> str:
        given_count = len(self._operands)
        accepted_counts: set[int] = set()
        for parser in self._parsers:
            accepted_counts.update(parser.source_operand_counts() if parser is not None else {0})

        if given_count not in accepted_counts:
            return self._explain_count_mismatch(given_count, accepted_counts)

        for index, operand_text in enumerate(self._operands):
            if operand_text.strip() == '':
                return f'operand {index + 1} of {self._subject} is empty'

        best_failure: tuple[int, list[Operand], EnclosureRequirement | None] | None = None
        for parser in self._parsers:
            if parser is None or given_count not in parser.source_operand_counts():
                continue
            failure = self._first_failing_position(parser, given_count)
            if failure is None:
                disallowed = parser.disallowed_combination(
                    self._line_id, self._operands, self._registers, self._memzone_manager,
                )
                if disallowed is not None:
                    return (
                        f'the operand combination {self._quote_list(self._operands)} is not allowed '
                        f'for {self._subject}'
                    )
                continue
            if best_failure is None or failure[0] > best_failure[0]:
                best_failure = (failure[0], list(failure[1]), failure[2])
            elif failure[0] == best_failure[0]:
                # Variants failing at the same position all say what it could have been, as for
                # an instruction with one variant per addressing mode.
                known = {id(candidate) for candidate in best_failure[1]}
                best_failure[1].extend(candidate for candidate in failure[1] if id(candidate) not in known)

        if best_failure is None:
            return (
                f'{self._subject} does not accept the operands {self._quote_list(self._operands)}'
            )
        position, candidates, requirement = best_failure
        return self._explain_operand(position, candidates, requirement)

    def _explain_count_mismatch(self, given_count: int, accepted_counts: set[int]) -> str:
        accepted = sorted(accepted_counts)
        if len(accepted) == 1:
            takes = self._plural(accepted[0], 'operand')
        else:
            takes = f'{" or ".join(str(count) for count in accepted)} operands'
        given = f'{given_count} {"was" if given_count == 1 else "were"} given'
        if given_count > 0:
            given += f' ({self._quote_list(self._operands)})'
        return f'{self._subject} takes {takes}, but {given}'

    def _first_failing_position(
        self, parser: OperandParser, given_count: int,
    ) -> tuple[int, list[Operand], EnclosureRequirement | None] | None:
        requirements = parser.enclosure_requirements(self._operands)
        for position, operand_text in enumerate(self._operands):
            candidates = parser.candidate_operands(position, given_count)
            requirement = requirements[position]
            if not any(
                self._accepts(candidate, operand_text)
                for candidate in candidates if allowed_by_enclosure(candidate, requirement)
            ):
                return position, candidates, requirement
        return None

    def _accepts(self, candidate: Operand, operand_text: str) -> bool:
        try:
            return candidate.parse_operand(
                self._line_id, operand_text, self._registers, self._memzone_manager,
            ) is not None
        except Exception:
            return False

    def _explain_operand(
        self, position: int, candidates: list[Operand], requirement: EnclosureRequirement | None,
    ) -> str:
        operand_text = self._operands[position]
        prefix = f'operand {position + 1} {self._quote(operand_text)} of {self._subject}'
        if requirement is not None and any(
            self._accepts(candidate, operand_text)
            for candidate in candidates if not allowed_by_enclosure(candidate, requirement)
        ):
            # A form without the enclosure would take it, but the instruction gives the enclosure
            # its own meaning at this position: `lda ($10)` when `lda` has `($10,x)`.
            enclosure, depth = requirement
            enclosed = describe_operands([
                candidate for candidate in candidates
                if candidate.enclosure_depth > 0 and allowed_by_enclosure(candidate, requirement)
            ])
            pairs = enclosure if depth == 1 else f'two pairs of {enclosure}'
            return (
                f'{prefix} is not valid; {pairs} around the whole operand select another form here'
                + (f'; expected {enclosed}' if enclosed else '')
            )
        expects_expression = any(candidate.type in _EXPRESSION_OPERAND_TYPES for candidate in candidates)
        if operand_text.startswith(IMMEDIATE_PREFIX):
            if not any(getattr(candidate, 'prefix', None) for candidate in candidates):
                expected = describe_operands(candidates)
                return (
                    f'{prefix} is not valid; "{IMMEDIATE_PREFIX}" marks an immediate value, which this operand '
                    f'does not take' + (f'; expected {expected}' if expected else '')
                )
            operand_text = operand_text[len(IMMEDIATE_PREFIX):].strip()
            if not operand_text:
                return f'{prefix}: "{IMMEDIATE_PREFIX}" must be followed by a value'
        if expects_expression:
            expression_text = self._without_enclosures(operand_text, candidates)
        # A `+`-separated value and index isn't one expression, so report the expected form instead.
        plus_indexed = any(
            candidate.type == OperandType.INDIRECT_INDEXED_NUMERIC and candidate.index_separator == '+'
            for candidate in candidates
        )
        if expects_expression and not plus_indexed and len(split_operands(expression_text)) == 1:
            try:
                expression = parse_expression(self._line_id, expression_text, self._default_numeric_base)
            except ExpressionSyntaxError as error:
                return f'{prefix}: {error.message}'
            except Exception:
                expression = None
            if expression is not None and expression.contains_register_labels(self._registers):
                used = sorted(expression.contained_labels() & self._registers)
                return f'{prefix} uses register {self._quote_list(used)} in a numeric expression'
        expected = describe_operands(candidates)
        if expected:
            return f'{prefix} is not valid; expected {expected}'
        return f'{prefix} is not valid'

    @staticmethod
    def _without_enclosures(operand_text: str, candidates: list[Operand]) -> str:
        """``operand_text`` without its enclosures, so `[[vec]]` and `($10,x)` leave `vec` and
        `$10,x`. Brackets are always removed; parentheses only where a candidate is written in them,
        since elsewhere they are part of the expression."""
        depths = {'brackets': 2}
        for candidate in candidates:
            if candidate.enclosure_depth > 0:
                depths[candidate.enclosure] = max(depths.get(candidate.enclosure, 0), candidate.enclosure_depth)
        for enclosure, depth in depths.items():
            opener, closer = ENCLOSURES[enclosure]
            for _ in range(depth):
                if not encloses_whole(operand_text, opener, closer):
                    break
                operand_text = operand_text[1:-1].strip()
        return operand_text

    @staticmethod
    def _plural(count: int, noun: str) -> str:
        if count == 0:
            return f'no {noun}s'
        return f'{count} {noun}{"" if count == 1 else "s"}'

    @staticmethod
    def _quote_list(items: Iterable[str]) -> str:
        return ', '.join(OperandMismatchExplainer._quote(item) for item in items)

    @staticmethod
    def _quote(text: str) -> str:
        # Operands that are themselves double-quoted strings read better unwrapped.
        return text if '"' in text else f'"{text}"'


def explain_operand_mismatch(
    kind: str,
    mnemonic: str,
    variants: Iterable,
    line_id: LineIdentifier,
    operands: list[str],
    registers: set[str],
    memzone_manager: MemoryZoneManager,
    default_numeric_base: str,
) -> str:
    """Return a message explaining why ``operands`` matched no variant of ``mnemonic``."""
    return OperandMismatchExplainer(
        kind, mnemonic, variants, line_id, operands, registers, memzone_manager, default_numeric_base,
    ).explain()
