# BespokeASM
**BespokeASM** is a customizable byte code assembler that allows for the definition of custom instruction set architectures (ISA). It was originally designed to enable the easy assembly of byte code for a custom-made TTL CPU with an evolving instruction set architecture (ISA). Given that, it was advantageous to make the ISA configurable so that updates can easily be made. The project is written in Python 3.11+ and follows a modular architecture.

## Quickstart

Requires [uv](https://docs.astral.sh/uv/getting-started/installation/) and Python 3.11+. From the repository root:

```bash
uv sync --locked
mkdir -p build
uv run --locked bespokeasm -c examples/slu4-minimal-cpu/slu4-minimal-cpu.yaml examples/slu4-minimal-cpu/hello.min-asm -n -p
```
This will compile the `hello.min-asm` file into a pretty printed listing of the bytecode and not emit a binary file.

## Key Wiki Pages
The most recent version of documentation can be found at the [BespokeASM Wiki](https://github.com/michaelkamprath/bespokeasm/wiki).

- [Installation and Usage](https://github.com/michaelkamprath/bespokeasm/wiki/Installation-and-Usage)
- [Assembly Language Syntax](https://github.com/michaelkamprath/bespokeasm/wiki/Assembly-Language-Syntax)
- [Instruction Set Configuration File](https://github.com/michaelkamprath/bespokeasm/wiki/Instruction-Set-Configuration-File)

## General Architecture
**BespokeASM** is organized into the following modules:

- `bespokeasm`: The main module containing the CLI and entry point.
- `bespokeasm.assembler`: The core assembly engine.
- `bespokeasm.assembler.model`: Responsible for loading the ISA configuration file and then creating the parsers to convert assembly language source code into structured objects representing instructions, directives, labels, etc.
- `bespokeasm.assembler.label_scope`: Responsible for managing the visibility of labels, constants, and other symbols across code files and their lines of code.
- `bespokeasm.assembler.line_object`: Represents a parsed source code line of a specific type.
- `bespokeasm.assembler.bytecode`: Converts parsed source code line objects to bytecode.
- `bespokeasm.assembler.memory_zone`: Manages memory zones and address allocation.
- `bespokeasm.assembler.preprocessor`: Implements various preprocessor functionality such as including files, conditional compilation, and version control.
- `bespokeasm.configgen`: Generates syntax highlighting and other functionality for VS Code, Sublime Text, and Vim.
- `bespokeasm.expression`: Handles mathematical expressions and symbol resolution.

### Key Patterns

- **Multi-pass Assembly**: The assembler uses multiple passes to resolve forward references and optimize bytecode
- **ISA Configuration**: Assembly behavior is driven by YAML or JSON configuration files that define the instruction set
- **Operand Types**: Extensible operand type system supporting registers, immediate values, addresses, relative addresses, etc.
- **Memory Zones**: Flexible memory management allowing code to be placed in specific memory regions
- **Conditional Assembly**: Preprocessor directives for conditional compilation

### Assembly Flow Snapshot
- CLI (`src/bespokeasm/__main__.py`) invokes the `Assembler`, which performs a two-pass build (address assignment, then byte emission) driven by the ISA model.
- `AssemblyFile` and `LineObjectFactory` parse source lines (honoring `#include` and conditionals) into typed line objects; instruction lines delegate to `InstructionLine` and the `BytecodeGenerator` to produce `Word` values.
- Configured pretty-printer implementations can emit listing/intel-hex outputs alongside binaries.

### Configuration Features
- ISA configs seed predefined constants, data blocks, memory zones, and preprocessor symbols; these are injected into global label scope before compilation.

### Entry Point
- Main entry: `src/bespokeasm/__main__.py` (builds the CLI via `src/bespokeasm/cli.py` and lazy-imported handlers)
- Completion entry: `src/bespokeasm/completion_cli.py` (used when `_is_completion_invocation()` is set for fast shell completion)
- Primary commands: `compile`, `docs`, `generate-extension`, `install-completion` (with `vscode`, `sublime`, `vim` under `generate-extension`)
- Backward-compat: if no subcommand is provided, `compile` is injected
- CLI implementation uses [Click](https://click.palletsprojects.com/en/stable/) (`click`) for command parsing and shell completion support

### Versioning
When updating the release version, the version numbers in the following files should be updated:
- `src/bespokeasm/__init__.py`
- `pyproject.toml`

Furthermore, the `CHANGELOG.md` file should be updated to reflect the changes made.

CHANGELOG and version discipline:
- Released version sections in `CHANGELOG.md` are immutable: work done after a release ships goes under `## [Unreleased]`, never into the released section. The one exception is documenting behavior that genuinely shipped in that release but was not written up at the time.
- Prefix bullets for compatibility-affecting changes with **Behavior change:** or **Breaking change:** so they stand out. Keep entries concise — one to two sentences stating what changed and what a user must do about it.
- Immediately after a release ships, bump the version to the next patch pre-release (e.g. `0.8.0` → `0.8.1a1`) in both version files so in-development builds are distinguishable from the release.

Release checklist:
- Update versions in `src/bespokeasm/__init__.py` and `pyproject.toml`
- Update `CHANGELOG.md`
- Refresh the lockfile: `uv lock`
- Run tests: `uv run --locked pytest -q`
- Run `uv run --locked pre-commit run --all-files` and fix any issues
- Tag the release and push

## Development Rules

### Use uv
- Manage the project environment with uv from the repository root. Run `uv sync --locked` to create or synchronize `.venv`, including the default `dev` dependency group.
- Run all Python development commands through `uv run --locked` (for example, `uv run --locked pytest -q`); manual virtual environment activation is unnecessary.
- Declare runtime dependencies in `[project.dependencies]` and development tools in `[dependency-groups].dev` in `pyproject.toml`. Use `uv add` or `uv add --dev` when adding dependencies.
- After changing dependencies or project metadata (including the version), run `uv lock` and include the updated `uv.lock` with the change. Do not manually edit the lockfile.
- Keep `.venv` ignored and `uv.lock` tracked. CI uses `--locked` to reject stale lockfiles.

### Project Coding Best Practices
- Keep shell completion paths lightweight by avoiding heavy imports at CLI import time; route completion invocations to `completion_cli.entry_point()` and lazily import heavy modules inside command handlers.
- If helpers move between modules, update tests to import from the new module rather than re-exporting unused symbols just for tests.
- A private helper used only by one class belongs in that class, not at module level. Make it a `@staticmethod` when it needs neither `self` nor `cls` (formatting text, checking a value), and a `@classmethod` only when it uses the class. A helper used only by the subclasses of one base class belongs on the base class, so no module imports another module's private names. Module-level private functions are for helpers that module-level code or more than one unrelated class uses.
- Always run `uv run --locked pre-commit run --all-files` and `uv run --locked pytest -q` after changes to properly lint and test the code. Use uv to run both checks in the project environment.
- Flow-counter metadata, directives, and coordinate declarations must be emission-inert. When changing flow analysis or adding flow annotations to example programs, byte-compare the assembled output against a pre-change baseline (compile the prior source from git history and `cmp` the binaries). The test suite alone has missed emission bugs that byte-comparison caught, and byte identity is the feature's core guarantee.

### Test Resource Boundaries
- Unit tests may only depend on files under `test/` and `src/`. Test fixtures belong in `test/config_files/` or `test/flow_harnesses/`; when a test needs a config variation, load an existing fixture, modify the dict in memory, and write it to a pytest temp directory rather than adding a near-duplicate fixture file.
- Never reference `dev/` from tests, the Makefile, or CI: the `dev/flow-counters-m*` directories are untracked private scaffolding (see `dev/.gitignore`) and do not exist in a fresh clone.
- Do not add new test dependencies on `examples/`. A few legacy tests compile example ISAs as integration checks; treat those as grandfathered, not as a pattern to extend.

### Example ISA Configurations
- Example configs must be able to assemble conventional source code for their platform, not just the shipped example programs. Reserving a name has a real cost: only reserve what the ISA functionally requires.
- A register that no `register`-typed operand references should be declared with `reserved: false` so it appears in generated ISA documentation without blocking source code from using its name as a label or constant.
