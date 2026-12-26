"""`#ifdef` and `#ifndef` see labels and constants defined on earlier lines (MOS 6502 spec, 11.1).

A condition is decided as source is read, so only definitions on lines read before it count:
labels, constants and operand labels on compiled lines, and the instruction set's predefined
constants. Names resolve as they do in expressions, by scope.
"""
import contextlib
import importlib.resources as pkg_resources
import io

import pytest
from bespokeasm.assembler.engine import Assembler
from bespokeasm.assembler.line_object.instruction_line import InstructionLine
from bespokeasm.assembler.symbol_scope import SymbolScope

from test import config_files
from test.isa_configs import load_config
from test.isa_configs import write_json_config

MINCPU_CONFIG = pkg_resources.files(config_files).joinpath('minhex', 'slu4-minimal-cpu.yaml')
ORIGIN = 0x8000


@pytest.fixture(autouse=True)
def _reset_assembler_state():
    InstructionLine.reset_instruction_pattern_cache()
    SymbolScope._global_scope = None
    yield
    SymbolScope._global_scope = None


def _assemble(tmp_path, source: str, files: dict[str, str] | None = None, predefined_constants=None) -> bytes:
    """The bytes of ``source``, with ``files`` written beside it for #include."""
    # A fresh global scope, so one test can assemble more than once.
    InstructionLine.reset_instruction_pattern_cache()
    SymbolScope._global_scope = None
    config = load_config(MINCPU_CONFIG)
    if predefined_constants is not None:
        config.setdefault('predefined', {})
        config['predefined'] = dict(config['predefined'] or {}, constants=predefined_constants)
    config_path = write_json_config(config, tmp_path)
    for name, text in (files or {}).items():
        (tmp_path / name).write_text(text)
    (tmp_path / 'main.min-asm').write_text(source)
    assembler = Assembler(
        str(tmp_path / 'main.min-asm'), str(config_path), True, str(tmp_path / 'out.bin'), ORIGIN, None, 0,
        False, None, None, 0, [], [],
    )
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        assembler.assemble_bytecode()
    return (tmp_path / 'out.bin').read_bytes()


def _marks(tmp_path, source: str, **kwargs) -> list[int]:
    """The `.byte` marks that were compiled, in order; every other line emits nothing."""
    return list(_assemble(tmp_path, source, **kwargs))


def test_ifdef_sees_an_earlier_label_and_constant(tmp_path):
    assert _marks(tmp_path, (
        'SIZE = 32\n'
        'start:\n'
        '#ifdef SIZE\n.byte 1\n#endif\n'
        '#ifdef start\n.byte 2\n#endif\n'
        '#ifndef SIZE\n.byte 99\n#endif\n'
    )) == [1, 2]


def test_ifdef_does_not_see_a_later_definition(tmp_path):
    assert _marks(tmp_path, (
        '#ifdef later\n.byte 99\n#endif\n'
        '#ifndef LATER_CONSTANT\n.byte 1\n#endif\n'
        'later:\n'
        'LATER_CONSTANT = 4\n'
        '.byte 2\n'
    )) == [1, 2]


def test_a_definition_in_an_inactive_block_does_not_count(tmp_path):
    assert _marks(tmp_path, (
        '#if 0\nskipped:\nSKIPPED = 1\n#endif\n'
        '#ifdef skipped\n.byte 99\n#endif\n'
        '#ifndef SKIPPED\n.byte 1\n#endif\n'
    )) == [1]


def test_a_muted_definition_counts(tmp_path):
    # The muted buffer emits nothing; the image fills its four bytes with 0.
    assert _marks(tmp_path, (
        '#mute\nbuffer: .zero 4\n#emit\n'
        '#ifdef buffer\n.byte 1\n#endif\n'
    )) == [0, 0, 0, 0, 1]


def test_default_value_idiom(tmp_path):
    """`#ifndef NAME` / `NAME = value` / `#endif` gives a constant a default the includer can override."""
    library = '#ifndef BUFSIZE\nBUFSIZE = 16\n#endif\n.byte BUFSIZE\n'
    assert _marks(tmp_path, '#include "lib.min-asm"\n', files={'lib.min-asm': library}) == [16]
    assert _marks(
        tmp_path, 'BUFSIZE = 32\n#include "lib.min-asm"\n', files={'lib.min-asm': library},
    ) == [32]


def test_ifdef_resolves_names_by_scope(tmp_path):
    library = (
        '_private = 1\n'
        '#ifdef _private\n.byte 1\n#endif\n'
        '#ifdef shared\n.byte 2\n#endif\n'
    )
    assert _marks(tmp_path, (
        'shared = 5\n'
        '#include "lib.min-asm"\n'
        # another file's file-scope constant is not visible here
        '#ifdef _private\n.byte 99\n#endif\n'
        'outer:\n'
        '.inner:\n'
        '#ifdef .inner\n.byte 3\n#endif\n'
        'next:\n'
        # a local label belongs to the global label before it
        '#ifdef .inner\n.byte 98\n#endif\n'
    ), files={'lib.min-asm': library}) == [1, 2, 3]


def test_ifdef_sees_named_scope_labels_where_the_scope_is_active(tmp_path):
    library = (
        '#create-scope "mylib" prefix="lib_"\n'
        'lib_value = 3\n'
        '#ifdef lib_value\n.byte 1\n#endif\n'
    )
    assert _marks(tmp_path, (
        '#include "lib.min-asm"\n'
        '#ifdef lib_value\n.byte 99\n#endif\n'
        '#use-scope "mylib"\n'
        '#ifdef lib_value\n.byte 2\n#endif\n'
    ), files={'lib.min-asm': library}) == [1, 2]


def test_ifdef_sees_predefined_constants(tmp_path):
    assert _marks(
        tmp_path,
        '#ifdef BOARD_REVISION\n.byte BOARD_REVISION\n#endif\n#ifndef OTHER\n.byte 1\n#endif\n',
        predefined_constants=[{'name': 'BOARD_REVISION', 'value': 2}],
    ) == [2, 1]


def test_ifdef_sees_operand_labels(tmp_path):
    output = _assemble(tmp_path, (
        'LDI @value: 0x7f\n'
        '#ifdef value\n.byte 1\n#endif\n'
    ))
    assert output[-1] == 1


def test_preprocessor_symbols_still_count(tmp_path):
    assert _marks(tmp_path, (
        '#define FEATURE\n'
        '#ifdef FEATURE\n.byte 1\n#endif\n'
        '#ifndef FEATURE\n.byte 99\n#endif\n'
    )) == [1]


def test_ifdef_accepts_one_character_names(tmp_path):
    assert _marks(tmp_path, 'X = 1\n#ifdef X\n.byte 1\n#endif\n#ifdef Y\n.byte 99\n#endif\n') == [1]
