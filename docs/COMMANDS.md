# Chameleon Commands

This file explains the main commands used to work with Chameleon.

## Installation

From the repository root:

```powershell
py -m pip install -e .
```

Install `pytest` if it is not already available:

```powershell
py -m pip install pytest
```

## Main Commands

Generate tests for your project code:

```powershell
py -m chameleon create tests src -o tests --verbose
```

Report decorated-module coverage:

```powershell
py -m chameleon report coverage src -o tests
```

Report decorated-module coverage plus real measured line/branch coverage:

```powershell
py -m chameleon report coverage src -o tests --measure
```

Run generated tests:

```powershell
py -m pytest tests
```

Chameleon also creates a planning cache inside the scanned project root:

```text
<scanned-project>\.chameleon\cache.json
```

Measured coverage writes an additional JSON artifact next to the cache:

```text
<scanned-project>\.chameleon\coverage-report.json
```

If Windows cache warnings get in the way, you can disable the pytest cache plugin:

```powershell
py -m pytest -p no:cacheprovider tests
```

## Typical Workflow

1. Decorate the functions you want Chameleon to scan.
2. Run `py -m chameleon create tests <directory> -o <generated-test-folder> --verbose`.
3. Open the generated test files and review them.
4. Run `py -m pytest <generated-test-folder>`.
5. Improve generated tests manually where deeper business behavior matters.

## Example Decorator Usage

```python
from chameleon import testable


@testable
def add(a: int, b: int) -> int:
    return a + b
```

Developer hints can also be provided directly on the decorator:

```python
@testable(
    samples=[{"args": ["  Hello World  ", True], "expected": "HELLO-WORLD"}],
    scenarios=[
        {
            "name": "duplicate_email",
            "args": [" Alice ", "  sample "],
            "stubs": {"email_exists": True, "insert_user_record": 101},
            "raises": "ValueError",
            "message": "email already exists",
        }
    ],
)
```

Keep hint payloads literal-only so Chameleon can parse them safely from source.

For a fuller reference, see [Hints And Contracts](HINTS.md).

## Important Notes

- Run Chameleon from the repo root unless you have installed the package in editable mode.
- The source file is not the generated test file.
- Right-click the generated `test_*.py` file in your IDE when you want to run tests.
- `9 passed` means pytest found 9 tests and every one of them succeeded.
- Some functions will be labeled with `smoke_fallback` when Chameleon decides they are too complex for safe exact-output inference.
- Some exact tests may now come from small same-module or project-local imported helper calls that Chameleon can inline safely.
- Some exact tests may now include inferred `pytest.raises(...)` exception paths for small atomic branch logic.
- Some exact tests may now come from small `async def` functions; generated tests run them with `asyncio.run(...)`.
- Some exact tests may now come from bounded `try/except/else/finally` paths when Chameleon can keep execution inside its atomic planner.
- Some smoke-fallback tests may now generate multiple mocked collaborator scenarios with call-argument assertions when Chameleon detects service-style dependency calls.
- Some generated tests may now come from explicit developer contracts and be labeled `hinted_contract`.
- Some smoke-fallback tests may now generate property-style checks for loop-heavy functions when exact outputs are too risky to infer.
- Some instance-method tests may now create constructor mocks automatically when the class depends on collaborators.
- Some smoke-fallback tests may now use richer metamorphic checks such as idempotence, trim invariance, or length preservation.
- Supported decorated methods now include static methods and default-constructible instance methods with keyword-only and default arguments.
- Supported decorated methods now also include instance methods whose constructors need simple literals or mockable dependencies.
- The generated file now shows unresolved or external calls so you can spot where additional hand-written tests may still be useful.
- Re-running the same scan should show cache reuse when the target source files, local helper dependencies, and Chameleon planning fingerprint have not changed.
