# Chameleon

Chameleon is a Python framework that scans a project for decorated functions and generates grouped `pytest` files for them.

## What Stays In This Repo

- `chameleon/`: the framework package
- `pyproject.toml`: packaging and CLI entry point
- `.gitignore`: local cleanup rules
- `README.md`: usage notes
- `docs/FRAMEWORK.md`: framework structure and module responsibilities
- `docs/ARCHITECTURE.md`: internal package layout and data flow
- `docs/COMMANDS.md`: command reference and workflow guide
- `docs/HINTS.md`: explicit decorator hints and contract guide

## Basic Usage

1. Install the project in editable mode:

```powershell
py -m pip install -e .
```

2. Install `pytest` if needed:

```powershell
py -m pip install pytest
```

3. Decorate the functions you want to include:

```python
from chameleon import testable


@testable
def add(a: int, b: int) -> int:
    return a + b
```

You can also add literal contract hints when you want Chameleon to stop
guessing and start following declared expectations:

```python
from chameleon import testable


@testable(
    samples=[
        {"args": ["  Hello World  ", True], "expected": "HELLO-WORLD"},
    ],
    raises=[
        {"args": [10, 0], "exception": "ValueError", "message": "b cannot be zero"},
    ],
)
def slugify_or_fail(text: str, uppercase: bool) -> str:
    ...
```

4. Generate tests for your project code:

```powershell
py -m chameleon create tests src -o tests --verbose
```

5. Run the generated tests:

```powershell
py -m pytest tests
```

## Recommended Project Idea

- Keep your application code in its own package or `src/` folder.
- Use `@testable` only on functions you want Chameleon to scan.
- Treat generated tests as a starting point, then improve them over time.
- Review the generated call-graph notes to see when Chameleon stayed inside atomic local code and when unresolved calls may need extra hand-written tests.
- For small branch-heavy functions, review the generated exception-path tests as well as the return-value tests.
- For service-style code, review the generated collaborator scenarios and mocked call assertions.
- For loop-heavy fallback cases, review the generated property-style checks as a baseline instead of relying only on smoke tests.
- For instance methods, Chameleon can now build subjects with literal constructor values and mocked constructor dependencies.
- For real measured coverage, run `report coverage` with `--measure` to see true per-file line and branch percentages.
- For small async functions and bounded `try/except` logic, review the generated exact return and exception cases the same way you would review synchronous atomic functions.
- Hint payloads must stay literal-only (`list`, `dict`, `str`, `int`, `bool`, `None`) so Chameleon can parse them statically from source.
- Chameleon stores a per-project planning cache in `.chameleon/cache.json` under the scanned directory.
- The planning cache now invalidates automatically when Chameleon's planning or generation logic changes.
- The larger orchestration modules now delegate to smaller internal packages such as `chameleon/analysis/` and `chameleon/generation/`.

## Main Commands

```powershell
py -m chameleon create tests src -o tests --verbose
py -m chameleon report coverage src -o tests
py -m chameleon report coverage src -o tests --measure
```

## More Docs

- [Framework Guide](docs/FRAMEWORK.md)
- [Architecture Guide](docs/ARCHITECTURE.md)
- [Commands Guide](docs/COMMANDS.md)
- [Hints And Contracts](docs/HINTS.md)

This repository intentionally stays focused on the framework package and its
documentation. Point Chameleon at your own application package or `src/`
tree when generating tests.
