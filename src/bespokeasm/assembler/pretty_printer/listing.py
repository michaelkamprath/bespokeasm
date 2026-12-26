import io
import math
from collections.abc import Callable
from dataclasses import dataclass
from dataclasses import field

from bespokeasm.assembler.annotations.model import ExportModel
from bespokeasm.assembler.annotations.schema import LISTING_NAMESPACE_NAME
from bespokeasm.assembler.bytecode.word import Word
from bespokeasm.assembler.diagnostic_reporter import InternalAssemblerError
from bespokeasm.assembler.line_identifier import LineIdentifier
from bespokeasm.assembler.line_object import LineObject
from bespokeasm.assembler.line_object import LineWithWords
from bespokeasm.assembler.line_object.directive_line.memzone import SetMemoryZoneLine
from bespokeasm.assembler.line_object.label_line import LabelLine
from bespokeasm.assembler.line_object.preprocessor_line import PreprocessorLine
from bespokeasm.assembler.model import AssemblerModel
from bespokeasm.assembler.pretty_printer import PrettyPrinterBase


LineKey = tuple[str, int]


@dataclass
class _Collapse:
    """A collapsed data run: its first line shows one row of words, then a summary row."""
    first_words: int        # words on the run's first line
    total: int              # words in the whole run
    address: int            # address of the run's first word
    unit: str               # "bytes" or "words"
    shown: int = 0          # words on the first row; set once the row width is known

    @property
    def omitted(self) -> int:
        return self.total - self.shown

    @property
    def first_omitted(self) -> int:
        return self.address + self.shown

    def text(self) -> str:
        return f'... {self.omitted} more {self.unit if self.omitted != 1 else self.unit[:-1]}'


@dataclass
class _ListingPlan:
    """What the ``listing`` annotations do to this listing, keyed by (file, line number)."""
    hidden: set[LineKey] = field(default_factory=set)
    headings: dict[LineKey, str] = field(default_factory=dict)
    page_breaks: set[LineKey] = field(default_factory=set)
    collapses: dict[LineKey, _Collapse] = field(default_factory=dict)


