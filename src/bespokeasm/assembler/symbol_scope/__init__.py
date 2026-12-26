"""Lexical scopes for assembler symbols.

Labels, constants, and flow-counter coordinates share global, file, local, and
named visibility rules. Each symbol kind retains type-specific lookup so a
coordinate cannot be consumed as an ordinary numeric label.
"""
from __future__ import annotations

import enum

from bespokeasm.assembler.diagnostic_reporter import AssemblerError
from bespokeasm.assembler.keywords import ASSEMBLER_KEYWORD_SET
from bespokeasm.assembler.line_identifier import LineIdentifier
from bespokeasm.assembler.symbol_scope.flow_symbols import CounterCoordinate
from bespokeasm.assembler.symbol_scope.flow_symbols import FlowSymbolError as FlowSymbolError

__all__ = [
    'CounterCoordinate',
    'FlowSymbolError',
    'GlobalSymbolScope',
    'SymbolScope',
    'SymbolScopeType',
]


class SymbolScopeType(enum.Enum):
    GLOBAL = 0
    FILE = 1
    LOCAL = 2
    NAMED = 3

    @classmethod
    def get_symbol_scope(cls, symbol_name: str) -> SymbolScopeType:
        """Return the lexical scope implied by a symbol's prefix."""
        if symbol_name.startswith('.'):
            return SymbolScopeType.LOCAL
        elif symbol_name.startswith('_'):
            return SymbolScopeType.FILE
        else:
            return SymbolScopeType.GLOBAL

    @property
    def symbol_prefix(self) -> str:
        """Return the source prefix associated with this lexical scope."""
        if self == SymbolScopeType.LOCAL:
            return '.'
        elif self == SymbolScopeType.FILE:
            return '_'
        else:
            return ''


