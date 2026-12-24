from dataclasses import dataclass

from bespokeasm.assembler.diagnostic_reporter import DiagnosticReporter
from bespokeasm.assembler.preprocessor import Preprocessor
from bespokeasm.assembler.preprocessor.condition import EndifPreprocessorCondition
from bespokeasm.assembler.preprocessor.condition import MutePreprocessorCondition
from bespokeasm.assembler.preprocessor.condition import PreprocessorCondition
from bespokeasm.assembler.preprocessor.condition import UnmutePreprocessorCondition


@dataclass
class _ConditionalBlock:
    """One open ``#if`` ... ``#endif`` block, holding its most recent condition."""
    condition: PreprocessorCondition
    # Whether the code around the block is active.
    enclosing_active: bool
    # Whether the current branch is active.
    active: bool
    # Whether this or an earlier branch was selected, which rules out the later ones.
    branch_taken: bool


class ConditionStack:
    """Tracks the open conditional blocks.

    Conditions behave like ``if`` statements in code: each is evaluated once, when it is reached,
    and not at all if the enclosing block is inactive or an earlier branch was selected.
    """
    def __init__(self, diagnostic_reporter: DiagnosticReporter):
        if diagnostic_reporter is None:
            raise ValueError('DiagnosticReporter is required for ConditionStack')
        self._stack: list[_ConditionalBlock] = []
        self._mute_counter = 0
        self._diagnostic_reporter = diagnostic_reporter

    def process_condition(self, condition: PreprocessorCondition, preprocessor: Preprocessor):
        if isinstance(condition, EndifPreprocessorCondition):
            self._stack.pop()
        elif isinstance(condition, MutePreprocessorCondition):
            if self.currently_active(preprocessor):
                self._increment_mute_counter()
        elif isinstance(condition, UnmutePreprocessorCondition):
            if self.currently_active(preprocessor):
                if self._mute_counter == 0:
                    self._diagnostic_reporter.warn(
                        condition.line_id,
                        '#unmute has no effect (no active #mute)',
                    )
                self._decrement_mute_counter()
        elif condition.is_dependent:
            # a dependent condition replaces the current condition of its block and makes it the parent
            # of the new condition, so the stack holds exactly one entry per nesting level.
            block = self._stack.pop()
            condition.parent = block.condition
            active = (
                block.enclosing_active
                and not block.branch_taken
                and condition.is_own_test_true(preprocessor)
            )
            self._stack.append(_ConditionalBlock(
                condition, block.enclosing_active, active, block.branch_taken or active,
            ))
        else:
            enclosing_active = self.currently_active(preprocessor)
            active = enclosing_active and condition.is_own_test_true(preprocessor)
            self._stack.append(_ConditionalBlock(condition, enclosing_active, active, active))

    def currently_active(self, preprocessor: Preprocessor) -> bool:
        """Whether lines at this point are compiled, as decided when the conditions were reached."""
        if len(self._stack) == 0:
            return True
        return self._stack[-1].active

    def _increment_mute_counter(self):
        self._mute_counter += 1

    def _decrement_mute_counter(self):
        if self._mute_counter > 0:
            self._mute_counter -= 1

    @property
    def open_conditions(self) -> list[PreprocessorCondition]:
        """Conditions that have been opened but not closed with #endif, outermost first."""
        return [block.condition for block in self._stack]

    @property
    def is_muted(self) -> bool:
        """Returns True if the current condition stack is muted."""
        return self._mute_counter > 0

    @property
    def mute_depth(self) -> int:
        return self._mute_counter