class ListingPrettyPrinter(PrettyPrinterBase):
    MAX_NUM_BYTES_PER_LINE = 6
    INSTRUCTION_INDENT = 4

    def __init__(
        self,
        line_objs: list[LineObject],
        model: AssemblerModel,
        main_filename: str,
        export_model: ExportModel | None = None,
        overflow: Callable[[LineObject], tuple[str, int]] | None = None,
    ) -> None:
        """``overflow`` gives a line's overflow mode (`wrap`, `truncate` or `none`) and width: how
        its source text is shown when wider than the width. Without it, every line is `none`."""
        self._overflow = overflow or (lambda line: ('none', 0))
        self._plan = ListingPrettyPrinter._plan_annotations(line_objs, model, export_model)
        # Column widths come from the lines that are printed.
        visible = [line for line in line_objs if self._key(line) not in self._plan.hidden]
        super().__init__(visible, model, instruction_indent=ListingPrettyPrinter.INSTRUCTION_INDENT)
        self._address_size = math.ceil(self.model.address_size/4)
        self._address_format_str = f'{{0:0{self._address_size}x}}'
        self._main_filename = main_filename
        self._bytes_per_line = min(
            ListingPrettyPrinter.MAX_NUM_BYTES_PER_LINE,
            self.max_byte_count,
        )
        self._word_size = model.word_size
        self._word_segment_size = model.word_segment_size
        self._flow_width = (
            max(
                (
                    len(annotation)
                    for line_object in line_objs
                    for annotation in line_object.flow_annotation_lines
                ),
                default=0,
            )
            if model.flow_checks_enabled
            else 0
        )
        if self._flow_width:
            self._flow_width = max(self._flow_width, len('flow'))
        # A line wider than its overflow width takes only that much of the instruction column.
        self._max_instruction_width = max(
            (self._column_width(line) for line in visible), default=0,
        )
        # A collapsed run shows its first row of words; the summary row counts the rest.
        for key, collapse in list(self._plan.collapses.items()):
            collapse.shown = min(collapse.first_words, self._bytes_per_line)
            if collapse.omitted == 0:
                del self._plan.collapses[key]
                continue
            self._max_instruction_width = max(
                self._max_instruction_width, len(collapse.text()) + ListingPrettyPrinter.INSTRUCTION_INDENT,
            )

    def pretty_print(self) -> str:
        if len(self.line_objects) < 1:
            return ''

        output = io.StringIO()

        # create a new list of line objects sorted by file then line number.
        lobjs: list[LineIdentifier] = self.line_objects.copy()
        lobjs.sort(
            key=lambda x:
                f'{x.line_id.line_num:04d}'
                if x.line_id.filename == self._main_filename
                else f'z_{x.line_id.filename}_{x.line_id.line_num:04d}'
        )

        cur_filename = None
        hex_width = Word(0, self._word_size, self._word_segment_size).ideal_hex_width
        for lo in lobjs:
            key = self._key(lo)
            page_break = key in self._plan.page_breaks
            # detect a new file and print the file header
            if lo.line_id.filename != cur_filename:
                # print new file header
                cur_filename = lo.line_id.filename
                if page_break:
                    output.write('\f')
                self._print_file_header(output, cur_filename, hex_width)
            elif page_break:
                # A new page repeats the headers, marked as the same file continuing.
                output.write('\f')
                self._print_file_header(output, cur_filename, hex_width, continued=True)
            heading = self._plan.headings.get(key)
            if heading is not None:
                # A heading may span lines (\n in the annotation); the underline is as long as the longest.
                underline = '-' * max(len(line) for line in heading.split('\n'))
                output.write(f'\n{heading}\n{underline}\n')

            # print the line object
            collapse = self._plan.collapses.get(key)
            self._print_line_object(output, lo, hex_width, first_row_only=collapse is not None)
            if collapse is not None:
                self._print_collapse_row(output, hex_width, collapse)
        return output.getvalue()

    @staticmethod
    def _plan_annotations(
        line_objs: list[LineObject],
        model: AssemblerModel,
        export_model: ExportModel | None,
    ) -> _ListingPlan:
        """Work out what each ``#annotate listing`` does to this listing."""
        plan = _ListingPlan()
        if export_model is None:
            return plan
        by_file: dict[str, list[LineObject]] = {}
        for line in sorted(line_objs, key=lambda x: (x.line_id.filename, x.line_id.line_num)):
            by_file.setdefault(line.line_id.filename, []).append(line)
        unit = 'bytes' if model.word_size == 8 else 'words'
        # A #verbatim block is not part of any symbol, so hiding a symbol never hides one.
        verbatim_lines = {
            (block.line_id.filename, number)
            for block in export_model.verbatim_blocks
            for number in range(block.line_id.line_num, block.last_line + 1)
        }
        for symbol in export_model.for_namespace(LISTING_NAMESPACE_NAME):
            arguments = symbol.annotations[LISTING_NAMESPACE_NAME].arguments
            filename = symbol.line_id.filename
            # The symbol's lines start at its first #annotate line, directly above its definition.
            start = min(annotation.line_id.line_num for annotation in symbol.annotations.values())
            if arguments.get('hide'):
                plan.hidden.update(
                    ListingPrettyPrinter._hidden_lines(by_file.get(filename, []), symbol, start) - verbatim_lines,
                )
                continue
            if arguments.get('page_break'):
                plan.page_breaks.add((filename, start))
            if arguments.get('heading'):
                plan.headings[(filename, start)] = arguments['heading']
            if arguments.get('collapse'):
                ListingPrettyPrinter._plan_collapse(plan, model, symbol, unit)
        return plan

    @staticmethod
    def _hidden_lines(file_lines: list[LineObject], symbol, start: int) -> set[LineKey]:
        """A label's lines run from its #annotate lines up to the next label of any scope;
        a constant's lines end with its definition."""
        hidden: set[LineKey] = set()
        definition = symbol.line_id.line_num
        for line in file_lines:
            number = line.line_id.line_num
            if number < start:
                continue
            if number > definition and (
                not symbol.is_label or (isinstance(line, LabelLine) and not line.is_constant)
            ):
                break
            hidden.add(ListingPrettyPrinter._key(line))
        return hidden

    @staticmethod
    def _plan_collapse(plan: _ListingPlan, model: AssemblerModel, symbol, unit: str) -> None:
        run = [line for line in symbol.data_run if not line.is_muted]
        if not run:
            model.diagnostic_reporter.warn(
                symbol.line_id,
                f"'#annotate listing collapse' on '{symbol.name}' has no effect: no data follows it",
            )
            return
        first = run[0]
        total = sum(line.word_count for line in run)
        plan.collapses[ListingPrettyPrinter._key(first)] = _Collapse(first.word_count, total, first.address, unit)
        # Everything after the first data line, up to the run's last line, is left out.
        last = run[-1].line_id.line_num
        for line in symbol.data_run:
            if line is not first:
                plan.hidden.add(ListingPrettyPrinter._key(line))
        filename = first.line_id.filename
        plan.hidden.update(
            (filename, number) for number in range(first.line_id.line_num + 1, last + 1)
        )

    def _print_file_header(
        self,
        output: io.StringIO,
        filename: str,
        hex_width: int,
        continued: bool = False,
    ) -> None:
        COMMENT_HEADER = 'comment'
        comment_header_width = len(COMMENT_HEADER) if len(COMMENT_HEADER) > self.max_comment_width else self.max_comment_width

        output.write(f'\n\nFile: {filename}{" (continued)" if continued else ""}\n')
        output.write(
            '-'*(self.max_line_num_width + 2) + '+' +
            '-'*(self._address_size + 2) + '+' +
            '-'*(self._bytes_per_line*(hex_width+1) + 1) + '+' +
            '-'*(self.max_instruction_width + 2) + '+' +
            (
                '-'*(self._flow_width + 2) + '+'
                if self._flow_width
                else ''
            ) +
            '-'*(comment_header_width + 2) + '\n'
        )

        if self._address_size >= 8:
            address_header = 'address'
        elif self._address_size >= 4:
            address_header = 'addr'
        else:
            address_header = 'a'

        if self._bytes_per_line >= 5:
            bytes_header = 'machine code'
        elif self._bytes_per_line >= 2:
            if self._word_size == 8:
                bytes_header = 'bytes'
            else:
                bytes_header = 'words'
        else:
            if self._word_size == 8:
                bytes_header = 'b'
            else:
                bytes_header = 'w'

        if self.max_instruction_width >= 11:
            instruction_header = ' instruction'
        elif self.max_instruction_width >= 6:
            instruction_header = ' instr'
        else:
            instruction_header = ' i'

        output.write(
            'line'.center(self.max_line_num_width + 2) + '|' +
            address_header.center(self._address_size + 2) + '|' +
            bytes_header.center(self._bytes_per_line*(hex_width+1) + 1) + '|' +
            instruction_header.ljust(self.max_instruction_width + 2) + '|' +
            (
                f' {"flow":<{self._flow_width}} |'
                if self._flow_width
                else ''
            ) +
            f' {COMMENT_HEADER}\n'
        )

        output.write(
            '-'*(self.max_line_num_width + 2) + '+' +
            '-'*(self._address_size + 2) + '+' +
            '-'*(self._bytes_per_line*(hex_width+1) + 1) + '+' +
            '-'*(self.max_instruction_width + 2) + '+' +
            (
                '-'*(self._flow_width + 2) + '+'
                if self._flow_width
                else ''
            ) +
            '-'*(comment_header_width + 2) + '\n'
        )

    def _print_collapse_row(self, output: io.StringIO, hex_width: int, collapse: _Collapse) -> None:
        """The row after a collapsed data line: where the omitted words start, and how many."""
        byte_width = self._bytes_per_line * (hex_width + 1)
        output.write(
            ' ' * (self.max_line_num_width + 1)
            + ' | '
            + self._address_format_str.format(collapse.first_omitted)
            + ' | '
            + ' ' * byte_width
            + '| '
            + f'{" " * ListingPrettyPrinter.INSTRUCTION_INDENT + collapse.text(): <{self.max_instruction_width}}'
            + ' | '
            + (' ' * self._flow_width + ' | ' if self._flow_width else '')
            + '\n'
        )

    def _column_width(self, lobj: LineObject) -> int:
        width = len(lobj.instruction) + ListingPrettyPrinter.INSTRUCTION_INDENT
        mode, limit = self._overflow(lobj)
        return width if mode == 'none' else min(width, limit)

    def _instruction_rows(self, lobj: LineObject, instruction_str: str) -> list[str]:
        """The instruction text as rows: one row, unless it is wider than the line's overflow
        width, where it is cut short (`truncate`) or continued on the rows below (`wrap`)."""
        mode, limit = self._overflow(lobj)
        if mode == 'none' or len(instruction_str) <= limit:
            return [instruction_str]
        if mode == 'truncate':
            return [instruction_str[:limit - 3].rstrip() + '...']
        indent = ' ' * (len(instruction_str) - len(instruction_str.lstrip()) + 2)
        rows = []
        text = instruction_str
        while len(text) > limit:
            cut = self._wrap_point(text, limit, len(text) - len(text.lstrip()))
            rows.append(text[:cut].rstrip())
            text = indent + text[cut:].lstrip()
        rows.append(text)
        return rows

    def _print_line_object(
        self,
        output: io.StringIO,
        lobj: LineObject,
        hex_width: int,
        first_row_only: bool = False,
    ) -> None:
        # wite the lobj details to output using the following format:
        #    line number in decimal | address in hex | machine code in hex (6 bytes wide) | instruction text | comment text
        #     1 | 0000 | 00 00 00 00 00 00 | nop | this is a comment
        #
        # If the lobj is not of type LineWithBytes, then the machine code field is left blank.
        # If the lobj is of type LineWithBytes, then the machine code is shown as a series of bytes separated by spaces.
        # If the machine code is less than 6 bytes, then only those bytes are shown with the remaining being whitespace. If
        # the machine code is more than 6 bytes, then the extra bytes are shown on the next line with the other fields in
        # the line being whitespace.
        # The instruction text is left justified and padded with whitespace to the max_instruction_width.
        # The comment text is left justified.
        #

        # first, get the line bytes, if any
        line_bytes = None if not isinstance(lobj, LineWithWords) \
                        else ListingPrettyPrinter._generate_bytecode_line_string(
                            lobj.get_words(),
                            self._bytes_per_line,
                            self._word_size,
                            self._word_segment_size,
                        )

        # write the line number
        output.write(f' {lobj.line_id.line_num:{self.max_line_num_width}d} | ')

        # write the address
        if lobj.address is not None:
            output.write(self._address_format_str.format(lobj.address))
        else:
            output.write(' ' * (self._address_size))
        output.write(' | ')

        # write the machine code
        if line_bytes is not None:
            try:
                output.write(line_bytes[0])
            except IndexError as exc:
                raise InternalAssemblerError(lobj.line_id, f'line_bytes is empty for line {lobj}') from exc
        else:
            output.write(' ' * (self._bytes_per_line * (hex_width+1)))
        output.write('| ')

        # write the instruction
        if not isinstance(lobj, LabelLine) \
                and not isinstance(lobj, SetMemoryZoneLine) \
                and not isinstance(lobj, PreprocessorLine):
            instruction_str = ' '*ListingPrettyPrinter.INSTRUCTION_INDENT + lobj.instruction
        else:
            instruction_str = lobj.instruction
        instruction_rows = self._instruction_rows(lobj, instruction_str)
        output.write(f'{instruction_rows[0]: <{self.max_instruction_width}} | ')

        flow_annotations = (
            lobj.flow_annotation_lines
            if self._flow_width
            else ()
        )
        if self._flow_width:
            first_flow_annotation = (
                flow_annotations[0]
                if flow_annotations
                else ''
            )
            output.write(
                f'{first_flow_annotation: <{self._flow_width}} | '
            )

        # write the comment
        output.write(lobj.comment)
        output.write('\n')

        if first_row_only:
            return
        remaining_byte_rows = line_bytes[1:] if line_bytes is not None else ()
        remaining_flow_rows = flow_annotations[1:]
        remaining_instruction_rows = instruction_rows[1:]
        continuation_count = max(
            len(remaining_byte_rows),
            len(remaining_flow_rows),
            len(remaining_instruction_rows),
        )
        for index in range(continuation_count):
            self._print_continuation_row(
                output,
                hex_width,
                line_bytes=(
                    remaining_byte_rows[index]
                    if index < len(remaining_byte_rows)
                    else ''
                ),
                flow_annotation=(
                    remaining_flow_rows[index]
                    if index < len(remaining_flow_rows)
                    else ''
                ),
                instruction=(
                    remaining_instruction_rows[index]
                    if index < len(remaining_instruction_rows)
                    else ''
                ),
            )

    def _print_continuation_row(
        self,
        output: io.StringIO,
        hex_width: int,
        *,
        line_bytes: str = '',
        flow_annotation: str = '',
        instruction: str = '',
    ) -> None:
        """Print an aligned row below a line: its further bytes, flow annotations or wrapped text."""
        byte_width = self._bytes_per_line * (hex_width + 1)
        output.write(
            ' ' * (self.max_line_num_width + 1)
            + ' | '
            + ' ' * self._address_size
            + ' | '
            + f'{line_bytes:<{byte_width}}'
            + '| '
            + f'{instruction:<{self.max_instruction_width}}'
            + ' | '
            + (
                f'{flow_annotation:<{self._flow_width}} | '
                if self._flow_width
                else ''
            )
            + '\n'
        )

    @classmethod
    def _generate_bytecode_line_string(
        cls,
        line_words: list[Word],
        words_per_str: int,
        word_size: int,
        word_segment_size: int,
    ) -> list[str]:
        # convert the line_bytes to a list of strings, each string being a hex representation of a byte.
        # Each line should contain at most 6 bytes. There should be as many strings in the return list
        # as needed for each string to contain up to 6 bytes of line_bytes. The first byt through 6th byte
        # in line_bytes gets added to the first string in the list, the 7th through 12th bytes get added
        # to the second string in the list, etc. If the number of bytes in line_bytes is not a multiple of
        # 6, then the last string in the list will be padded with whitespace to make it 6 bytes wide.
        #
        # Example:
        #   line_bytes = b'\x00\x01\x02\x03\x04\x05\x06\x07\x08\x09\x0a\x0b\x0c\x0d\x0e\x0f'
        #   return = ['00 01 02 03 04 05', '06 07 08 09 0a 0b', '0c 0d 0e 0f    ']
        #
        #   line_bytes = b'\x00\x01\x02\x03\x04\x05\x06\x07\x08\x09\x0a\x0b\x0c\x0d\x0e'
        #   return = ['00 01 02 03 04 05', '06 07 08 09 0a 0b', '0c 0d 0e       ']
        #
        #   line_bytes = b'\x00\x01\x02\x03\x04\x05\x06\x07\x08\x09\x0a\x0b\x0c\x0d'
        #   return = ['00 01 02 03 04 05', '06 07 08 09 0a 0b', '0c 0d          ']
        #
        results: list[str] = []
        cur_str = None
        hex_width = Word(0, word_size, word_segment_size).ideal_hex_width
        for w in line_words:
            if cur_str is None:
                cur_str = ''
            cur_str += f'{w:x} '
            if len(cur_str) == words_per_str*(hex_width+1):
                results.append(cur_str)
                cur_str = None
        if cur_str is not None:
            results.append(f'{cur_str:<{words_per_str*(hex_width+1)}}')
        return results

    @staticmethod
    def _wrap_point(text: str, limit: int, minimum: int) -> int:
        """Where to break text that is wider than ``limit``: just after the last comma, else the
        last space, outside quotes and after ``minimum``; else at ``limit``."""
        comma = space = -1
        quote = None
        index = 0
        while index < limit:
            char = text[index]
            if quote:
                if char == '\\':
                    index += 1
                elif char == quote:
                    quote = None
            elif char in '"\'':
                quote = char
            elif char == ',' and index + 1 > minimum:
                comma = index + 1
            elif char == ' ' and index > minimum:
                space = index
            index += 1
        if comma > 0:
            return comma
        if space > 0:
            return space
        return limit

    @staticmethod
    def _key(line: LineObject) -> LineKey:
        return (line.line_id.filename, line.line_id.line_num)
