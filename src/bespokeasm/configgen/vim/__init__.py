import os
import re
from pathlib import Path

from bespokeasm.assembler.keywords import BYTECODE_DIRECTIVES_SET
from bespokeasm.assembler.keywords import COMPILER_DIRECTIVES_SET
from bespokeasm.assembler.keywords import expression_functions_for_isa
from bespokeasm.assembler.keywords import preprocessor_directives_for_isa
from bespokeasm.configgen import LanguageConfigGenerator
from bespokeasm.configgen.color_scheme import DEFAULT_COLOR_SCHEME
from bespokeasm.configgen.color_scheme import SyntaxElement
from bespokeasm.configgen.expression_scopes import VIM_CURRENT_ADDRESS_PATTERN
from bespokeasm.configgen.expression_scopes import VIM_IMMEDIATE_PREFIX_PATTERN
from bespokeasm.configgen.expression_scopes import VIM_LOW_HIGH_OPERATOR_PATTERN
from bespokeasm.configgen.hover_docs import build_hover_docs


class VimConfigGenerator(LanguageConfigGenerator):
    def __init__(
                self,
                config_file_path: str,
                is_verbose: int,
                vim_config_dir: str,
                language_name: str,
                language_version: str,
                code_extension: str,
            ) -> None:
        super().__init__(config_file_path, is_verbose, vim_config_dir, language_name, language_version, code_extension)

    def _get_vim_cterm_approximation(self, hex_color: str) -> int:
        """
        Convert hex color to approximate 256-color terminal color code for VIM.

        This uses a generic RGB-to-256-color mapping algorithm that works for any
        hex color, not just pre-defined ones. The 256-color palette consists of:
        - Colors 0-15: Standard ANSI colors
        - Colors 16-231: 6x6x6 RGB cube (216 colors)
        - Colors 232-255: Grayscale ramp (24 colors)

        Args:
            hex_color: Hex color string (with # prefix, case insensitive)

        Returns:
            Terminal color code (0-255)
        """
        # Parse hex color to RGB components
        hex_color = hex_color.lstrip('#').upper()
        if len(hex_color) != 6:
            return 15  # Default to white for invalid colors

        try:
            r = int(hex_color[0:2], 16)
            g = int(hex_color[2:4], 16)
            b = int(hex_color[4:6], 16)
        except ValueError:
            return 15  # Default to white for invalid hex

        # Check if it's close to grayscale first (colors 232-255)
        # If R, G, B are very close to each other, use grayscale ramp
        if abs(r - g) < 10 and abs(g - b) < 10 and abs(r - b) < 10:
            # Convert to grayscale (average of RGB)
            gray = (r + g + b) // 3
            # Map to 24-step grayscale ramp (232-255)
            # Each step represents about 10.4 gray levels (255/24.6)
            if gray < 8:
                return 16  # Very dark, use black from RGB cube
            elif gray > 247:
                return 231  # Very light, use white from RGB cube
            else:
                # Map to grayscale ramp: 232 + (0-23)
                gray_index = min(23, max(0, (gray - 8) // 10))
                return 232 + gray_index

        # Use 6x6x6 RGB cube (colors 16-231)
        # Each component (R,G,B) is mapped to 6 levels: 0,1,2,3,4,5
        # Formula: 16 + 36*r + 6*g + b (where r,g,b are 0-5)

        # Convert 0-255 RGB values to 0-5 cube coordinates
        # The 6 levels correspond to: 0, 95, 135, 175, 215, 255
        def rgb_to_cube_level(value):
            if value < 48:    # 0-47 -> 0
                return 0
            elif value < 115:  # 48-114 -> 1 (closest to 95)
                return 1
            elif value < 155:  # 115-154 -> 2 (closest to 135)
                return 2
            elif value < 195:  # 155-194 -> 3 (closest to 175)
                return 3
            elif value < 235:  # 195-234 -> 4 (closest to 215)
                return 4
            else:             # 235-255 -> 5 (closest to 255)
                return 5

        r_cube = rgb_to_cube_level(r)
        g_cube = rgb_to_cube_level(g)
        b_cube = rgb_to_cube_level(b)

        # Calculate color index in 6x6x6 cube
        color_index = 16 + (36 * r_cube) + (6 * g_cube) + b_cube

        return min(231, max(16, color_index))

    def _generate_vim_color_lines(self, lang_group: str) -> list:
        """
        Generate VIM color highlight lines by mapping generic syntax elements
        to VIM-specific highlighting groups.

        Args:
            lang_group: Language group prefix for VIM syntax highlighting

        Returns:
            List of VIM highlight command strings
        """
        lines = []

        # Mapping from generic syntax elements to VIM highlight groups
        vim_mappings = [
            (f'{lang_group}HexNumber', SyntaxElement.HEX_NUMBER),
            (f'{lang_group}BinNumber', SyntaxElement.BINARY_NUMBER),
            (f'{lang_group}DecNumber', SyntaxElement.DECIMAL_NUMBER),
            (f'{lang_group}OctNumber', SyntaxElement.OCTAL_NUMBER),
            (f'{lang_group}CharNumber', SyntaxElement.CHARACTER_NUMBER),
            (f'{lang_group}LabelName', SyntaxElement.LABEL_NAME),
            (f'{lang_group}LabelUsage', SyntaxElement.LABEL_USAGE),
            (f'{lang_group}LabelColon', SyntaxElement.PUNCTUATION_LABEL_COLON),
            (f'{lang_group}OperandLabelAt', SyntaxElement.OPERAND_LABEL_AT),
            (f'{lang_group}OperandLabelName', SyntaxElement.OPERAND_LABEL_NAME),
            (f'{lang_group}OperandLabelColon', SyntaxElement.OPERAND_LABEL_COLON),
            (f'{lang_group}String', SyntaxElement.STRING),
            (f'{lang_group}StringPunc', SyntaxElement.PUNCTUATION_STRING),
            (f'{lang_group}Escape', SyntaxElement.STRING_ESCAPE),
            (f'{lang_group}Comment', SyntaxElement.COMMENT),
            (f'{lang_group}Verbatim', SyntaxElement.VERBATIM_TEXT),
            (f'{lang_group}Param', SyntaxElement.PARAMETER),
            (f'{lang_group}AnnotationNamespace', SyntaxElement.ANNOTATION_NAMESPACE),
            (f'{lang_group}MemoryZone', SyntaxElement.MEMORY_ZONE),
            (f'{lang_group}MemoryZoneName', SyntaxElement.MEMORY_ZONE),
            (f'{lang_group}MemoryZoneQuoted', SyntaxElement.MEMORY_ZONE),
            (f'{lang_group}AnnotationArgument', SyntaxElement.ANNOTATION_ARGUMENT),
            (f'{lang_group}AnnotationPunct', SyntaxElement.PUNCTUATION_SEPARATOR),
            (f'{lang_group}AnnotationValue', SyntaxElement.ANNOTATION_VALUE),
            (f'{lang_group}OutputFormatName', SyntaxElement.OUTPUT_FORMAT_NAME),
            (f'{lang_group}OutputFormatOption', SyntaxElement.OUTPUT_FORMAT_OPTION),
            (f'{lang_group}OutputFormatValue', SyntaxElement.OUTPUT_FORMAT_VALUE),
            (f'{lang_group}OutputFormatPunct', SyntaxElement.PUNCTUATION_SEPARATOR),
            (f'{lang_group}Separator', SyntaxElement.PUNCTUATION_SEPARATOR),
            (f'{lang_group}Continuation', SyntaxElement.PUNCTUATION_SEPARATOR),
            (f'{lang_group}Instruction', SyntaxElement.INSTRUCTION),
            (f'{lang_group}Macro', SyntaxElement.MACRO),
            (f'{lang_group}Register', SyntaxElement.REGISTER),
            (f'{lang_group}ConstName', SyntaxElement.CONSTANT_NAME),
            (f'{lang_group}FlowCoordinateName', SyntaxElement.FLOW_COORDINATE_NAME),
            (
                f'{lang_group}FlowCoordinateDefinition',
                SyntaxElement.FLOW_COORDINATE_DEFINITION,
            ),
            (f'{lang_group}FlowCounterName', SyntaxElement.FLOW_COUNTER_NAME),
            (f'{lang_group}FlowCounterUsage', SyntaxElement.FLOW_COUNTER_USAGE),
            (f'{lang_group}FlowOperator', SyntaxElement.FLOW_OPERATOR),
            (f'{lang_group}FlowAssignment', SyntaxElement.OPERATOR),
            (f'{lang_group}CompilerLabel', SyntaxElement.COMPILER_LABEL),
            (f'{lang_group}PreProc', SyntaxElement.PREPROCESSOR),
            (f'{lang_group}PreProcPunc', SyntaxElement.PUNCTUATION_PREPROCESSOR),
            (f'{lang_group}DataType', SyntaxElement.DATA_TYPE),
            (f'{lang_group}Operator', SyntaxElement.OPERATOR),
            (f'{lang_group}LowHighOperator', SyntaxElement.LOW_HIGH_OPERATOR),
            (f'{lang_group}CurrentAddress', SyntaxElement.CURRENT_ADDRESS),
            (f'{lang_group}ImmediatePrefix', SyntaxElement.IMMEDIATE_PREFIX),
            (f'{lang_group}AssignOp', SyntaxElement.OPERATOR),
            (f'{lang_group}Directive', SyntaxElement.DIRECTIVE),
        ]

        # Generate standard color lines with background color inheritance
        for vim_name, syntax_element in vim_mappings:
            hex_color = DEFAULT_COLOR_SCHEME.get_color(syntax_element)
            cterm_color = self._get_vim_cterm_approximation(hex_color)
            # Use NONE for background to inherit from Normal highlight group
            lines.append(f'hi {vim_name} guifg={hex_color} guibg=NONE ctermfg={cterm_color} ctermbg=NONE')

        # Special colors with styling (brackets get bold formatting)
        bracket_color = DEFAULT_COLOR_SCHEME.get_color(SyntaxElement.BRACKET)
        bracket_cterm = self._get_vim_cterm_approximation(bracket_color)
        lines.append(f'hi {lang_group}Bracket guifg={bracket_color} guibg=NONE ctermfg={bracket_cterm} \
ctermbg=NONE gui=bold cterm=bold')

        double_bracket_color = DEFAULT_COLOR_SCHEME.get_color(SyntaxElement.DOUBLE_BRACKET)
        double_bracket_cterm = self._get_vim_cterm_approximation(double_bracket_color)
        lines.append(f'hi {lang_group}DoubleBracket guifg={double_bracket_color} guibg=NONE ctermfg={double_bracket_cterm} \
ctermbg=NONE gui=bold cterm=bold')

        paren_color = DEFAULT_COLOR_SCHEME.get_color(SyntaxElement.PARENTHESIS)
        paren_cterm = self._get_vim_cterm_approximation(paren_color)
        lines.append(f'hi {lang_group}Paren guifg={paren_color} guibg=NONE ctermfg={paren_cterm} ctermbg=NONE')

        return lines

    def generate(self) -> None:
        syntax_dir_path = os.path.join(self.export_dir, 'syntax')
        ftdetect_dir_path = os.path.join(self.export_dir, 'ftdetect')
        ftplugin_dir_path = os.path.join(self.export_dir, 'ftplugin')
        autoload_dir_path = os.path.join(self.export_dir, 'autoload')

        Path(syntax_dir_path).mkdir(parents=True, exist_ok=True)
        Path(ftdetect_dir_path).mkdir(parents=True, exist_ok=True)
        Path(ftplugin_dir_path).mkdir(parents=True, exist_ok=True)
        Path(autoload_dir_path).mkdir(parents=True, exist_ok=True)

        if self.verbose >= 1:
            print(f'Generating Vim syntax files for language "{self.language_id}" into: {self.export_dir}')

        # Sanitize Vim filetype: lowercase, no dashes
        vim_filetype = self.language_id.replace('-', '').lower()
        if vim_filetype and vim_filetype[0].isdigit():
            vim_filetype = '_' + vim_filetype

        syntax_fp = os.path.join(syntax_dir_path, f'{vim_filetype}.vim')
        ftdetect_fp = os.path.join(ftdetect_dir_path, f'{vim_filetype}.vim')

        syntax_text = self._build_syntax_vim(vim_filetype)
        with open(syntax_fp, 'w', encoding='utf-8') as f:
            f.write(syntax_text)
            if self.verbose > 1:
                print(f'  generated {os.path.basename(syntax_fp)}')

        ftdetect_text = self._build_ftdetect_vim(vim_filetype)
        with open(ftdetect_fp, 'w', encoding='utf-8') as f:
            f.write(ftdetect_text)
            if self.verbose > 1:
                print(f'  generated {os.path.basename(ftdetect_fp)}')

        ftplugin_fp = os.path.join(ftplugin_dir_path, f'{vim_filetype}.vim')
        ftplugin_text = self._build_ftplugin_vim(vim_filetype)
        with open(ftplugin_fp, 'w', encoding='utf-8') as f:
            f.write(ftplugin_text)
            if self.verbose > 1:
                print(f'  generated {os.path.basename(ftplugin_fp)}')

        docs_fp = os.path.join(autoload_dir_path, f'{vim_filetype}_docs.vim')
        docs_text = self._build_docs_autoload_vim(vim_filetype)
        with open(docs_fp, 'w', encoding='utf-8') as f:
            f.write(docs_text)
            if self.verbose > 1:
                print(f'  generated {os.path.basename(docs_fp)}')

    def _vim_escape(self, token: str) -> str:
        # Escape Vim regex special chars
        # Escape backslash first
        escaped = token.replace('\\', '\\\\')
        for ch in ['.', '+', '*', '?', '^', '$', '(', ')', '[', ']', '{', '}', '|', '-']:
            escaped = escaped.replace(ch, '\\' + ch)
        return escaped

    def _alternation(self, items: list[str]) -> str:
        if len(items) == 0:
            return ''
        return '\\%(' + '\\|'.join([self._vim_escape(it) for it in items]) + '\\)'

    def _join_keywords(self, items: list[str]) -> str:
        # space-separated; do not escape to allow Vim to treat each as a keyword
        return ' '.join(items)

    @staticmethod
    def _vim_symbol_pattern(pattern: str) -> str:
        """Translate a canonical Python/TextMate symbol pattern to Vim regex."""
        translated = (
            pattern
            .replace('(?!_)', r'\%(_\)\@!')
            .replace('(?:', r'\%(')
            .replace('|', r'\|')
            .replace('+', r'\+')
        )
        # a group opened with \%( must be closed with \) — a bare ')' is a
        # literal in Vim regex and leaves the group unbalanced (E54)
        return re.sub(r'(?<!\\)\)', r'\\)', translated)

    def _build_syntax_vim(self, vim_filetype: str) -> str:
        # Collect token groups
        from bespokeasm.assembler.keywords import BUILTIN_CONSTANTS_SET
        instructions = list(self.model.instruction_mnemonics)
        macros = list(self.model.macro_mnemonics)
        registers = list(self.model.registers)
        predefined_labels = list(self.model.predefined_labels) + list(BUILTIN_CONSTANTS_SET)

        # Directives and datatypes prefixed with '.'
        compiler_directives = ['.' + d for d in COMPILER_DIRECTIVES_SET]
        data_types = ['.' + d for d in sorted(BYTECODE_DIRECTIVES_SET | set(self.model.directive_aliases))]

        # Preprocessor directives (sorted by length desc to avoid prefix shadowing)
        preproc_directives = sorted(
            preprocessor_directives_for_isa(self.model.flow_counters_enabled),
            key=len,
            reverse=True,
        )

        expr_functions = list(expression_functions_for_isa(self.model.flow_counters_enabled))

        # Build vim regex alternations
        directives_words = [d.lstrip('.') for d in compiler_directives]
        datatypes_words = [d.lstrip('.') for d in data_types]
        # Emit separate regions for each directive to keep patterns simple.
        preproc_alt = self._alternation(preproc_directives)
        registers_kw = self._join_keywords(registers)
        instructions_alt = self._alternation(instructions)
        macros_alt = self._alternation(macros)
        operations_alt = self._alternation(list(self.model.operation_mnemonics))
        # Add word boundary to each label alternative as well
        if predefined_labels:
            labels_alt = '\\%(' + '\\|'.join([self._vim_escape(w) + r'\>' for w in predefined_labels]) + '\\)'
        else:
            labels_alt = ''
        expr_funcs_alt = self._alternation(expr_functions)
        symbol_pattern = self._vim_symbol_pattern(self._label_pattern())
        constant_pattern = self._vim_symbol_pattern(self._constant_pattern())

        lang_group = vim_filetype
        flow_contains = (
            [
                f'{lang_group}FlowCounterUsage',
                f'{lang_group}FlowOperator',
            ]
            if self.model.flow_counters_enabled
            else []
        )
        bracket_contains = ','.join([
            f'{lang_group}Register',
            f'{lang_group}HexNumber',
            f'{lang_group}BinNumber',
            f'{lang_group}DecNumber',
            f'{lang_group}OctNumber',
            f'{lang_group}CharNumber',
            f'{lang_group}CompilerLabel',
            f'{lang_group}OperandLabelAt',
            f'{lang_group}OperandLabelName',
            f'{lang_group}Operator',
            f'{lang_group}LowHighOperator',
            f'{lang_group}CurrentAddress',
            f'{lang_group}DoubleBracketExpr',
            f'{lang_group}BracketExpr',
            f'{lang_group}ParenExpr',
            f'{lang_group}Param',
            f'{lang_group}LabelUsage',
        ] + flow_contains)
        # Operands in parentheses or braces, colored like brackets.
        enclosed_forms = [(enclosure, depth) for enclosure, depth, _, _ in self._enclosed_addressing_patterns()]

        def enclosed_group(enclosure: str, depth: int) -> str:
            return f'{"Double" if depth == 2 else ""}{"Paren" if enclosure == "parentheses" else "Brace"}AddressExpr'

        operand_contains = ','.join([f'{lang_group}{enclosed_group(*form)}' for form in enclosed_forms] + [
            f'{lang_group}String',
            f'{lang_group}Register',
            f'{lang_group}HexNumber',
            f'{lang_group}BinNumber',
            f'{lang_group}DecNumber',
            f'{lang_group}OctNumber',
            f'{lang_group}CharNumber',
            f'{lang_group}CompilerLabel',
            f'{lang_group}OperandLabelAt',
            f'{lang_group}OperandLabelName',
            f'{lang_group}Operator',
            f'{lang_group}LowHighOperator',
            f'{lang_group}ImmediatePrefix',
            f'{lang_group}CurrentAddress',
            f'{lang_group}Separator',
            f'{lang_group}DoubleBracketExpr',
            f'{lang_group}BracketExpr',
            f'{lang_group}ParenExpr',
            f'{lang_group}Param',
            f'{lang_group}LabelUsage',
        ] + flow_contains)
        directive_contains = ','.join([
            f'{lang_group}String',
            f'{lang_group}HexNumber',
            f'{lang_group}BinNumber',
            f'{lang_group}DecNumber',
            f'{lang_group}OctNumber',
            f'{lang_group}CharNumber',
            f'{lang_group}CompilerLabel',
            f'{lang_group}Operator',
            f'{lang_group}LowHighOperator',
            f'{lang_group}CurrentAddress',
            f'{lang_group}DoubleBracketExpr',
            f'{lang_group}BracketExpr',
            f'{lang_group}ParenExpr',
            f'{lang_group}Param',
        ] + flow_contains)
        operation_line_end = fr'\s*\ze\<{operations_alt}\>\|\s*\ze;\|$' if operations_alt else r'\s*\ze;\|$'

        lines: list[str] = []
        lines.append('if exists("b:current_syntax")')
        lines.append('  finish')
        lines.append('endif')
        lines.append('')
        lines.append('syn case ignore')
        lines.append('')
        # Comments
        lines.append(f'syn match {lang_group}Comment /;.*/ contains=@Spell')
        # Strings (double and single quoted) - only allow escape sequences inside
        # This prevents all keywords and other syntax elements from being highlighted within strings
        lines.append(f'syn region {lang_group}String matchgroup={lang_group}StringPunc start=+"+ \
skip=+\\.+ end=+"+ oneline contains={lang_group}Escape')
        lines.append(f"syn region {lang_group}String matchgroup={lang_group}StringPunc start=+'+ \
skip=+\\.+ end=+'+ oneline contains={lang_group}Escape")
        # Escapes inside strings
        lines.append(
            fr"syn match {lang_group}Escape /\\x[0-9A-Fa-f]\{{2}}\|\\o[0-7]\{{2}}\|\\[abfnrtv\"']\|\\\\/ contained"
        )
        lines.append(fr'syn match {lang_group}Separator /,/ contained')
        lines.append(fr'syn match {lang_group}Param /{symbol_pattern}/ contained')
        # Numbers (split for per-type coloring)
        # - Ensure prefixes like '$' and '%' are included in the match
        # - Prevent numbers from being highlighted inside strings
        lines.append(fr'syn match {lang_group}HexNumber /\$\x\+\>/')
        lines.append(fr'syn match {lang_group}HexNumber /\<0x\x\+\>/')
        lines.append(fr'syn match {lang_group}HexNumber /\<[0-9A-Fa-f]\+H\>/')
        lines.append(fr'syn match {lang_group}BinNumber /\%\(b\|%\)[01]\+\>/')
        lines.append(fr'syn match {lang_group}BinNumber /\<[01]\+[bB]\>/')
        lines.append(fr'syn match {lang_group}OctNumber /\<\%\(0o[0-7]\+\|[0-7]\+[qQoO]\)\>/')
        lines.append(fr'syn match {lang_group}DecNumber /\<\d\+\>/')
        lines.append(f"syn match {lang_group}CharNumber /'\\%(\\\\.\\|[^'\\\\]\\)'/")
        # Labels
        lines.append(
            fr'syn match {lang_group}LabelName '
            fr'/^\s*{symbol_pattern}\s*\ze:/ contained'
        )
        lines.append(fr'syn match {lang_group}LabelColon /:/ contained')
        # A label after an origin or zone directive's argument: `.org $10 name:`.
        lines.append(
            fr'syn match {lang_group}DirectiveLabelName '
            fr'/\%(\s\)\@<={symbol_pattern}\ze\s*:\%(=\)\@!/ contained'
        )
        lines.append(
            fr'syn match {lang_group}LabelName '
            fr'/^\s*{symbol_pattern}\s*:/ '
            fr'contains={lang_group}LabelName,{lang_group}LabelColon'
        )
        lines.append(
            fr'syn match {lang_group}OperandLabelAt /@\ze{symbol_pattern}\s*:/'
        )
        lines.append(
            fr'syn match {lang_group}OperandLabelName '
            fr'/\%(@\)\@<={symbol_pattern}\ze\s*:/'
        )
        lines.append(
            fr'syn match {lang_group}OperandLabelColon '
            fr'/\%(@{symbol_pattern}\s*\)\@<=:/'
        )

        # Constant assignments (name before '=' or EQU at start-of-line)
        lines.append(
            fr'syn match {lang_group}ConstName '
            fr'/^\s*\zs{constant_pattern}\ze\s*\%(=\|EQU\)/'
        )
        lines.append(
            fr'syn match {lang_group}AssignOp '
            fr'/^\s*{constant_pattern}\s*\zs\%(=\|EQU\)/'
        )
        lines.append(
            fr'syn match {lang_group}FlowCoordinateDefinition '
            fr'/^\s*\zs{symbol_pattern}\ze\s*:=/'
        )
        lines.append(
            fr'syn match {lang_group}FlowCounterUsage '
            fr'/\<\%(COORDINATE\|COUNTER\)\s*(\s*\zs{symbol_pattern}\ze/'
        )
        lines.append(
            fr'syn match {lang_group}FlowCounterName '
            fr'/^\s*#track\s\+\zs{symbol_pattern}/'
        )
        lines.append(
            fr'syn match {lang_group}FlowCounterName '
            fr'/^\s*#track.\{{-}}\<as\s*=\s*\zs{symbol_pattern}/'
        )
        lines.append(
            fr'syn match {lang_group}FlowCounterName '
            fr'/^\s*#track.\{{-}}\<mode\s*=\s*\zs{symbol_pattern}/'
        )
        lines.append(
            fr'syn match {lang_group}FlowCounterUsage '
            fr'/^\s*#\%(endtrack\|entry\|resume\|set\|suspend\)'
            fr'\s\+\zs{symbol_pattern}/'
        )
        lines.append(
            fr'syn match {lang_group}FlowAssignment '
            fr'/^\s*{symbol_pattern}\s*\zs:=/'
        )
        # Directives and datatypes
        for w in directives_words:
            lines.append(
                fr'syn region {lang_group}DirectiveLine '
                fr'matchgroup={lang_group}Directive '
                fr'start=/\s*\.{self._vim_escape(w)}\>/ '
                fr'end=/\s*\ze;\|$/ oneline '
                # Only compiler directives name memory zones: `.memzone RAM`, `.org $10 "RAM"`.
                fr'contains={directive_contains},{lang_group}MemoryZoneName,{lang_group}MemoryZoneQuoted,'
                fr'{lang_group}DirectiveLabelName,{lang_group}LabelColon'
            )
        # A trailing \ continues a data directive or an embedded string on the next line. The
        # match is top level, for the continuation lines, and in the data directive region; an
        # instruction or other directive region does not contain it.
        lines.append(fr'syn match {lang_group}Continuation /\\\ze\s*$/')
        for w in datatypes_words:
            lines.append(
                fr'syn region {lang_group}DataTypeLine '
                fr'matchgroup={lang_group}DataType '
                fr'start=/\s*\.{self._vim_escape(w)}\>/ '
                fr'end=/\s*\ze;\|$/ oneline '
                fr'contains={directive_contains},{lang_group}Continuation'
            )
        # Preprocessor
        if preproc_alt:
            # Highlight the leading '#' separately as punctuation and chain to macro name
            lines.append(fr'syn match {lang_group}PreProcPunc /^\s*\zs#/ nextgroup={lang_group}PreProc skipwhite')
            # Highlight the macro name as a contained match following '#'
            for w in preproc_directives:
                lines.append(fr'syn match {lang_group}PreProc /\<' + self._vim_escape(w) + r'\>/ contained')
        # Expression functions
        if expr_funcs_alt:
            lines.append(fr'syn match {lang_group}Operator /\<' + expr_funcs_alt + r'\>\ze\s*(/')
        # Operators
        lines.append(
            rf'syn match {lang_group}Operator '
            r'/==\|!=\|>=\|<=\|>>\|<<\|>\|<\|[+\-*/&|^~]/'
        )
        # `*` as the current address and `<`/`>` as the low and high operators, where the
        # instruction set turns them on; defined after Operator so they win where both match.
        syntax = self.model.expression_syntax
        if syntax.current_address is not None:
            lines.append(f'syn match {lang_group}CurrentAddress /{VIM_CURRENT_ADDRESS_PATTERN}/')
        if syntax.low_high_operators is not None:
            lines.append(f'syn match {lang_group}LowHighOperator /{VIM_LOW_HIGH_OPERATOR_PATTERN}/')
        if self.model.uses_immediate_prefix:
            lines.append(f'syn match {lang_group}ImmediatePrefix /{VIM_IMMEDIATE_PREFIX_PATTERN}/')
        lines.append(
            # Function names are functions only as calls, so a symbol may share the name.
            fr'syn match {lang_group}FlowOperator /\<\%(COORDINATE\|COUNTER\)\>\ze\s*(/'
        )
        # Registers
        if registers_kw:
            lines.append(f'syn keyword {lang_group}Register ' + registers_kw)
        # Instructions and macros
        if instructions_alt:
            lines.append(
                fr'syn region {lang_group}InstrLine '
                fr'matchgroup={lang_group}Instruction '
                fr'start=/\<{instructions_alt}\>/ '
                fr'end=/{operation_line_end}/ oneline '
                fr'contains={operand_contains}'
            )
        if macros_alt:
            lines.append(
                fr'syn region {lang_group}MacroLine '
                fr'matchgroup={lang_group}Macro '
                fr'start=/\<{macros_alt}\>/ '
                fr'end=/{operation_line_end}/ oneline '
                fr'contains={operand_contains}'
            )
        # Compiler predefined labels
        if labels_alt:
            lines.append(fr'syn match {lang_group}CompilerLabel /\<' + labels_alt + r'/')

        # Punctuation
        lines.append(
            fr'syn region {lang_group}DoubleBracketExpr '
            fr'matchgroup={lang_group}DoubleBracket '
            fr'start=/\[\[/ end=/\]\]/ oneline '
            fr'contains={bracket_contains}'
        )
        lines.append(
            fr'syn region {lang_group}BracketExpr '
            fr'matchgroup={lang_group}Bracket '
            fr'start=/\[\(\[\)\@!/ end=/\]/ oneline '
            fr'contains={bracket_contains}'
        )
        lines.append(
            fr'syn region {lang_group}ParenExpr '
            fr'matchgroup={lang_group}Paren '
            fr'start=/(/ end=/)/ oneline '
            fr'contains={bracket_contains}'
        )
        # Defined after ParenExpr so they win there, the deeper form last so `((vec))` is deferred.
        # A parenthesized group counts when it is a whole operand: after whitespace or a comma,
        # and followed by a comma, a comment or the end of the line. Braces never group.
        paren_body = r'\%(\%([^();]\|([^();]*)\)*'
        for enclosure, depth in sorted(enclosed_forms, key=lambda form: form[1]):
            bracket_group = 'DoubleBracket' if depth == 2 else 'Bracket'
            if enclosure == 'parentheses':
                start = fr'\%([^[:space:],]\)\@1<!{"(" * depth}{paren_body}{")" * depth}\s*\%([,;]\|$\)\)\@='
                end = ')' * depth
            else:
                start, end = '{' * depth, '}' * depth
            lines.append(
                fr'syn region {lang_group}{enclosed_group(enclosure, depth)} '
                fr'matchgroup={lang_group}{bracket_group} '
                fr'start=/{start}/ '
                fr'end=/{end}/ oneline contained '
                fr'contains={bracket_contains}'
            )

        # #annotate: the namespace, argument names, '=' and word values, up to any comment.
        # Defined after the instruction, macro and label rules so these win a same-position tie
        # (an argument value such as `int` can also be a mnemonic).
        namespaces, arguments = self.model.annotation_highlight_names
        lines.append(
            fr'syn match {lang_group}AnnotationNamespace '
            fr'/\%(^\s*#annotate\s\+\)\@<={self._alternation(namespaces)}\>/'
        )
        lines.append(
            fr'syn match {lang_group}AnnotationArgument '
            fr'/\%(^\s*#annotate\>[^;]*\)\@<=\<{self._alternation(arguments)}\>/'
        )
        lines.append(fr'syn match {lang_group}AnnotationPunct /\%(^\s*#annotate\>[^;]*\)\@<==/')
        # #output-format <format> <option>=<value> ...: the format's name, then its options and values.
        lines.append(fr'syn match {lang_group}OutputFormatName /\%(^\s*#output-format\s\+\)\@<=\h\w*/')
        lines.append(
            fr'syn match {lang_group}OutputFormatOption '
            fr'/\%(^\s*#output-format\s\+\h\w*\s[^;]*\)\@<=\%(=\)\@<!\<\h\w*\>/'
        )
        lines.append(fr'syn match {lang_group}OutputFormatPunct /\%(^\s*#output-format\>[^;]*\)\@<==/')
        lines.append(fr'syn match {lang_group}OutputFormatValue /\%(^\s*#output-format\>[^;]*=\)\@<=\w\+/')
        # A memory zone's name where a line defines or selects it, or `.org` counts from it.
        # Defined after the label and string rules so these win where both match.
        lines.append(fr'syn match {lang_group}MemoryZone /\%(^\s*#create_memzone\s\+\)\@<=\h\w*/')
        lines.append(fr'syn match {lang_group}MemoryZoneName /\%(\.memzone\s\+\)\@<=\h\w*/ contained')
        lines.append(
            fr'syn region {lang_group}MemoryZoneQuoted matchgroup={lang_group}StringPunc '
            r'start=/"\ze\h\w*"/ end=/"/ oneline contained'
        )
        lines.append(
            fr'syn match {lang_group}AnnotationValue '
            r'/\%(^\s*#annotate\>[^;]*=\s*\)\@<=\h\w*\>/'
        )
        # A continued #annotate: from the first line's trailing \ to the end of the first line
        # that does not end in \. The rules above only match on the #annotate line itself, so
        # contained copies highlight the continuation lines.
        annotation_parts = ','.join(
            f'{lang_group}{group}' for group in (
                'AnnotationArgument', 'AnnotationPunct', 'AnnotationValue', 'String', 'Comment',
                'HexNumber', 'BinNumber', 'DecNumber', 'CharNumber',
            )
        )
        lines.append(
            fr'syn region {lang_group}AnnotationContinued matchgroup={lang_group}AnnotationPunct '
            r'start=/\%(^\s*#annotate\>[^;]*\)\@<=\\\s*$/ end=/\%(\\\s*\)\@<!$/ '
            f'contains={annotation_parts}'
        )
        lines.append(
            fr'syn match {lang_group}AnnotationArgument /\<{self._alternation(arguments)}\>/ contained'
        )
        lines.append(fr'syn match {lang_group}AnnotationPunct /=\|\\\s*$/ contained')
        lines.append(fr'syn match {lang_group}AnnotationValue /\%(=\s*\)\@<=\h\w*\>/ contained')
        # #verbatim blocks: every line between the directives is one group, with nothing
        # highlighted inside. The region starts at the #verbatim line, whose parts contained rules
        # anchored to that line highlight, and ends before #endverbatim, so the usual rules apply there.
        verbatim_namespaces = self.model.verbatim_namespaces
        if verbatim_namespaces:
            verbatim_alt = self._alternation(verbatim_namespaces)
            head = fr'^\s*#verbatim\s\+{verbatim_alt}\>'
            lines.append(fr'syn match {lang_group}AnnotationNamespace /\%(^\s*#verbatim\s\+\)\@<={verbatim_alt}\>/')
            lines.append(fr'syn match {lang_group}VerbatimPunc /^\s*\zs#\ze\%(verbatim\)\>/ contained')
            lines.append(fr'syn match {lang_group}VerbatimDirective /\%(^\s*#\)\@<=verbatim\>/ contained')
            lines.append(
                fr'syn match {lang_group}VerbatimNamespace /\%(^\s*#verbatim\s\+\)\@<={verbatim_alt}\>/ contained'
            )
            # A part may follow the namespace: `#verbatim script header`.
            part_names = sorted({
                part
                for namespace in verbatim_namespaces
                for part in self.model.annotation_namespaces[namespace].verbatim_part_names
            })
            groups = ['VerbatimPunc', 'VerbatimDirective', 'VerbatimNamespace', 'VerbatimComment']
            if part_names:
                part_alt = self._alternation(part_names)
                lines.append(fr'syn match {lang_group}VerbatimPart /\%({head}\s\+\)\@<={part_alt}\>/ contained')
                head = fr'{head}\%(\s\+{part_alt}\>\)\='
                groups.append('VerbatimPart')
            lines.append(fr'syn match {lang_group}VerbatimComment /\%({head}\s*\)\@<=;.*/ contained')
            verbatim_parts = ','.join(f'{lang_group}{group}' for group in groups)
            lines.append(
                fr'syn region {lang_group}Verbatim start=/^\ze\s*#verbatim\s\+{verbatim_alt}\>/ '
                fr'end=/^\ze\s*#endverbatim\>/ contains={verbatim_parts}'
            )
        lines.append('')
        # Base links (fallbacks if explicit colors below are not supported)
        lines.append(f'hi def link {lang_group}Comment Comment')
        lines.append(f'hi def link {lang_group}String String')
        lines.append(f'hi def link {lang_group}Verbatim String')
        lines.append(f'hi def link {lang_group}VerbatimPunc {lang_group}PreProcPunc')
        lines.append(f'hi def link {lang_group}VerbatimDirective {lang_group}PreProc')
        lines.append(f'hi def link {lang_group}VerbatimNamespace {lang_group}AnnotationNamespace')
        lines.append(f'hi def link {lang_group}VerbatimComment {lang_group}Comment')
        lines.append(f'hi def link {lang_group}VerbatimPart {lang_group}AnnotationValue')
        lines.append(f'hi def link {lang_group}StringPunc Delimiter')
        lines.append(f'hi def link {lang_group}HexNumber Number')
        lines.append(f'hi def link {lang_group}BinNumber Number')
        lines.append(f'hi def link {lang_group}DecNumber Number')
        lines.append(f'hi def link {lang_group}OctNumber Number')
        lines.append(f'hi def link {lang_group}LowHighOperator Operator')
        lines.append(f'hi def link {lang_group}CurrentAddress Special')
        lines.append(f'hi def link {lang_group}CharNumber Number')
        lines.append(f'hi def link {lang_group}LabelName Label')
        lines.append(f'hi def link {lang_group}DirectiveLabelName {lang_group}LabelName')
        lines.append(f'hi def link {lang_group}LabelUsage Identifier')
        lines.append(f'hi def link {lang_group}LabelColon Delimiter')
        lines.append(f'hi def link {lang_group}OperandLabelAt Delimiter')
        lines.append(f'hi def link {lang_group}OperandLabelName Label')
        lines.append(f'hi def link {lang_group}OperandLabelColon Delimiter')
        lines.append(f'hi def link {lang_group}Directive Statement')
        lines.append(f'hi def link {lang_group}DataType Type')
        lines.append(f'hi def link {lang_group}PreProc PreProc')
        lines.append(f'hi def link {lang_group}PreProcPunc PreProc')
        lines.append(f'hi def link {lang_group}Operator Operator')
        lines.append(f'hi def link {lang_group}Register Identifier')
        lines.append(f'hi def link {lang_group}Instruction Keyword')
        lines.append(f'hi def link {lang_group}Macro Keyword')
        lines.append(f'hi def link {lang_group}ConstName Constant')
        lines.append(f'hi def link {lang_group}FlowCoordinateName Identifier')
        lines.append(f'hi def link {lang_group}FlowCoordinateDefinition Identifier')
        lines.append(f'hi def link {lang_group}FlowCounterName Identifier')
        lines.append(f'hi def link {lang_group}FlowCounterUsage Identifier')
        lines.append(f'hi def link {lang_group}FlowOperator Operator')
        lines.append(f'hi def link {lang_group}FlowAssignment Operator')
        lines.append(f'hi def link {lang_group}CompilerLabel Constant')
        lines.append(f'hi def link {lang_group}Escape SpecialChar')
        lines.append(f'hi def link {lang_group}Bracket Delimiter')
        lines.append(f'hi def link {lang_group}DoubleBracket Delimiter')
        lines.append(f'hi def link {lang_group}Paren Delimiter')
        lines.append(f'hi def link {lang_group}Separator Delimiter')
        lines.append(f'hi def link {lang_group}Continuation Delimiter')
        lines.append(f'hi def link {lang_group}Param Identifier')
        lines.append(f'hi def link {lang_group}AnnotationNamespace Identifier')
        lines.append(f'hi def link {lang_group}MemoryZone Identifier')
        lines.append(f'hi def link {lang_group}MemoryZoneName {lang_group}MemoryZone')
        lines.append(f'hi def link {lang_group}MemoryZoneQuoted {lang_group}MemoryZone')
        lines.append(f'hi def link {lang_group}AnnotationArgument Identifier')
        lines.append(f'hi def link {lang_group}AnnotationPunct Delimiter')
        lines.append(f'hi def link {lang_group}AnnotationValue Constant')
        lines.append(f'hi def link {lang_group}OutputFormatName Identifier')
        lines.append(f'hi def link {lang_group}OutputFormatOption Identifier')
        lines.append(f'hi def link {lang_group}OutputFormatValue Constant')
        lines.append(f'hi def link {lang_group}OutputFormatPunct Delimiter')
        # BespokeASM color scheme from central configuration
        color_lines = self._generate_vim_color_lines(lang_group)
        lines.extend(color_lines)
        lines.append('')
        lines.append(f'let b:current_syntax = "{vim_filetype}"')

        if not self.model.flow_counters_enabled:
            flow_group_prefix = f'{lang_group}Flow'
            lines = [line for line in lines if flow_group_prefix not in line]

        return '\n'.join(lines) + '\n'

    def _build_ftdetect_vim(self, vim_filetype: str) -> str:
        ext = self.code_extension
        guard = f'g:did_bespokeasm_ftdetect_{vim_filetype}'
        lines = [
            f'if exists("{guard}") | finish | endif',
            f'let {guard} = 1',
            f'autocmd BufRead,BufNewFile *.{ext} setfiletype {vim_filetype}',
            '',
        ]
        return '\n'.join(lines)

    def _build_ftplugin_vim(self, vim_filetype: str) -> str:
        # Vim user-defined command names cannot contain underscores
        # (see :help E182 / :help command-name).
        cmd_suffix = vim_filetype.replace('_', '')
        symbol_pattern = self._vim_symbol_pattern(self._label_pattern())
        lines = [
            '" BespokeASM generated ftplugin.',
            '" Known limitations:',
            '" - Cross-file label resolution is not supported.',
            f'" - Buffers larger than g:bespokeasm_{vim_filetype}_max_scan_lines are not scanned.',
            '" - Operand-label scoping is approximated across the whole buffer.',
            '" - Hover popups require vim 8.2+ or Neovim; K uses a preview window everywhere else.',
            f'if exists("b:did_{vim_filetype}_ftplugin") | finish | endif',
            f'let b:did_{vim_filetype}_ftplugin = 1',
            '',
            f'augroup bespokeasm_{vim_filetype}',
            '  autocmd! * <buffer>',
            'augroup END',
            '',
            f'function! s:ScanLabels_{vim_filetype}() abort',
            '  let l:globals = {}',
            '  let l:locals = {}',
            "  for l:lnum in range(1, line('$'))",
            '    let l:line = getline(l:lnum)',
            "    let l:line = substitute(l:line, ';.*$', '', '')",
            # A label starts a line, or follows an origin or zone directive: `.org $10 name:`.
            "    let l:m = matchlist(l:line, '\\c^\\s*\\%(\\.\\%(org\\|memzone\\|phase\\|dephase\\)\\>[^;:]*\\s\\)\\="
            f"\\({symbol_pattern}\\)\\s*:\\%(=\\)\\@!')",
            '    if !empty(l:m)',
            '      let l:globals[l:m[1]] = 1',
            '    endif',
            # Operand labels may be anywhere on a line, and are referred to by their plain name.
            '    let l:found = []',
            f"    call substitute(l:line, '@\\({symbol_pattern}\\)\\s*:', '\\=add(l:found, submatch(1))', 'g')",
            '    for l:name in l:found',
            '      let l:locals[l:name] = 1',
            '      let l:globals[l:name] = 1',
            '    endfor',
            '  endfor',
            f'  let b:bespokeasm_{vim_filetype}_globals = keys(l:globals)',
            f'  let b:bespokeasm_{vim_filetype}_locals = keys(l:locals)',
            'endfunction',
            '',
            f'function! s:ApplyLabelHighlight_{vim_filetype}() abort',
            f'  silent! syntax clear {vim_filetype}LabelUsage',
            f"  if !empty(get(b:, 'bespokeasm_{vim_filetype}_globals', []))",
            f"    let l:alt = join(map(copy(b:bespokeasm_{vim_filetype}_globals), 'escape(v:val, ''/\\.'')'), '\\|')",
            # Not after `@`: that is an operand label's definition, which the next rule handles.
            f"    execute 'syntax match {vim_filetype}LabelUsage /\\%(@\\)\\@<!\\<\\%(' . l:alt . '\\)\\>/ contained'",
            '  endif',
            f"  if !empty(get(b:, 'bespokeasm_{vim_filetype}_locals', []))",
            f"    let l:alt = join(map(copy(b:bespokeasm_{vim_filetype}_locals), 'escape(v:val, ''/\\.'')'), '\\|')",
            f"    execute 'syntax match {vim_filetype}LabelUsage /\\%(@\\)\\@<=\\<\\%(' . l:alt . '\\)\\>/ contained'",
            '  endif',
            'endfunction',
            '',
            f'function! s:RefreshLabels_{vim_filetype}() abort',
            f'  call s:ScanLabels_{vim_filetype}()',
            f'  call s:ApplyLabelHighlight_{vim_filetype}()',
            'endfunction',
            '',
            f'if !exists("g:bespokeasm_{vim_filetype}_max_scan_lines")',
            f'  let g:bespokeasm_{vim_filetype}_max_scan_lines = 10000',
            'endif',
            '',
            f'function! s:RefreshLabelsGuarded_{vim_filetype}() abort',
            f"  if line('$') > g:bespokeasm_{vim_filetype}_max_scan_lines | return | endif",
            f'  call s:RefreshLabels_{vim_filetype}()',
            'endfunction',
            '',
            '" Lower updatetime (for example, set updatetime=1000) for snappier semantic refreshes.',
            f'autocmd bespokeasm_{vim_filetype} BufReadPost <buffer> call s:RefreshLabelsGuarded_{vim_filetype}()',
            f'autocmd bespokeasm_{vim_filetype} BufWritePost <buffer> call s:RefreshLabelsGuarded_{vim_filetype}()',
            f'autocmd bespokeasm_{vim_filetype} CursorHold <buffer> call s:RefreshLabelsGuarded_{vim_filetype}()',
            f'autocmd bespokeasm_{vim_filetype} CursorHoldI <buffer> call s:RefreshLabelsGuarded_{vim_filetype}()',
            '',
            f'call s:RefreshLabelsGuarded_{vim_filetype}()',
            '',
            f'command! -buffer -nargs=1 BespokeAsmDocsShow{cmd_suffix} '
            f'call {vim_filetype}_docs#Show(<q-args>)',
            f'setlocal keywordprg=:BespokeAsmDocsShow{cmd_suffix}',
            '',
            f"if get(g:, 'bespokeasm_{vim_filetype}_auto_hover', 0)",
            f'  autocmd bespokeasm_{vim_filetype} CursorHold <buffer>'
            f" call {vim_filetype}_docs#PopupAtCursor(expand('<cword>'))",
            'endif',
            '',
        ]
        return '\n'.join(lines)

    def _collect_hover_docs(self) -> dict[str, str]:
        hover_docs = build_hover_docs(self.model, self.verbose)
        docs: dict[str, str] = {}

        for name, doc in hover_docs.get('instructions', {}).items():
            docs[name.lower()] = doc
        for name, doc in hover_docs.get('macros', {}).items():
            docs[name.lower()] = doc
        for name, doc in hover_docs.get('registers', {}).items():
            docs[name.lower()] = doc
        for name, doc in hover_docs.get('expression_functions', {}).items():
            docs[name.lower()] = doc

        directives = hover_docs.get('directives', {})
        for name, doc in directives.get('compiler', {}).items():
            docs[f'.{name.lower()}'] = doc
        for name, doc in directives.get('data_type', {}).items():
            docs[f'.{name.lower()}'] = doc
        for name, doc in directives.get('preprocessor', {}).items():
            docs[f'#{name.lower()}'] = doc
        for name, doc in directives.get('counter_coordinate', {}).items():
            docs[name.lower()] = doc

        predefined = hover_docs.get('predefined', {})
        for category in ('constants', 'data', 'memory_zones'):
            for name, doc in predefined.get(category, {}).items():
                docs[name.lower()] = doc

        # Looked up only on `#annotate` lines (see s:AnnotationKey), so they cannot collide.
        for namespace, namespace_docs in hover_docs.get('annotations', {}).items():
            docs[f'annotate:{namespace}'] = namespace_docs['doc']
            for argument, doc in namespace_docs['arguments'].items():
                docs[f'annotate:{namespace}:{argument}'] = doc

        return docs

    def _vim_string_escape(self, value: str) -> str:
        return value.replace('\\', '\\\\').replace('"', '\\"').replace('\n', '\\n').replace('\r', '\\r')

    def _build_docs_autoload_vim(self, vim_filetype: str) -> str:
        docs = self._collect_hover_docs()
        lines = [
            '" BespokeASM generated hover-equivalent documentation.',
            'let s:docs = {',
        ]
        for key in sorted(docs):
            escaped_key = self._vim_string_escape(key)
            escaped_doc = self._vim_string_escape(docs[key])
            lines.append(f'\\   "{escaped_key}": "{escaped_doc}",')
        lines.extend([
            '\\ }',
            '',
            '" On an #annotate line: the namespace, an argument name, or a value (its argument).',
            'function! s:AnnotationKey(word) abort',
            "  let l:line = getline('.')",
            '  " The namespace of a #verbatim line shows the namespace, as on an #annotate line.',
            "  let l:verbatim = matchstr(l:line, '^\\s*#verbatim\\s\\+\\zs\\h\\w*')",
            "  if l:verbatim !=# '' && a:word ==# l:verbatim && stridx(l:line[: col('.') - 1], ';') < 0",
            "    return has_key(s:docs, 'annotate:' . l:verbatim) ? 'annotate:' . l:verbatim : ''",
            '  endif',
            "  let l:namespace = matchstr(l:line, '^\\s*#annotate\\s\\+\\zs\\h\\w*')",
            "  if l:namespace ==# '' || stridx(l:line[: col('.') - 1], ';') >= 0",
            "    return ''",
            '  endif',
            '  if a:word ==# l:namespace',
            "    return has_key(s:docs, 'annotate:' . l:namespace) ? 'annotate:' . l:namespace : ''",
            '  endif',
            "  let l:key = 'annotate:' . l:namespace . ':' . a:word",
            '  if has_key(s:docs, l:key)',
            '    return l:key',
            '  endif',
            "  let l:argument = matchstr(l:line[: col('.') - 1], '\\h\\w*\\ze\\s*=\\s*\\h\\w*$')",
            "  let l:key = 'annotate:' . l:namespace . ':' . l:argument",
            "  return l:argument !=# '' && has_key(s:docs, l:key) ? l:key : ''",
            'endfunction',
            '',
            f'function! {vim_filetype}_docs#Show(word) abort',
            '  let l:annotation_key = s:AnnotationKey(a:word)',
            "  if l:annotation_key !=# ''",
            '    call s:OpenPreview(a:word, s:docs[l:annotation_key])',
            '    return',
            '  endif',
            '  let l:key = tolower(a:word)',
            '  if !has_key(s:docs, l:key)',
            "    if has_key(s:docs, '.' . l:key)",
            "      let l:key = '.' . l:key",
            "    elseif has_key(s:docs, '#' . l:key)",
            "      let l:key = '#' . l:key",
            '    else',
            "      echo 'No docs for ' . a:word",
            '      return',
            '    endif',
            '  endif',
            '  call s:OpenPreview(l:key, s:docs[l:key])',
            'endfunction',
            '',
            'function! s:OpenPreview(title, body) abort',
            "  let l:lines = split(a:body, '\\n')",
            '  silent! pedit __bespokeasm_docs__',
            '  wincmd P',
            '  setlocal buftype=nofile bufhidden=wipe noswapfile',
            '  setlocal filetype=markdown',
            '  silent %delete _',
            "  call setline(1, ['# ' . a:title, ''] + l:lines)",
            '  setlocal nomodifiable',
            '  wincmd p',
            'endfunction',
            '',
            f'function! {vim_filetype}_docs#PopupAtCursor(word) abort',
            '  let l:word = tolower(a:word)',
            '  let l:key = s:AnnotationKey(a:word)',
            "  if l:key ==# ''",
            '    let l:key = has_key(s:docs, l:word) ? l:word :',
            "          \\ (has_key(s:docs, '.' . l:word) ? '.' . l:word :",
            "          \\ (has_key(s:docs, '#' . l:word) ? '#' . l:word : ''))",
            '  endif',
            "  if l:key == '' | return | endif",
            "  let l:lines = ['# ' . l:key, ''] + split(s:docs[l:key], '\\n')",
            "  if has('popupwin')",
            "    call popup_atcursor(l:lines, {'border': [], 'padding': [0,1,0,1]})",
            "  elseif has('nvim') && exists('*nvim_open_win')",
            '    let l:buf = nvim_create_buf(v:false, v:true)',
            '    call nvim_buf_set_lines(l:buf, 0, -1, v:false, l:lines)',
            '    call nvim_open_win(l:buf, v:false, {',
            "          \\ 'relative': 'cursor', 'row': 1, 'col': 0,",
            "          \\ 'width': 60, 'height': len(l:lines),",
            "          \\ 'style': 'minimal', 'border': 'rounded'",
            '          \\ })',
            '  endif',
            'endfunction',
            '',
        ])
        return '\n'.join(lines)