class SymbolScope:
    class LabelInfo:
        def __init__(self, label: str, value: int, line_id: LineIdentifier) -> None:
            self._label = label
            self._value = value
            self._line_id = line_id

        def __repr__(self) -> str:
            return str(self)

        def __str__(self) -> str:
            return f'LabelInfo< {self.label} = {self.value} >'

        @property
        def label(self) -> str:
            return self._label

        @property
        def value(self) -> int:
            return self._value

        @property
        def line_id(self) -> LineIdentifier:
            return self._line_id

    def __init__(
        self,
        scope_type: SymbolScopeType,
        parent: SymbolScope | None,
        scope_reference: str,
        reserved_keywords: set[str] | frozenset[str] | None = None,
    ) -> None:
        self._type = scope_type
        self._parent = parent
        self._reference = scope_reference
        if reserved_keywords is None and parent is not None:
            reserved_keywords = parent.reserved_keywords
        self._reserved_keywords = frozenset(
            ASSEMBLER_KEYWORD_SET
            if reserved_keywords is None
            else reserved_keywords
        )
        self._labels = {}
        self._counter_coordinates: dict[str, CounterCoordinate] = {}
        self._defined_symbol_names: set[str] = set()
        # Labels and constants that source has defined so far, recorded as each line is read.
        self._declared_names: set[str] = set()

    def __repr__(self) -> str:
        return str(self)

    def __str__(self) -> str:
        return f'SymbolScope< {self.type}, {self._reference} >'

    @property
    def parent(self) -> SymbolScope | None:
        return self._parent

    @property
    def type(self) -> SymbolScopeType:
        return self._type

    @property
    def reference(self) -> str:
        return self._reference

    @property
    def reserved_keywords(self) -> frozenset[str]:
        """Return names unavailable to symbols in this assembly session."""
        return self._reserved_keywords

    def get_label_value(self, label: str, line_id: LineIdentifier) -> int:
        if label in self._labels:
            return self._labels[label].value
        elif self.parent is not None:
            return self.parent.get_label_value(label, line_id)
        else:
            return None

    def has_label(self, label: str) -> bool:
        """Return whether the lexical hierarchy defines this ordinary label.

        A pure membership probe: unlike ``get_label_value`` it never exits on
        register-name collisions, so callers can test label precedence
        without treating an interpreter-exit as a lookup miss.
        """
        if label in self._labels:
            return True
        if self.parent is not None:
            return self.parent.has_label(label)
        return False

    def format_scoped_constant_formats(self, label: str) -> list[str]:
        """The output formats that define ``label`` when only formats define it, else empty."""
        scope = self
        while scope.parent is not None:
            scope = scope.parent
        return getattr(scope, 'format_scoped_constants', {}).get(label, [])

    def get_counter_coordinate(self, label: str) -> CounterCoordinate | None:
        """Resolve a coordinate through the same lexical hierarchy as labels."""
        if label in self._counter_coordinates:
            return self._counter_coordinates[label]
        if self.parent is not None:
            return self.parent.get_counter_coordinate(label)
        return None

    def set_counter_coordinate(
        self,
        coordinate: CounterCoordinate,
        scope: SymbolScopeType | None = None,
    ) -> None:
        """Insert a coordinate into its label-style scope without numeric exposure."""
        symbol_scope = SymbolScopeType.get_symbol_scope(coordinate.label) if scope is None else scope
        base_label = coordinate.label[len(symbol_scope.symbol_prefix):]
        if base_label in self.reserved_keywords:
            raise ValueError(
                f"coordinate '{coordinate.label}' cannot use assembler keyword '{base_label}'"
            )
        if symbol_scope.value < self.type.value:
            self.parent.set_counter_coordinate(coordinate, scope=symbol_scope)
        elif symbol_scope == self.type:
            if coordinate.label in self._defined_symbol_names:
                raise ValueError(
                    f"symbol '{coordinate.label}' is defined multiple times at scope {self}"
                )
            self._counter_coordinates[coordinate.label] = coordinate
            self._defined_symbol_names.add(coordinate.label)
        else:
            raise ValueError(
                f"coordinate '{coordinate.label}' is too low of scope for available scopes at this line"
            )

    def declare_label(self, label: str, scope: SymbolScopeType | None = None) -> None:
        """Record that source has defined ``label``, before it has a value.

        Conditional compilation is decided as source is read, before addresses are assigned, so
        ``#ifdef`` learns which labels exist from this record. The label is routed to its scope as
        `set_label_value` routes it; a label that `set_label_value` will reject is not recorded,
        and is reported then.
        """
        symbol_scope = SymbolScopeType.get_symbol_scope(label) if scope is None else scope
        if symbol_scope.value < self.type.value:
            self.parent.declare_label(label)
        elif symbol_scope == self.type:
            self._declared_names.add(label)

    def is_label_defined(self, label: str) -> bool:
        """Return whether ``label`` resolves from this scope: it has a value, or source has defined
        it on a line read so far."""
        if label in self._labels or label in self._declared_names:
            return True
        return self.parent is not None and self.parent.is_label_defined(label)

    def set_label_value(
        self,
        label: str,
        value: int,
        line_id: LineIdentifier,
        scope: SymbolScopeType = None,
        relocating: bool = False,
    ) -> None:
        """Define ``label``. With ``relocating``, a label this line already defined takes its new
        value: pass 1 runs again when relaxation changes an instruction's size."""
        symbol_scope = SymbolScopeType.get_symbol_scope(label) if scope is None else scope
        # first check to see if label name is a keyword
        # remove label prefix for checking
        base_label = label[len(symbol_scope.symbol_prefix):]
        if base_label in self.reserved_keywords:
            raise AssemblerError(
                line_id,
                f'"{label}" cannot be used as a label or constant name because "{base_label}" is an assembler keyword',
            )
        if symbol_scope.value < self.type.value:
            self.parent.set_label_value(label, value, line_id, relocating=relocating)
        elif symbol_scope == self.type:
            existing = self._labels.get(label)
            if relocating and existing is not None and existing.line_id == line_id:
                self._labels[label] = SymbolScope.LabelInfo(label, value, line_id)
            elif label not in self._defined_symbol_names:
                self._labels[label] = SymbolScope.LabelInfo(label, value, line_id)
                self._defined_symbol_names.add(label)
            else:
                where = (
                    f'first defined at {existing.line_id}' if existing is not None
                    else 'already defined as a counter coordinate'
                )
                raise AssemblerError(line_id, f'label "{label}" is defined multiple times; {where}')
        else:
            # we are only here if the label is too low level for this scope
            # example: local label defined before any global labels
            if symbol_scope == SymbolScopeType.LOCAL:
                raise AssemblerError(
                    line_id,
                    f'local label "{label}" must come after a global label; local labels (starting with ".") '
                    'belong to the most recent global label',
                )
            raise AssemblerError(
                line_id,
                f'label "{label}" cannot be defined here: no {symbol_scope.name.lower()} scope is active at this line',
            )

    _global_scope = None

    @classmethod
    def global_scope(
        cls,
        register_labels: set[str],
        reserved_keywords: set[str] | frozenset[str] | None = None,
    ) -> SymbolScope:
        effective_keywords = frozenset(
            ASSEMBLER_KEYWORD_SET
            if reserved_keywords is None
            else reserved_keywords
        )
        if (
            cls._global_scope is None
            or cls._global_scope.reserved_keywords != effective_keywords
        ):
            cls._global_scope = GlobalSymbolScope(
                register_labels,
                effective_keywords,
            )
        return cls._global_scope


class GlobalSymbolScope(SymbolScope):
    def __init__(
        self,
        register_labels: set[str],
        reserved_keywords: set[str] | frozenset[str] | None = None,
    ) -> None:
        super().__init__(
            SymbolScopeType.GLOBAL,
            None,
            '--GLOBAL--',
            reserved_keywords,
        )
        self._register_labels = register_labels
        # Constants that only output formats define, mapped to those formats. Set for each
        # assembly; used only to explain a reference that does not resolve.
        self.format_scoped_constants: dict[str, list[str]] = {}

    def get_label_value(self, label: str, line_id: LineIdentifier) -> int:
        '''Global scope version first checks whether passed label is actually a register'''
        # check to see if label is a register
        if label in self._register_labels:
            raise AssemblerError(line_id, f'register label "{label}" used in numeric expression')
        return super().get_label_value(label, line_id)
