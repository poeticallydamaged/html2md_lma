"""Run ``test_ui.py`` and write a JUnit XML report.

Used by CI so a failing GUI test leaves a machine-readable report behind (and a
readable summary in the step log) even when the raw job log is unavailable.

Deliberately stdlib-only: the suite must not depend on a third-party runner
that may lag behind the newest supported Python.
"""

from __future__ import annotations

import sys
import time
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

PROJECT_ROOT = Path.cwd()


class JUnitResult(unittest.TextTestResult):
    """Collect per-test cases for the XML report."""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.cases: list[dict] = []
        self._started: dict[str, float] = {}

    def startTest(self, test) -> None:  # noqa: N802 - unittest API
        self._started[test.id()] = time.monotonic()
        super().startTest(test)

    def _record(self, test, kind: str, detail: str) -> None:
        started = self._started.get(test.id(), time.monotonic())
        self.cases.append(
            {
                "id": test.id(),
                "kind": kind,
                "detail": detail,
                "seconds": max(0.0, time.monotonic() - started),
            }
        )

    def addFailure(self, test, err) -> None:  # noqa: N802 - unittest API
        super().addFailure(test, err)
        self._record(test, "failure", self._exc_info_to_string(err, test))

    def addError(self, test, err) -> None:  # noqa: N802 - unittest API
        super().addError(test, err)
        self._record(test, "error", self._exc_info_to_string(err, test))

    def addSkip(self, test, reason) -> None:  # noqa: N802 - unittest API
        super().addSkip(test, reason)
        self._record(test, "skipped", reason)

    def addSuccess(self, test) -> None:  # noqa: N802 - unittest API
        super().addSuccess(test)
        self._record(test, "success", "")


def write_report(cases: list[dict], output: Path, total: float) -> None:
    suite = ET.Element(
        "testsuite",
        {
            "name": "test_ui",
            "tests": str(len(cases)),
            "failures": str(sum(c["kind"] == "failure" for c in cases)),
            "errors": str(sum(c["kind"] == "error" for c in cases)),
            "skipped": str(sum(c["kind"] == "skipped" for c in cases)),
            "time": f"{total:.3f}",
        },
    )
    for case in cases:
        element = ET.SubElement(
            suite,
            "testcase",
            {
                "classname": case["id"].rsplit(".", 1)[0],
                "name": case["id"].rsplit(".", 1)[-1],
                "time": f"{case['seconds']:.3f}",
            },
        )
        if case["kind"] in {"failure", "error"}:
            ET.SubElement(element, case["kind"], {"message": case["detail"][-2000:]})
        elif case["kind"] == "skipped":
            ET.SubElement(element, "skipped", {"message": case["detail"]})
    output.parent.mkdir(parents=True, exist_ok=True)
    ET.ElementTree(suite).write(output, encoding="utf-8", xml_declaration=True)


def main() -> int:
    output = Path(sys.argv[1] if len(sys.argv) > 1 else "ui-report").resolve()
    sys.path.insert(0, str(PROJECT_ROOT))

    # A module-level failure (e.g. the HTML2MD_REQUIRE_QT import guard) makes
    # loadTestsFromName raise instead of returning a failing suite; keep going
    # so the report still explains what happened.
    try:
        suite = unittest.defaultTestLoader.loadTestsFromName("test_ui")
    except Exception as exc:  # noqa: BLE001 - any import-time failure
        import traceback

        detail = traceback.format_exc()
        write_report(
            [{"id": "test_ui.load", "kind": "error", "detail": detail, "seconds": 0.0}],
            output / "test_ui.xml",
            0.0,
        )
        print(f"\nJUnit report: {output / 'test_ui.xml'}")
        print(f"could not load test_ui: {exc}")
        print(detail)
        return 1
    runner = unittest.TextTestRunner(
        stream=sys.stderr, verbosity=2, resultclass=JUnitResult, descriptions=True
    )
    started = time.monotonic()
    result = runner.run(suite)
    elapsed = max(0.0, time.monotonic() - started)

    report = output / "test_ui.xml"
    write_report(result.cases, report, elapsed)
    print(f"\nJUnit report: {report}")
    print(
        f"ran {result.testsRun} test(s): "
        f"{len(result.failures)} failure(s), {len(result.errors)} error(s), "
        f"{len(result.skipped)} skipped"
    )
    for test, traceback_text in result.failures + result.errors:
        print(f"\n--- {test.id()} ---\n{traceback_text}")
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
