# Chameleon Hints And Contracts

This guide explains how to use Chameleon's explicit decorator hints.

## Why Hints Exist

Chameleon can infer a lot from small atomic code, but inference still has limits.

Hints let developers tell Chameleon what matters without forcing it to guess.

When hints are present, generated tests are labeled `hinted_contract` to show
that the behavior came from explicit developer intent, not only static analysis.

## Important Rule

Hint payloads must stay literal-only so Chameleon can parse them safely from source.

Allowed values:

- `str`
- `int`
- `float`
- `bool`
- `None`
- `list`
- `dict`
- tuples represented as Python literals

Do not use runtime expressions, function calls, imported constants, or computed values inside hint payloads.

## Supported Hint Types

## `samples`

Use `samples` when you want to provide concrete inputs and, optionally, exact expected outputs.

```python
from chameleon import testable


@testable(
    samples=[
        {"args": ["  Hello World  ", True], "expected": "HELLO-WORLD"},
        {"args": ["demo text", False], "expected": "demo-text"},
    ]
)
def slugify(text: str, uppercase: bool) -> str:
    ...
```

What Chameleon does:

- uses the first sample as the smoke-test input set
- turns samples with `expected` into behavior assertions
- merges them with inferred exact cases when helpful

## `raises`

Use `raises` when you know a function should fail for certain inputs.

```python
@testable(
    raises=[
        {"args": [10, 0], "exception": "ValueError", "message": "b cannot be zero"},
    ]
)
def divide(a: int, b: int) -> float:
    ...
```

What Chameleon does:

- generates `pytest.raises(...)` tests
- uses the declared exception class name
- checks the message when one is provided

## `properties`

Use `properties` when exact output is less useful than a guaranteed relationship.

```python
@testable(
    properties=[
        {
            "kind": "case_insensitive_match",
            "description": "The result should not change when input casing changes.",
            "args": ["hello"],
            "comparison_args": ["HELLO"],
        }
    ]
)
def count_vowels(text: str) -> int:
    ...
```

Current property rendering works best for:

- `case_insensitive_match`
- `non_negative_result`
- `length_upper_bound`

If Chameleon does not know a property kind yet, it will still preserve the hint in planning, but generated behavior may stay conservative until support is added.

## `scenarios`

Use `scenarios` for service-style or collaborator-heavy functions.

```python
@testable(
    scenarios=[
        {
            "name": "create_succeeds",
            "description": "Creates a user when the email is available.",
            "args": [" Alice ", "  sample "],
            "stubs": {
                "email_exists": False,
                "insert_user_record": 101,
                "save_audit_entry": None,
            },
            "expected": {"status": "created", "user_id": 101},
            "calls": [
                {"target": "email_exists", "args": ["alice"]},
                {"target": "insert_user_record", "args": ["alice", "Sample"]},
                {"target": "save_audit_entry", "args": ["user_created", 101]},
            ],
        },
        {
            "name": "duplicate_email",
            "args": [" Alice ", "  sample "],
            "stubs": {
                "email_exists": True,
                "insert_user_record": 101,
                "save_audit_entry": None,
            },
            "raises": "ValueError",
            "message": "email already exists",
        },
    ]
)
def create_user(email: str, display_name: str) -> dict[str, object]:
    ...
```

Scenario fields:

- `name`: readable test name suffix
- `description`: docstring text for the generated test
- `args`: function inputs for the scenario
- `stubs`: collaborator return values keyed by local call name or patch path
- `expected`: expected return value for success cases
- `raises`: expected exception type name for failure cases
- `message`: optional exception message assertion
- `calls`: optional collaborator call assertions

Call assertion fields:

- `target`: collaborator name, such as `email_exists`
- `args`: expected positional call arguments
- `kwargs`: optional expected keyword arguments
- `call_count`: optional expected number of calls
- `not_called`: when `True`, Chameleon expects that collaborator not to run

## How Hints Interact With Inference

- Hint-based scenarios replace inferred scenarios for that function.
- Hint-based properties replace inferred fallback properties for that function.
- Hint-based samples and raises are merged with inferred exact return/exception cases.
- Chameleon still keeps call-graph and complexity information so the generated file shows both the code shape and the declared contract.

## Coverage Report Signals

After running:

```powershell
py -m chameleon report coverage src -o tests
```

You may see output like:

```text
create_user [hinted_contract/high] ... scenarios=2 hints=scenarios
slugify [hinted_contract/high] ... hints=samples
```

That means:

- `hinted_contract`: generated assertions came from explicit developer hints
- `high`: Chameleon trusts explicit contracts more than heuristics
- `scenarios=2`: two scenario tests were generated
- `hints=scenarios`: the decorator provided scenario hints

## Recommendations

- Use hints for important business paths.
- Use scenarios for service functions with collaborators.
- Use samples for transformations and formatting code.
- Use raises for validation logic.
- Keep hints short and readable so generated tests stay maintainable.
- Treat hints as executable documentation: if the implementation changes, update the hint too.
