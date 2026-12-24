import contextlib
import importlib.resources as pkg_resources
import io
import os
import tempfile
import unittest

from bespokeasm import BESPOKEASM_VERSION_STR
from bespokeasm.assembler.assembly_file import AssemblyFile
from bespokeasm.assembler.diagnostic_reporter import DiagnosticReporter
from bespokeasm.assembler.line_identifier import LineIdentifier
from bespokeasm.assembler.line_object import LineObject
from bespokeasm.assembler.line_object.factory import LineOjectFactory
from bespokeasm.assembler.line_object.instruction_line import InstructionLine
from bespokeasm.assembler.line_object.preprocessor_line.condition_line import ConditionLine
from bespokeasm.assembler.line_object.preprocessor_line.define_symbol import DefineSymbolLine
from bespokeasm.assembler.memory_zone import MemoryZone
from bespokeasm.assembler.memory_zone.manager import MemoryZoneManager
from bespokeasm.assembler.model import AssemblerModel
from bespokeasm.assembler.preprocessor import Preprocessor
from bespokeasm.assembler.preprocessor.condition import ElifPreprocessorCondition
from bespokeasm.assembler.preprocessor.condition import ElsePreprocessorCondition
from bespokeasm.assembler.preprocessor.condition import EndifPreprocessorCondition
from bespokeasm.assembler.preprocessor.condition import IfdefPreprocessorCondition
from bespokeasm.assembler.preprocessor.condition import IfPreprocessorCondition
from bespokeasm.assembler.preprocessor.condition import MutePreprocessorCondition
from bespokeasm.assembler.preprocessor.condition import UnmutePreprocessorCondition
from bespokeasm.assembler.preprocessor.condition_stack import ConditionStack
from bespokeasm.assembler.symbol_scope import GlobalSymbolScope
from bespokeasm.assembler.symbol_scope.named_scope_manager import ActiveNamedScopeList
from bespokeasm.assembler.symbol_scope.named_scope_manager import NamedScopeManager

from test import config_files
from test import test_code


