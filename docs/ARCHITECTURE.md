# Chameleon Architecture

This document explains how Chameleon is organized internally after the
package split that reduced the large single-file modules.

## Design Goals

The current layout tries to keep three things true at the same time:

- the public API stays simple
- the internal analysis/generation logic stays small and focused
- smart planning features can grow without turning one file into a monolith

## Public Entry Points

These are the modules most users should care about:

- `chameleon/__init__.py`
  Public imports such as `testable`

- `chameleon/__main__.py`
  Supports `python -m chameleon`

- `chameleon/cli.py`
  Command-line parsing and command dispatch

- `chameleon/planner.py`
  Orchestrates indexing, caching, and module analysis

- `chameleon/analyzer.py`
  Top-level façade for AST analysis

- `chameleon/generator.py`
  Top-level façade for rendering grouped pytest files

## Internal Packages

### `chameleon/analysis/`

This package holds the smaller analysis helpers that used to live inside
`analyzer.py`.

- `common.py`
  Shared constants, heuristics, candidate generation, dedupe helpers, and
  complexity scoring

- `execution.py`
  Bounded AST evaluator used by the atomic path planner

- `cases.py`
  Builds behavior cases, exception cases, collaborator scenarios, and
  property-style fallback cases

### `chameleon/generation/`

This package holds focused helpers used while rendering tests.

- `invocation.py`
  Knows how to build callable invocations, constructor setup, patch targets,
  and async execution expressions

## Core Data Flow

1. `cli.py` receives `create tests` or `report coverage`
2. `generator.py` discovers source files
3. `planner.py` builds a project index and checks the per-project cache
4. `analyzer.py` inspects one module and creates structured planning data
5. `models.py` stores the result as `TestPlan` and `ModuleAnalysis`
6. `generator.py` renders readable grouped pytest files
7. `coverage_tools.py` optionally runs measured line/branch coverage

## Cache And Invalidation

The planning cache lives inside the scanned project:

```text
<project>/.chameleon/cache.json
```

Cache reuse is allowed only when:

- the scanned module and its local dependencies are unchanged
- the serialized planning schema version matches
- the fingerprint of the whole Chameleon package tree matches

That last rule is important after the package split because internal helper
changes in `analysis/` or `generation/` should invalidate old plans just as
reliably as edits to `analyzer.py` or `generator.py`.

## Why The Top-Level Files Still Exist

`analyzer.py` and `generator.py` are still the public orchestration modules.
That is intentional. They now act as stable façades over smaller internal
helpers instead of owning every implementation detail themselves.

This keeps imports stable for users while making the internal codebase much
easier to maintain.
