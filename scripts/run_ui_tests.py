"""Run test_ui.py and write a JUnit XML report, propagating failure status."""

import sys
import unittest
from pathlib import Path

import xmlrunner

# Import the project modules from the working directory (the repository root),
# not from scripts/ where this file lives.
sys.path.insert(0, str(Path.cwd()))
output = Path(sys.argv[1] if len(sys.argv) > 1 else "ui-tests.xml")
output.mkdir(parents=True, exist_ok=True)
suite = unittest.defaultTestLoader.loadTestsFromName("test_ui")
result = xmlrunner.XMLTestRunner(
    output=str(output), verbosity=2, stream=sys.stderr, descriptions=True
).run(suite)
print(f"report written to {output}")
raise SystemExit(0 if result.wasSuccessful() else 1)