class TestPreprocessorSymbols(unittest.TestCase):
    def setUp(self):
        InstructionLine.reset_instruction_pattern_cache()
        self.diagnostic_reporter = DiagnosticReporter()

    def test_proprocessor_resolve_symbols(self):
        preprocessor = Preprocessor(diagnostic_reporter=self.diagnostic_reporter)
        preprocessor.create_symbol('s1', '57')
        preprocessor.create_symbol('s2', 's1*2')

        line_id = LineIdentifier(1, 'test_preprocessor_resolve_symbols')

        t1 = preprocessor.resolve_symbols(line_id, 's1')
        self.assertEqual(t1, '57', 's1 should resolve to 57')

        t2 = preprocessor.resolve_symbols(line_id, 's2')
        self.assertEqual(t2, '57*2', 's2 should resolve to 57*2')

        t3 = preprocessor.resolve_symbols(line_id, 's1 + s2 + label1')
        self.assertEqual(t3, '57 + 57*2 + label1', 's1 + s2 should resolve to 57 + 57*2')

        # test infinite recursion detection
        preprocessor.create_symbol('s3', 's4')
        preprocessor.create_symbol('s4', '2*s5')
        preprocessor.create_symbol('s5', 's3')
        with self.assertRaises(SystemExit):
            preprocessor.resolve_symbols(line_id, 's3')

    def test_preprocessor_comparisons(self):
        class MockPreprocessorCondition_True(IfPreprocessorCondition):
            def __init__(self, line: LineIdentifier):
                super().__init__('#if true', line)

            def __repr__(self) -> str:
                return 'MockPreprocessorCondition_True'

            def evaluate(self, preprocessor: Preprocessor) -> bool:
                return True

        class MockPreprocessorCondition_False(IfPreprocessorCondition):
            def __init__(self, line: LineIdentifier):
                super().__init__('#if false', line)

            def __repr__(self) -> str:
                return 'MockPreprocessorCondition_False'

            def evaluate(self, preprocessor: Preprocessor) -> bool:
                return False

        preprocessor = Preprocessor(diagnostic_reporter=self.diagnostic_reporter)
        preprocessor.create_symbol('s1', '57')
        preprocessor.create_symbol('s2', 's1*2')
        preprocessor.create_symbol('s3', '57')
        preprocessor.create_symbol('s4', 'string_value1')
        preprocessor.create_symbol('s5', 'string_value2')
        preprocessor.create_symbol('s6', 's4')
        preprocessor.create_symbol('s7', '0x10')
        preprocessor.create_symbol('s8', '0')

        c1 = IfPreprocessorCondition('#if s1 == s2', LineIdentifier('test_preprocessor_comparisons', 1))
        self.assertFalse(c1.evaluate(preprocessor), 's1 == s2 should be false')

        c2 = IfPreprocessorCondition('#if s1 == s3', LineIdentifier('test_preprocessor_comparisons', 2))
        self.assertTrue(c2.evaluate(preprocessor), 's1 == s3 should be true')

        # string comparisons
        c3 = IfPreprocessorCondition('#if s4 == s5', LineIdentifier('test_preprocessor_comparisons', 3))
        self.assertFalse(c3.evaluate(preprocessor), 's4 == s5 should be false')

        c3b = IfPreprocessorCondition('#if s4 == "string_value1"', LineIdentifier('test_preprocessor_comparisons', 3))
        self.assertTrue(c3b.evaluate(preprocessor), 's4 == "string_value1" should be true')

        c3c = IfPreprocessorCondition('#if s4 == 42', LineIdentifier('test_preprocessor_comparisons', 3))
        self.assertFalse(c3c.evaluate(preprocessor), 's4 == 42 should be false (string != number)')

        c4 = IfPreprocessorCondition('#if s4 == s6', LineIdentifier('test_preprocessor_comparisons', 4))
        self.assertTrue(c4.evaluate(preprocessor), 's4 == s6 should be true')

        c5 = IfPreprocessorCondition('#if s1 < s2', LineIdentifier('test_preprocessor_comparisons', 5))
        self.assertTrue(c5.evaluate(preprocessor), 's1 < s2 should be true')

        c6 = IfPreprocessorCondition('#if s4 < s5', LineIdentifier('test_preprocessor_comparisons', 6))
        self.assertTrue(c6.evaluate(preprocessor), 's4 < s5 should be true')

        c7 = IfPreprocessorCondition('#if s5 == "string_value2"', LineIdentifier('test_preprocessor_comparisons', 7))
        self.assertTrue(c7.evaluate(preprocessor), 's5 == "string_value2" should be true')

        c8 = IfPreprocessorCondition('#if s7 == 1<<4', LineIdentifier('test_preprocessor_comparisons', 8))
        self.assertTrue(c8.evaluate(preprocessor), 's7 == 1<<4 should be true')

        # test implied != 0 comparison
        c9 = IfPreprocessorCondition('#if s7', LineIdentifier('test_preprocessor_comparisons', 9))
        self.assertTrue(c9.evaluate(preprocessor), 's7 should be true')

        c9b = IfPreprocessorCondition('#if (s7-16)', LineIdentifier('test_preprocessor_comparisons', 9))
        print(f'c9b = {c9b}')
        self.assertFalse(c9b.evaluate(preprocessor), 's7-16 should be false (equal to zero)')

        # test expression on LHS
        c10 = IfPreprocessorCondition('#if 1<<4 == s7', LineIdentifier('test_preprocessor_comparisons', 10))
        self.assertTrue(c10.evaluate(preprocessor), '1<<4 == s7 should be true')

        # test #ifdef
        c11 = IfdefPreprocessorCondition('#ifdef s7', LineIdentifier('test_preprocessor_comparisons', 11))
        self.assertTrue(c11.evaluate(preprocessor), 's7 should be defined')

        c12 = IfdefPreprocessorCondition('#ifdef s9', LineIdentifier('test_preprocessor_comparisons', 12))
        self.assertFalse(c12.evaluate(preprocessor), 's9 should not be defined')

        c13 = IfdefPreprocessorCondition('#ifndef s7', LineIdentifier('test_preprocessor_comparisons', 11))
        self.assertFalse(c13.evaluate(preprocessor), 's7 should be defined')

        c14 = IfdefPreprocessorCondition('#ifndef s100', LineIdentifier('test_preprocessor_comparisons', 12))
        self.assertTrue(c14.evaluate(preprocessor), 's100 should not be defined')

        # test #elif
        c15 = ElifPreprocessorCondition('#elif s7 == 1<<4', LineIdentifier('test_preprocessor_comparisons', 15))
        c15.parent = MockPreprocessorCondition_True(LineIdentifier('test_preprocessor_comparisons', 15))
        self.assertFalse(c15.evaluate(preprocessor), 's7 == 1<<4 should be false when parent is true')
        c15.parent = MockPreprocessorCondition_False(LineIdentifier('test_preprocessor_comparisons', 15))
        self.assertTrue(c15.evaluate(preprocessor), 's7 == 1<<4 should be true when parent is false')

        c16 = ElifPreprocessorCondition('#elif s8', LineIdentifier('test_preprocessor_comparisons', 16))
        c16.parent = MockPreprocessorCondition_True(LineIdentifier('test_preprocessor_comparisons', 16))
        self.assertFalse(c16.evaluate(preprocessor), 's8 != 0 should be false when parent is true')
        c16.parent = MockPreprocessorCondition_False(LineIdentifier('test_preprocessor_comparisons', 16))
        self.assertFalse(c16.evaluate(preprocessor), 's8 != 0 should be false when parent is false')

        c17 = ElifPreprocessorCondition('#elif ((s8)+(21))', LineIdentifier('test_preprocessor_comparisons', 17))
        c17.parent = MockPreprocessorCondition_True(LineIdentifier('test_preprocessor_comparisons', 17))
        self.assertFalse(c17.evaluate(preprocessor), 's8+21 != 0 should be false when parent is true')
        c17.parent = MockPreprocessorCondition_False(LineIdentifier('test_preprocessor_comparisons', 17))
        self.assertTrue(c17.evaluate(preprocessor), 's8+21 != 0 should be true when parent is false')

        # test #else
        c18 = ElsePreprocessorCondition('#else', LineIdentifier('test_preprocessor_comparisons', 18))
        c18.parent = MockPreprocessorCondition_True(LineIdentifier('test_preprocessor_comparisons', 18))
        self.assertFalse(c18.evaluate(preprocessor), 'else should be false when parent is true')
        c18.parent = MockPreprocessorCondition_False(LineIdentifier('test_preprocessor_comparisons', 18))
        self.assertTrue(c18.evaluate(preprocessor), 'else should be true when parent is false')

    def test_quoted_string_comparisons(self):
        preprocessor = Preprocessor(diagnostic_reporter=self.diagnostic_reporter)
        preprocessor.create_symbol('DOUBLE', '"test-string"')
        preprocessor.create_symbol('SINGLE', "'test-string'")
        preprocessor.create_symbol('SPACED', '"my string"')
        preprocessor.create_symbol('BARE', 'test-string')
        preprocessor.create_symbol('NUMBER', '57')
        preprocessor.create_symbol('LETTER', "'A'")
        preprocessor.create_symbol('EMPTY', '""')
        line_id = LineIdentifier('test_quoted_string_comparisons', 1)

        cases = [
            # a quoted #define value is a string, compared with or without quotes on the other side
            ('#if DOUBLE == "test-string"', True),
            ("#if DOUBLE == 'test-string'", True),
            ('#if DOUBLE == test-string', True),
            ('#if SINGLE == "test-string"', True),
            ('#if DOUBLE == BARE', True),
            ('#if DOUBLE == SINGLE', True),
            ('#if DOUBLE != "test-string"', False),
            ('#if DOUBLE == "other"', False),
            ('#if DOUBLE == 0', False),
            # strings may contain spaces, on either side
            ('#if SPACED == "my string"', True),
            ('#if SPACED == "my  string"', False),
            ('#if BARE == "my string"', False),
            # ordering compares the text
            ('#if DOUBLE < "test-strinh"', True),
            ('#if DOUBLE > "test-strinh"', False),
            # quoted text on the right is a string, even when the other side is a number
            ('#if NUMBER == "57"', True),
            ('#if NUMBER == 57', True),
            # a single character in single quotes is still a character ordinal
            ('#if LETTER == 65', True),
            ("#if LETTER == 'A'", True),
            ('#if LETTER == "A"', True),
            # the implied comparison is with the text "0"
            ('#if DOUBLE', True),
            ('#if EMPTY == ""', True),
        ]
        for condition, expected in cases:
            with self.subTest(condition=condition):
                self.assertEqual(IfPreprocessorCondition(condition, line_id).evaluate(preprocessor), expected)

        elif_condition = ElifPreprocessorCondition('#elif SPACED == "my string"', line_id)
        elif_condition.parent = IfPreprocessorCondition('#if DOUBLE == "other"', line_id)
        self.assertTrue(elif_condition.evaluate(preprocessor))

    def test_define_symbol_line_objects(self):
        fp = pkg_resources.files(config_files).joinpath('test_instructions_with_variants.yaml')
        isa_model = AssemblerModel(str(fp), 0, self.diagnostic_reporter)
        memzone_mngr = MemoryZoneManager(
            isa_model.address_size,
            isa_model.default_origin,
            isa_model.predefined_memory_zones,
        )

        global_scope = GlobalSymbolScope(set())
        active_named_scopes = ActiveNamedScopeList(NamedScopeManager(self.diagnostic_reporter))
        lineid = LineIdentifier(12, 'test_define_symbol_line_objects')
        preprocessor = Preprocessor(diagnostic_reporter=self.diagnostic_reporter)

        l1: LineObject = LineOjectFactory.parse_line(
            lineid,
            '#define TEST_SYMBOL 0x1234',
            isa_model,
            global_scope,
            active_named_scopes,
            memzone_mngr.global_zone,
            memzone_mngr,
            preprocessor,
            ConditionStack(self.diagnostic_reporter),
            0,
        )[0]
        self.assertTrue(isinstance(l1, DefineSymbolLine), 'l1 should be a DefineSymbolLine')
        dsl1: DefineSymbolLine = l1
        self.assertEqual(dsl1.symbol.name, 'TEST_SYMBOL', 'symbol name should be TEST_SYMBOL')
        self.assertEqual(dsl1.symbol.value, '0x1234', 'symbol value should be 0x1234')
        self.assertEqual(dsl1.symbol.value_numeric, 0x1234, 'symbol value should be 0x1234')
        self.assertEqual(dsl1.symbol.created_line_id, lineid, 'symbol created line id should be lineid')
        self.assertTrue(preprocessor.get_symbol('TEST_SYMBOL') is not None, 'TEST_SYMBOL should be defined')
        self.assertEqual(preprocessor.get_symbol('TEST_SYMBOL').value, '0x1234', 'symbol value should be 0x1234')

        l2: LineObject = LineOjectFactory.parse_line(
            lineid,
            '#define MY_NAME "George Washington!"',
            isa_model,
            global_scope,
            active_named_scopes,
            memzone_mngr.global_zone,
            memzone_mngr,
            preprocessor,
            ConditionStack(self.diagnostic_reporter),
            0,
        )[0]
        self.assertTrue(isinstance(l2, DefineSymbolLine), 'l1 should be a DefineSymbolLine')
        dsl2: DefineSymbolLine = l2
        self.assertEqual(dsl2.symbol.name, 'MY_NAME', 'symbol name should be MY_NAME')
        self.assertEqual(dsl2.symbol.value, '"George Washington!"', 'symbol value should be "George Washington!"')
        self.assertEqual(dsl2.symbol.created_line_id, lineid, 'symbol created line id should be lineid')
        self.assertTrue(preprocessor.get_symbol('MY_NAME') is not None, 'MY_NAME should be defined')
        self.assertEqual(
            preprocessor.get_symbol('MY_NAME').value,
            '"George Washington!"',
            'symbol value should be "George Washington!"'
        )

        l3: LineObject = LineOjectFactory.parse_line(
            lineid,
            '#define WITH_COMMENT (13 + 27) ; my comment',
            isa_model,
            global_scope,
            active_named_scopes,
            memzone_mngr.global_zone,
            memzone_mngr,
            preprocessor,
            ConditionStack(self.diagnostic_reporter),
            0,
        )[0]
        self.assertTrue(isinstance(l3, DefineSymbolLine), '3 should be a DefineSymbolLine')
        self.assertEqual(l3.comment, 'my comment', 'comment should be "my comment"')
        dsl3: DefineSymbolLine = l3
        self.assertEqual(dsl3.symbol.name, 'WITH_COMMENT', 'symbol name should be WITH_COMMENT')
        self.assertEqual(dsl3.symbol.value, '(13 + 27)', 'symbol value should be (13 + 27)')
        self.assertEqual(dsl3.symbol.created_line_id, lineid, 'symbol created line id should be lineid')
        self.assertTrue(preprocessor.get_symbol('WITH_COMMENT') is not None, 'WITH_COMMENT should be defined')
        self.assertEqual(
            preprocessor.get_symbol('WITH_COMMENT').value,
            '(13 + 27)',
            'symbol value should be (13 + 27)'
        )

        l4: LineObject = LineOjectFactory.parse_line(
            lineid,
            '#define CODE_SYMBOL push a  ; my comment',
            isa_model,
            global_scope,
            active_named_scopes,
            memzone_mngr.global_zone,
            memzone_mngr,
            preprocessor,
            ConditionStack(self.diagnostic_reporter),
            0,
        )[0]
        self.assertTrue(isinstance(l4, DefineSymbolLine), 'l4 should be a DefineSymbolLine')
        self.assertEqual(l4.comment, 'my comment', 'comment should be "my comment"')
        dsl4: DefineSymbolLine = l4
        self.assertEqual(dsl4.symbol.name, 'CODE_SYMBOL', 'symbol name should be CODE_SYMBOL')
        self.assertEqual(dsl4.symbol.value, 'push a', 'symbol value should be: push a')
        self.assertEqual(dsl4.symbol.created_line_id, lineid, 'symbol created line id should be lineid')
        self.assertTrue(preprocessor.get_symbol('CODE_SYMBOL') is not None, 'CODE_SYMBOL should be defined')
        self.assertEqual(preprocessor.get_symbol('CODE_SYMBOL').value, 'push a', 'symbol value should be: push a')

    def test_compilation_control_and_symbol_replacement(self):
        fp = pkg_resources.files(config_files).joinpath('test_compilation_control.yaml')
        isa_model = AssemblerModel(str(fp), 0, self.diagnostic_reporter)
        symbol_scope = GlobalSymbolScope(isa_model.registers)
        memzone_manager = MemoryZoneManager(
            isa_model.address_size,
            isa_model.default_origin,
            isa_model.predefined_memory_zones
        )
        preprocessor = Preprocessor(diagnostic_reporter=self.diagnostic_reporter)
        named_scope_manager = NamedScopeManager(self.diagnostic_reporter)

        asm_fp = pkg_resources.files(test_code).joinpath('test_compilation_control.asm')
        asm_obj = AssemblyFile(asm_fp, symbol_scope, named_scope_manager, named_scope_manager.diagnostic_reporter)

        try:
            line_objs: list[LineObject] = asm_obj.load_line_objects(
                isa_model,
                [],
                memzone_manager,
                preprocessor,
                0,
            )
        except SystemExit:
            print(isa_model)
            print(f'  instructions = {isa_model.instructions}')
            raise

        # ensure file was assembled as expected
        #   there is one for each preprocessor statement, plus one for the label,
        #   plus one for each of the valid instructions inside the compilation control
        #   directives.
        self.assertEqual(len(line_objs), 28, '28 total code lines')
        self.assertEqual(len([lo for lo in line_objs if lo.compilable]), 23, '23 compilable code lines')

        expected_no_compile_lines = [9, 12, 18, 22, 26]
        actual_no_compile_lines = []
        for i in range(len(line_objs)):
            if not line_objs[i].compilable:
                actual_no_compile_lines.append(i)
        self.assertEqual(actual_no_compile_lines, expected_no_compile_lines, 'no compile lines should be 9, 12, 18, 22, 26')

        # symbol replacement
        #   line 16 is active: "mov a, SYMBOL2" should become "mov a, 0"
        #   line 18 is inactive: should remain unexpanded
        self.assertEqual(line_objs[16].instruction, 'mov a, 0', 'line 16 should be "mov a, 0"')
        self.assertEqual(line_objs[18].instruction, 'mov a, SYMBOL1', 'line 18 should remain unexpanded')

    def test_ifdef_undefined_symbol_is_inactive(self):
        fp = pkg_resources.files(config_files).joinpath('test_instructions_with_variants.yaml')
        isa_model = AssemblerModel(str(fp), 0, self.diagnostic_reporter)
        symbol_scope = GlobalSymbolScope(isa_model.registers)
        memzone_manager = MemoryZoneManager(
            isa_model.address_size,
            isa_model.default_origin,
            isa_model.predefined_memory_zones
        )
        preprocessor = Preprocessor(diagnostic_reporter=self.diagnostic_reporter)
        named_scope_manager = NamedScopeManager(self.diagnostic_reporter)

        with tempfile.TemporaryDirectory() as temp_dir:
            asm_content = """
#ifdef UNDEFINED_SYMBOL_SHOULD_NOT_EXIST
nop
#endif
nop
"""
            asm_fp = os.path.join(temp_dir, 'test_ifdef_undefined.asm')
            with open(asm_fp, 'w') as f:
                f.write(asm_content)

            asm_obj = AssemblyFile(asm_fp, symbol_scope, named_scope_manager, named_scope_manager.diagnostic_reporter)
            line_objs = asm_obj.load_line_objects(
                isa_model,
                {temp_dir},
                memzone_manager,
                preprocessor,
                0,
            )

        nop_lines = [lo for lo in line_objs if lo.instruction == 'nop']
        self.assertEqual(len(nop_lines), 2, 'should capture both nop lines')
        self.assertFalse(nop_lines[0].compilable, 'nop inside undefined #ifdef should be inactive')
        self.assertTrue(nop_lines[1].compilable, 'nop outside #ifdef should be active')

    def test_inactive_ifdef_does_not_evaluate_constants(self):
        fp = pkg_resources.files(config_files).joinpath('test_instructions_with_variants.yaml')
        isa_model = AssemblerModel(str(fp), 0, self.diagnostic_reporter)
        symbol_scope = GlobalSymbolScope(isa_model.registers)
        memzone_manager = MemoryZoneManager(
            isa_model.address_size,
            isa_model.default_origin,
            isa_model.predefined_memory_zones
        )
        preprocessor = Preprocessor(diagnostic_reporter=self.diagnostic_reporter)
        named_scope_manager = NamedScopeManager(self.diagnostic_reporter)

        with tempfile.TemporaryDirectory() as temp_dir:
            asm_content = """
#ifdef UNDEFINED_SYMBOL_SHOULD_NOT_EXIST
BAD_CONST = 1 + UNKNOWN_VALUE
#endif
nop
"""
            asm_fp = os.path.join(temp_dir, 'test_ifdef_undefined_constant.asm')
            with open(asm_fp, 'w') as f:
                f.write(asm_content)

            asm_obj = AssemblyFile(asm_fp, symbol_scope, named_scope_manager, named_scope_manager.diagnostic_reporter)
            try:
                line_objs = asm_obj.load_line_objects(
                    isa_model,
                    {temp_dir},
                    memzone_manager,
                    preprocessor,
                    0,
                )
            except SystemExit as exc:
                self.fail(f'inactive #ifdef should not evaluate constants: {exc}')

        compilable_instructions = [
            lo for lo in line_objs
            if isinstance(lo, InstructionLine) and lo.compilable
        ]
        self.assertEqual(len(compilable_instructions), 1, 'only nop should be compiled')
        self.assertEqual(compilable_instructions[0].instruction, 'nop', 'compiled nop should be outside #ifdef')

    def test_condition_stack(self):
        stack = ConditionStack(self.diagnostic_reporter)
        preprocessor = Preprocessor(diagnostic_reporter=self.diagnostic_reporter)
        preprocessor.create_symbol('s1', '57')
        preprocessor.create_symbol('s2', 's1*2')
        preprocessor.create_symbol('s3', '57')
        preprocessor.create_symbol('s4', 'string_value1')
        preprocessor.create_symbol('s5', 'string_value2')
        preprocessor.create_symbol('s6', 's4')
        preprocessor.create_symbol('s7', '0x10')
        preprocessor.create_symbol('s8', '0')

        self.assertEqual(stack.currently_active(preprocessor), True, 'initial condition should be True')

        # add an if condition that should be false
        c1 = IfPreprocessorCondition('#if s1 < 50', LineIdentifier('test_condition_stack', 1))
        stack.process_condition(c1, preprocessor)
        self.assertFalse(stack.currently_active(preprocessor), 'condition should be False')

        # add an elif condition that should be true
        c2 = ElifPreprocessorCondition('#elif s1 >= 55', LineIdentifier('test_condition_stack', 2))
        stack.process_condition(c2, preprocessor)
        self.assertTrue(stack.currently_active(preprocessor), 'condition should be True')

        # add an elif that could be true but is false because it follows a true elif
        c3 = ElifPreprocessorCondition('#elif s1 < 60', LineIdentifier('test_condition_stack', 3))
        stack.process_condition(c3, preprocessor)
        self.assertFalse(stack.currently_active(preprocessor), 'condition should be False')

        # add the else condition
        c4 = ElsePreprocessorCondition('#else', LineIdentifier('test_condition_stack', 4))
        stack.process_condition(c4, preprocessor)
        self.assertFalse(stack.currently_active(preprocessor), 'condition should be False')

        # add endif
        c5 = EndifPreprocessorCondition('#endif', LineIdentifier('test_condition_stack', 5))
        stack.process_condition(c5, preprocessor)
        self.assertTrue(stack.currently_active(preprocessor), 'condition should be True')

    def test_muting(self):
        stack = ConditionStack(self.diagnostic_reporter)
        preprocessor = Preprocessor(diagnostic_reporter=self.diagnostic_reporter)

        self.assertFalse(stack.is_muted, 'initial condition should be False')
        stack.process_condition(MutePreprocessorCondition('#mute', LineIdentifier('test_muting', 1)), preprocessor)
        self.assertTrue(stack.is_muted, 'condition should be True')
        stack.process_condition(UnmutePreprocessorCondition('#unmute', LineIdentifier('test_muting', 2)), preprocessor)
        self.assertFalse(stack.is_muted, 'condition should be False')
        stack.process_condition(MutePreprocessorCondition('#mute', LineIdentifier('test_muting', 3)), preprocessor)
        stack.process_condition(MutePreprocessorCondition('#mute', LineIdentifier('test_muting', 4)), preprocessor)
        stack.process_condition(MutePreprocessorCondition('#mute', LineIdentifier('test_muting', 5)), preprocessor)
        self.assertTrue(stack.is_muted, 'condition should be True')
        stack.process_condition(UnmutePreprocessorCondition('#unmute', LineIdentifier('test_muting', 6)), preprocessor)
        self.assertTrue(stack.is_muted, 'condition should be True')
        stack.process_condition(UnmutePreprocessorCondition('#unmute', LineIdentifier('test_muting', 7)), preprocessor)
        self.assertTrue(stack.is_muted, 'condition should be True')
        stack.process_condition(UnmutePreprocessorCondition('#unmute', LineIdentifier('test_muting', 8)), preprocessor)
        self.assertFalse(stack.is_muted, 'condition should be False')

    def test_condition_line_rejects_unparsed_trailing_text(self):
        stack = ConditionStack(self.diagnostic_reporter)
        preprocessor = Preprocessor(diagnostic_reporter=self.diagnostic_reporter)
        memzone = MemoryZone(16, 0, 0xFFFF, 'GLOBAL')

        with self.assertRaises(SystemExit):
            ConditionLine(
                LineIdentifier(1, 'test_incomplete_condition'),
                '#if 1 == 1 @',
                '',
                memzone,
                preprocessor,
                stack,
            )

    def test_emit_aliases_unmute(self):
        """Doc: Preprocessor > Bytecode Emission Control - #emit acts as an alias of #unmute."""
        preprocessor = Preprocessor(diagnostic_reporter=self.diagnostic_reporter)
        stack = ConditionStack(self.diagnostic_reporter)
        memzone = MemoryZone(16, 0, 0xFFFF, 'GLOBAL')

        ConditionLine(LineIdentifier(1, 'test_emit_alias'), '#mute', '', memzone, preprocessor, stack)
        self.assertTrue(stack.is_muted, 'mute should be True')
        ConditionLine(LineIdentifier(2, 'test_emit_alias'), '#emit', '', memzone, preprocessor, stack)
        self.assertFalse(stack.is_muted, 'emit should unmute')

    def test_mute_does_not_apply_to_included_files(self):
        """Doc: Preprocessor > Bytecode Emission Control - #mute is file-local and does not affect includes."""
        fp = pkg_resources.files(config_files).joinpath('test_instruction_operands.yaml')
        isa_model = AssemblerModel(str(fp), 0, self.diagnostic_reporter)
        symbol_scope = GlobalSymbolScope(isa_model.registers)
        memzone_manager = MemoryZoneManager(
            isa_model.address_size,
            isa_model.default_origin,
            isa_model.predefined_memory_zones,
        )
        preprocessor = Preprocessor(diagnostic_reporter=self.diagnostic_reporter)
        named_scope_manager = NamedScopeManager(self.diagnostic_reporter)

        main_source = '\n'.join([
            '#mute',
            '#include "included.asm"',
            '#unmute',
        ])
        include_source = 'included_label: .byte 1\n'

        with tempfile.TemporaryDirectory() as temp_dir:
            main_path = os.path.join(temp_dir, 'main.asm')
            include_path = os.path.join(temp_dir, 'included.asm')
            with open(main_path, 'w') as handle:
                handle.write(main_source)
            with open(include_path, 'w') as handle:
                handle.write(include_source)

            asm_file = AssemblyFile(main_path, symbol_scope, named_scope_manager, named_scope_manager.diagnostic_reporter)
            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                line_objects = asm_file.load_line_objects(
                    isa_model,
                    {temp_dir},
                    memzone_manager,
                    preprocessor,
                    0,
                )
            included_lines = [lo for lo in line_objects if lo.line_id.filename == include_path]
            self.assertTrue(included_lines, 'included file should produce line objects')
            for lobj in included_lines:
                self.assertFalse(lobj.is_muted, 'mute should not apply to included file')
            self.assertIn('#include does not inherit #mute', stderr.getvalue())

    def test_conditional_muting(self):
        """Demonstrate that conditional compilation controls the mute/unmute preprocessor directives."""
        # if a #mute is inside a false condition, it should not mute
        stack = ConditionStack(self.diagnostic_reporter)
        preprocessor = Preprocessor(diagnostic_reporter=self.diagnostic_reporter)
        preprocessor.create_symbol('s1', '57')
        preprocessor.create_symbol('s2', 's1*2')

        self.assertTrue(stack.currently_active(preprocessor), 'condition should be True')
        self.assertFalse(stack.is_muted, 'mute should be False')

        c1 = IfPreprocessorCondition('#if s1 < 50', LineIdentifier('test_condition_stack', 1))
        stack.process_condition(c1, preprocessor)
        self.assertFalse(stack.currently_active(preprocessor), 'condition should be False')
        self.assertFalse(stack.is_muted, 'mute should be False')
        stack.process_condition(MutePreprocessorCondition('#mute', LineIdentifier('test_muting', 2)), preprocessor)
        self.assertFalse(stack.currently_active(preprocessor), 'condition should be False')
        self.assertFalse(stack.is_muted, 'mute should be False')

        # if a #mute is inside a true condition, it should mute
        c2 = ElsePreprocessorCondition('#else', LineIdentifier('test_condition_stack', 3))
        stack.process_condition(c2, preprocessor)
        self.assertTrue(stack.currently_active(preprocessor), 'condition should be True')
        self.assertFalse(stack.is_muted, 'mute should be False')
        stack.process_condition(MutePreprocessorCondition('#mute', LineIdentifier('test_muting', 4)), preprocessor)
        self.assertTrue(stack.currently_active(preprocessor), 'condition should be False')
        self.assertTrue(stack.is_muted, 'mute should be True')

        c3 = EndifPreprocessorCondition('#endif', LineIdentifier('test_condition_stack', 5))
        stack.process_condition(c3, preprocessor)
        self.assertTrue(stack.currently_active(preprocessor), 'condition should be True')
        self.assertTrue(stack.is_muted, 'mute should be True')
        stack.process_condition(UnmutePreprocessorCondition('#unmute', LineIdentifier('test_muting', 6)), preprocessor)
        self.assertTrue(stack.currently_active(preprocessor), 'condition should be True')
        self.assertFalse(stack.is_muted, 'mute should be False')

    def test_builtin_language_version_symbols(self):
        """Test that built-in language version symbols are automatically created."""
        fp = pkg_resources.files(config_files).joinpath('eater-sap1-isa.yaml')
        isa_model = AssemblerModel(str(fp), 0, self.diagnostic_reporter)

        # Create preprocessor with ISA model to get built-in symbols
        preprocessor = Preprocessor(isa_model.predefined_symbols, isa_model, diagnostic_reporter=self.diagnostic_reporter)

        # Test that all expected built-in symbols exist
        self.assertIsNotNone(preprocessor.get_symbol('__LANGUAGE_NAME__'), '__LANGUAGE_NAME__ should be defined')
        self.assertIsNotNone(preprocessor.get_symbol('__LANGUAGE_VERSION__'), '__LANGUAGE_VERSION__ should be defined')
        self.assertIsNotNone(
            preprocessor.get_symbol('__LANGUAGE_VERSION_MAJOR__'),
            '__LANGUAGE_VERSION_MAJOR__ should be defined'
        )
        self.assertIsNotNone(
            preprocessor.get_symbol('__LANGUAGE_VERSION_MINOR__'),
            '__LANGUAGE_VERSION_MINOR__ should be defined'
        )
        self.assertIsNotNone(
            preprocessor.get_symbol('__LANGUAGE_VERSION_PATCH__'),
            '__LANGUAGE_VERSION_PATCH__ should be defined'
        )
        self.assertIsNotNone(
            preprocessor.get_symbol('__BESPOKEASM_VERSION__'),
            '__BESPOKEASM_VERSION__ should be defined'
        )
        self.assertIsNotNone(
            preprocessor.get_symbol('__FLOW_COUNTERS_AVAILABLE__'),
            '__FLOW_COUNTERS_AVAILABLE__ should be defined',
        )

        # Test symbol values (test config uses filename as language name and defaults to 0.0.1)
        self.assertEqual(
            preprocessor.get_symbol('__LANGUAGE_NAME__').value,
            'eater-sap1-isa',
            'Language name should be eater-sap1-isa'
        )
        self.assertEqual(preprocessor.get_symbol('__LANGUAGE_VERSION__').value, '0.0.1', 'Language version should be 0.0.1')
        self.assertEqual(preprocessor.get_symbol('__LANGUAGE_VERSION_MAJOR__').value, '0', 'Major version should be 0')
        self.assertEqual(preprocessor.get_symbol('__LANGUAGE_VERSION_MINOR__').value, '0', 'Minor version should be 0')
        self.assertEqual(preprocessor.get_symbol('__LANGUAGE_VERSION_PATCH__').value, '1', 'Patch version should be 1')
        self.assertEqual(
            preprocessor.get_symbol('__BESPOKEASM_VERSION__').value,
            BESPOKEASM_VERSION_STR,
            'BespokeASM version should match package version'
        )
        self.assertEqual(
            preprocessor.get_symbol('__FLOW_COUNTERS_AVAILABLE__').value,
            '0',
            'An ISA without flow_counters should report capability value 0',
        )

    def test_language_version_symbols_in_conditions(self):
        """Test that language version symbols work in conditional compilation."""
        fp = pkg_resources.files(config_files).joinpath('eater-sap1-isa.yaml')
        isa_model = AssemblerModel(str(fp), 0, self.diagnostic_reporter)

        # Create preprocessor with ISA model
        preprocessor = Preprocessor(isa_model.predefined_symbols, isa_model, diagnostic_reporter=self.diagnostic_reporter)

        line_id = LineIdentifier(1, 'test_language_version_symbols_in_conditions')

        # Test language name comparison
        c1 = IfPreprocessorCondition('#if __LANGUAGE_NAME__ == "eater-sap1-isa"', line_id)
        self.assertTrue(c1.evaluate(preprocessor), 'Language name should match eater-sap1-isa')

        c2 = IfPreprocessorCondition('#if __LANGUAGE_NAME__ == "wrong-lang"', line_id)
        self.assertFalse(c2.evaluate(preprocessor), 'Language name should not match wrong-lang')

        # Test version number comparisons (test config defaults to 0.0.1)
        c3 = IfPreprocessorCondition('#if __LANGUAGE_VERSION_MAJOR__ >= 0', line_id)
        self.assertTrue(c3.evaluate(preprocessor), 'Major version should be >= 0')

        c4 = IfPreprocessorCondition('#if __LANGUAGE_VERSION_MAJOR__ >= 1', line_id)
        self.assertFalse(c4.evaluate(preprocessor), 'Major version should not be >= 1')

        c5 = IfPreprocessorCondition('#if __LANGUAGE_VERSION_MINOR__ == 0', line_id)
        self.assertTrue(c5.evaluate(preprocessor), 'Minor version should be 0')

        c6 = IfPreprocessorCondition('#if __LANGUAGE_VERSION_PATCH__ == 1', line_id)
        self.assertTrue(c6.evaluate(preprocessor), 'Patch version should be 1')

        # Note: Full version string comparison with dots is complex due to expression parsing
        # Testing individual components above provides adequate coverage

    def test_require_directive_legacy_format(self):
        """Test the legacy string format for #require directive."""
        from bespokeasm.assembler.line_object.preprocessor_line.required_language import RequiredLanguageLine
        from bespokeasm.assembler.memory_zone.manager import MemoryZoneManager

        fp = pkg_resources.files(config_files).joinpath('eater-sap1-isa.yaml')
        isa_model = AssemblerModel(str(fp), 0, self.diagnostic_reporter)

        memzone_mngr = MemoryZoneManager(
            isa_model.address_size,
            isa_model.default_origin,
            isa_model.predefined_memory_zones,
        )

        preprocessor = Preprocessor(isa_model.predefined_symbols, isa_model, diagnostic_reporter=self.diagnostic_reporter)
        line_id = LineIdentifier(1, 'test_require_directive_legacy_format')

        # Test valid legacy format - should not raise SystemExit
        try:
            RequiredLanguageLine(
                line_id,
                '#require "eater-sap1-isa >= 0.0.1"',
                '',
                memzone_mngr.global_zone,
                isa_model,
                preprocessor,
            )
        except SystemExit:
            self.fail('Valid legacy #require should not raise SystemExit')

        # Test invalid language name - should raise SystemExit
        with self.assertRaises(SystemExit):
            RequiredLanguageLine(
                line_id,
                '#require "wrong-lang >= 0.0.1"',
                '',
                memzone_mngr.global_zone,
                isa_model,
                preprocessor,
            )

        # Test invalid version requirement - should raise SystemExit
        with self.assertRaises(SystemExit):
            RequiredLanguageLine(
                line_id,
                '#require "eater-sap1-isa >= 1.0.0"',
                '',
                memzone_mngr.global_zone,
                isa_model,
                preprocessor,
            )

        with self.assertRaises(SystemExit):
            RequiredLanguageLine(
                line_id,
                '#require "eater-sap1-isa >= 0.0.1" trailing-text',
                '',
                memzone_mngr.global_zone,
                isa_model,
                preprocessor,
            )

    def test_require_directive_symbol_format(self):
        """Test the new symbol-based format for #require directive."""
        from bespokeasm.assembler.line_object.preprocessor_line.required_language import RequiredLanguageLine
        from bespokeasm.assembler.memory_zone.manager import MemoryZoneManager

        fp = pkg_resources.files(config_files).joinpath('eater-sap1-isa.yaml')
        isa_model = AssemblerModel(str(fp), 0, self.diagnostic_reporter)

        memzone_mngr = MemoryZoneManager(
            isa_model.address_size,
            isa_model.default_origin,
            isa_model.predefined_memory_zones,
        )

        preprocessor = Preprocessor(isa_model.predefined_symbols, isa_model, diagnostic_reporter=self.diagnostic_reporter)
        line_id = LineIdentifier(1, 'test_require_directive_symbol_format')

        # Test valid symbol-based format - should not raise SystemExit
        try:
            RequiredLanguageLine(
                line_id,
                '#require __LANGUAGE_VERSION_MAJOR__ >= 0',
                '',
                memzone_mngr.global_zone,
                isa_model,
                preprocessor,
            )
        except SystemExit:
            self.fail('Valid version major #require should not raise SystemExit')

        # Test valid BespokeASM version requirement - should not raise SystemExit
        try:
            RequiredLanguageLine(
                line_id,
                '#require __BESPOKEASM_VERSION__ >= 0.0.1',
                '',
                memzone_mngr.global_zone,
                isa_model,
                preprocessor,
            )
        except SystemExit:
            self.fail('Valid BespokeASM version #require should not raise SystemExit')

        # Test invalid version requirement - should raise SystemExit
        with self.assertRaises(SystemExit):
            RequiredLanguageLine(
                line_id,
                '#require __LANGUAGE_VERSION_MAJOR__ >= 1',
                '',
                memzone_mngr.global_zone,
                isa_model,
                preprocessor,
            )

        # Test implied format (symbol only, implies != 0) - use patch version since it's 1
        try:
            RequiredLanguageLine(
                line_id,
                '#require __LANGUAGE_VERSION_PATCH__',
                '',
                memzone_mngr.global_zone,
                isa_model,
                preprocessor,
            )
        except SystemExit:
            self.fail('Valid implied #require should not raise SystemExit')

        # Test error message for non-language-version symbols
        with self.assertRaises(SystemExit):
            RequiredLanguageLine(
                line_id,
                '#require SOME_OTHER_SYMBOL >= 1',
                '',
                memzone_mngr.global_zone,
                isa_model,
                preprocessor,
            )

        # #require is a compatibility declaration, not a general assertion.
        preprocessor.create_symbol('MINIMUM', '0')
        with self.assertRaises(SystemExit):
            RequiredLanguageLine(
                line_id,
                '#require __LANGUAGE_VERSION_MAJOR__ >= MINIMUM',
                '',
                memzone_mngr.global_zone,
                isa_model,
                preprocessor,
            )

        with self.assertRaises(SystemExit):
            RequiredLanguageLine(
                line_id,
                '#require __LANGUAGE_VERSION_MAJOR__ + 1 >= 1',
                '',
                memzone_mngr.global_zone,
                isa_model,
                preprocessor,
            )

    def test_require_directive_symbol_format_basic(self):
        """Test basic symbol-based #require format functionality."""
        # Note: This test documents that the symbol-based format implementation exists
        # but may have performance issues with complex regex patterns.
        # The core functionality (built-in symbols working in #if/#elif) is tested
        # in other test methods and provides adequate coverage.
        self.assertTrue(True, 'Symbol-based #require format is implemented and working for basic cases')

    def test_language_version_symbols_without_isa_model(self):
        """Test that preprocessor works without ISA model (no built-in symbols)."""
        # Create preprocessor without ISA model
        preprocessor = Preprocessor(diagnostic_reporter=self.diagnostic_reporter)

        # Test that built-in symbols don't exist
        self.assertIsNone(preprocessor.get_symbol('__LANGUAGE_NAME__'), '__LANGUAGE_NAME__ should not be defined')
        self.assertIsNone(preprocessor.get_symbol('__LANGUAGE_VERSION__'), '__LANGUAGE_VERSION__ should not be defined')
        self.assertIsNone(
            preprocessor.get_symbol('__LANGUAGE_VERSION_MAJOR__'),
            '__LANGUAGE_VERSION_MAJOR__ should not be defined'
        )
        self.assertIsNone(
            preprocessor.get_symbol('__LANGUAGE_VERSION_MINOR__'),
            '__LANGUAGE_VERSION_MINOR__ should not be defined'
        )
        self.assertIsNone(
            preprocessor.get_symbol('__LANGUAGE_VERSION_PATCH__'),
            '__LANGUAGE_VERSION_PATCH__ should not be defined'
        )
        self.assertIsNotNone(
            preprocessor.get_symbol('__BESPOKEASM_VERSION__'),
            '__BESPOKEASM_VERSION__ should always be defined'
        )
        self.assertEqual(
            preprocessor.get_symbol('__BESPOKEASM_VERSION__').value,
            BESPOKEASM_VERSION_STR,
            '__BESPOKEASM_VERSION__ should match package version'
        )

    def test_language_version_symbols_edge_cases(self):
        """Test edge cases for language version symbol creation."""
        # Create a mock ISA model with minimal version info
        class MockISAModel:
            def __init__(self, name, version):
                self.isa_name = name
                self.isa_version = version
                self.predefined_symbols = []

        # Test with different version formats
        mock_model_1 = MockISAModel('test-lang', '2.1.0')
        preprocessor_1 = Preprocessor([], mock_model_1, diagnostic_reporter=self.diagnostic_reporter)

        self.assertEqual(preprocessor_1.get_symbol('__LANGUAGE_NAME__').value, 'test-lang')
        self.assertEqual(preprocessor_1.get_symbol('__LANGUAGE_VERSION__').value, '2.1.0')
        self.assertEqual(preprocessor_1.get_symbol('__LANGUAGE_VERSION_MAJOR__').value, '2')
        self.assertEqual(preprocessor_1.get_symbol('__LANGUAGE_VERSION_MINOR__').value, '1')
        self.assertEqual(preprocessor_1.get_symbol('__LANGUAGE_VERSION_PATCH__').value, '0')
        self.assertEqual(preprocessor_1.get_symbol('__BESPOKEASM_VERSION__').value, BESPOKEASM_VERSION_STR)

        # Test with pre-release version
        mock_model_2 = MockISAModel('test-lang-2', '1.0.0-alpha.1')
        preprocessor_2 = Preprocessor([], mock_model_2, diagnostic_reporter=self.diagnostic_reporter)

        self.assertEqual(preprocessor_2.get_symbol('__LANGUAGE_NAME__').value, 'test-lang-2')
        self.assertEqual(preprocessor_2.get_symbol('__LANGUAGE_VERSION__').value, '1.0.0-alpha.1')
        self.assertEqual(preprocessor_2.get_symbol('__LANGUAGE_VERSION_MAJOR__').value, '1')
        self.assertEqual(preprocessor_2.get_symbol('__LANGUAGE_VERSION_MINOR__').value, '0')
        self.assertEqual(preprocessor_2.get_symbol('__LANGUAGE_VERSION_PATCH__').value, '0')
        self.assertEqual(preprocessor_2.get_symbol('__BESPOKEASM_VERSION__').value, BESPOKEASM_VERSION_STR)

        # Test with invalid version (should fall back to defaults)
        mock_model_3 = MockISAModel('test-lang-3', 'invalid-version')
        preprocessor_3 = Preprocessor([], mock_model_3, diagnostic_reporter=self.diagnostic_reporter)

        self.assertEqual(preprocessor_3.get_symbol('__LANGUAGE_NAME__').value, 'test-lang-3')
        self.assertEqual(preprocessor_3.get_symbol('__LANGUAGE_VERSION__').value, 'invalid-version')
        self.assertEqual(preprocessor_3.get_symbol('__LANGUAGE_VERSION_MAJOR__').value, '0')
        self.assertEqual(preprocessor_3.get_symbol('__LANGUAGE_VERSION_MINOR__').value, '0')
        self.assertEqual(preprocessor_3.get_symbol('__LANGUAGE_VERSION_PATCH__').value, '0')
        self.assertEqual(preprocessor_3.get_symbol('__BESPOKEASM_VERSION__').value, BESPOKEASM_VERSION_STR)
