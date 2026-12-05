"""Run the pytest suites in tests/ through the standard test entry point.

The newer offline suites (swarm, loader routes and drivers, per-tool trust,
auto-approve, the follow-up queue, run control) use pytest fixtures, so they
cannot be standalone scripts like the rest of scripts/. But they must still
run through run_tests.ps1, because a check that requires remembering a
different command is a check that stops being run. This wrapper lets the
runner's scripts/test_*.py discovery pick them up with no special case.
"""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent

if __name__ == "__main__":
    sys.exit(pytest.main([str(ROOT / "tests"), "-q"]))
