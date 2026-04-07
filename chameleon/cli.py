"""Command-line interface for the Chameleon framework.

The CLI is intentionally small and focused. It exposes two workflows:

- ``create tests`` to scan a project and write generated pytest files
- ``report coverage`` to show which decorated modules already have
  generated test files
"""

from __future__ import annotations

import argparse

from .coverage_tools import CoverageUnavailableError, measure_project_coverage
from .generator import coverage_report, generate_tests


def _build_parser() -> argparse.ArgumentParser:
    """Create and return the top-level ``argparse`` parser.

    The parser is separated into its own function so it is easy to test,
    extend, and reuse from the module entry point.
    """
    parser = argparse.ArgumentParser(prog="chameleon", description="Generate pytest tests for decorated Python code.")
    subparsers = parser.add_subparsers(dest="command", required=True)

    create_parser = subparsers.add_parser("create", help="Create generated artifacts.")
    create_subparsers = create_parser.add_subparsers(dest="create_command", required=True)

    create_tests_parser = create_subparsers.add_parser("tests", help="Scan a project and generate grouped pytest files.")
    create_tests_parser.add_argument("directory", nargs="?", default=".", help="Project directory to scan.")
    create_tests_parser.add_argument("-o", "--output-dir", default="tests", help="Directory where generated tests are written.")
    create_tests_parser.add_argument("-v", "--verbose", action="store_true", help="Print detailed scan and generation information.")

    report_parser = subparsers.add_parser("report", help="Inspect project coverage.")
    report_subparsers = report_parser.add_subparsers(dest="report_command", required=True)

    report_coverage_parser = report_subparsers.add_parser("coverage", help="Show decorated modules and generated test coverage.")
    report_coverage_parser.add_argument("directory", nargs="?", default=".", help="Project directory to scan.")
    report_coverage_parser.add_argument("-o", "--output-dir", default="tests", help="Directory where generated tests are expected.")
    report_coverage_parser.add_argument("--measure", action="store_true", help="Run generated tests under coverage.py and show real line/branch coverage.")
    report_coverage_parser.add_argument("--tests-path", default=None, help="Test path to execute for measured coverage. Defaults to the output directory.")
    report_coverage_parser.add_argument("--no-branch", action="store_true", help="Disable branch coverage when running measured coverage.")

    return parser


def main(argv: list[str] | None = None) -> int:
    """Run the Chameleon CLI and return a process-style exit code.

    Parameters
    ----------
    argv:
        Optional argument list. When omitted, ``argparse`` reads from the
        active process command line.
    """
    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.command == "create" and args.create_command == "tests":
        summary = generate_tests(root_dir=args.directory, output_dir=args.output_dir, verbose=args.verbose)
        print(
            f"Generated {len(summary['generated_files'])} test file(s) "
            f"for {summary['function_count']} decorated function(s) in {summary['project_root']}."
        )
        print(f"Output directory: {summary['output_dir']}")
        print(
            f"Planning cache: {summary['cache_hits']} reused, "
            f"{summary['cache_misses']} refreshed."
        )
        return 0

    if args.command == "report" and args.report_command == "coverage":
        reports = coverage_report(root_dir=args.directory, output_dir=args.output_dir)
        if not reports:
            print("No decorated functions were found.")
            return 0

        measured_files_by_path: dict[str, object] = {}
        measured_summary = None
        if args.measure:
            tests_path = args.tests_path or args.output_dir
            try:
                measured_summary = measure_project_coverage(
                    args.directory,
                    tests_path,
                    branch=not args.no_branch,
                )
            except CoverageUnavailableError as error:
                print(str(error))
                return 1
            except FileNotFoundError as error:
                print(str(error))
                return 1

            measured_files_by_path = {
                coverage_file.file_path: coverage_file
                for coverage_file in measured_summary.files
            }

        for report in reports:
            status = "present" if report["has_test_file"] else "missing"
            coverage_suffix = ""
            coverage_file = measured_files_by_path.get(report["file_path"])
            if coverage_file is not None:
                line_summary = f"{coverage_file.line_percent:.1f}% line"
                if coverage_file.branch_percent is None:
                    coverage_suffix = f" coverage={line_summary}"
                else:
                    coverage_suffix = (
                        f" coverage={line_summary}, {coverage_file.branch_percent:.1f}% branch"
                    )
            print(
                f"{report['module_name']}: generated test file {status} -> "
                f"{report['test_file']} [{report['cache_state']}]{coverage_suffix}"
            )
            for function in report["functions"]:
                call_graph = function.call_graph
                unresolved_summary = ", ".join(call_graph.external_calls) if call_graph.external_calls else "none"
                project_local_summary = ", ".join(call_graph.project_local_calls) if call_graph.project_local_calls else "none"
                extra_signals: list[str] = []
                if function.scenario_cases:
                    extra_signals.append(f"scenarios={len(function.scenario_cases)}")
                if function.property_cases:
                    extra_signals.append(f"properties={len(function.property_cases)}")
                if function.obligations:
                    extra_signals.append(f"obligations={len(function.obligations)}")
                if function.applied_hints:
                    extra_signals.append("hints=" + ",".join(function.applied_hints))
                extra_summary = ""
                if extra_signals:
                    extra_summary = " " + " ".join(extra_signals)
                print(
                    f"  - {function.qualname} [{function.oracle.mode}/{function.oracle.confidence}] "
                    f"project_local={project_local_summary} "
                    f"unresolved={unresolved_summary}{extra_summary}"
                )
        if measured_summary is not None:
            branch_summary = (
                "n/a"
                if measured_summary.branch_percent is None
                else f"{measured_summary.branch_percent:.1f}%"
            )
            print(
                "Measured execution coverage: "
                f"line={measured_summary.line_percent:.1f}% "
                f"branch={branch_summary} "
                f"pytest_exit={measured_summary.pytest_exit_code}"
            )
            return int(measured_summary.pytest_exit_code)
        return 0

    parser.error("Unknown command")
    return 2
