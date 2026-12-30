"""Regression tests for user-error handling in common.py.

Every path a user can plausibly get wrong (bad --plan path, malformed
YAML, empty plan, closed Tee) must end in a clean one-line SystemExit
message, never a Python traceback. These pin that behaviour so a refactor
that lets a raw exception escape is caught locally, before a lab run.

Run from the repo root:

    .venv/bin/python -m unittest discover -s tests -v
"""

from __future__ import annotations

import argparse
import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from arista_dc_lab_vxlan_base_topology.common import (  # noqa: E402
    Tee,
    find_plan,
    load_plan,
    plan_path_type,
)
from arista_dc_lab_vxlan_base_topology.overlay import main  # noqa: E402


class PlanPathTypeTest(unittest.TestCase):
    """--plan uses argparse's type= validation: a bad path is an argparse
    error (standard usage+error formatting, exit code 2), never a
    FileNotFoundError traceback."""

    def test_missing_file_raises_argument_type_error(self):
        with self.assertRaises(argparse.ArgumentTypeError) as ctx:
            plan_path_type("/nonexistent/addressing-plan.yml")
        self.assertIn("not found", str(ctx.exception))

    def test_existing_file_returns_path(self):
        path = plan_path_type(str(find_plan(None)))
        self.assertTrue(path.is_file())

    def test_cli_bad_plan_exits_2_like_any_argparse_error(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            with self.assertRaises(SystemExit) as ctx:
                main(["--plan", "/nonexistent/addressing-plan.yml", "--dry-run"])
        self.assertEqual(ctx.exception.code, 2)  # argparse's error exit code
        self.assertIn("not found", err.getvalue())
        self.assertNotIn("Traceback", err.getvalue())


class PlanErrorTest(unittest.TestCase):
    def test_find_plan_missing_explicit_path(self):
        with self.assertRaises(SystemExit) as ctx:
            find_plan("/nonexistent/addressing-plan.yml")
        self.assertIn("not found", str(ctx.exception))

    def test_find_plan_finds_repo_default(self):
        # No --plan given: the repo-root addressing-plan.yml must resolve.
        self.assertTrue(find_plan(None).is_file())

    def test_load_plan_missing_file(self):
        with self.assertRaises(SystemExit) as ctx:
            load_plan(Path("/nonexistent/addressing-plan.yml"))
        self.assertIn("cannot read plan", str(ctx.exception))

    def test_load_plan_malformed_yaml(self):
        with tempfile.NamedTemporaryFile("w", suffix=".yml", delete=False) as fh:
            fh.write("loopback0: [unclosed\n  bad: : yaml")
            path = Path(fh.name)
        try:
            with self.assertRaises(SystemExit) as ctx:
                load_plan(path)
            self.assertIn("not valid YAML", str(ctx.exception))
        finally:
            path.unlink()

    def test_load_plan_empty_file(self):
        with tempfile.NamedTemporaryFile("w", suffix=".y.yml", delete=False) as fh:
            fh.write("")
            path = Path(fh.name)
        try:
            with self.assertRaises(SystemExit) as ctx:
                load_plan(path)
            self.assertIn("empty or not a mapping", str(ctx.exception))
        finally:
            path.unlink()

    def test_load_plan_missing_required_key(self):
        with tempfile.NamedTemporaryFile("w", suffix=".yml", delete=False) as fh:
            fh.write("loopback0:\n  leaf1: 10.0.0.11\n")
            path = Path(fh.name)
        try:
            with self.assertRaises(SystemExit) as ctx:
                load_plan(path)
            self.assertIn("missing required key", str(ctx.exception))
        finally:
            path.unlink()


class TeeCloseTest(unittest.TestCase):
    """The interpreter-shutdown flush must not raise once the Tee is closed."""

    def test_flush_after_close_is_silent(self):
        real_stdout = sys.stdout
        with tempfile.TemporaryDirectory() as td:
            tee = Tee(real_stdout, Path(td) / "report.txt")
            sys.stdout = tee
            try:
                tee.write("hello\n")
            finally:
                tee.close()
            self.assertIs(sys.stdout, real_stdout)
            # A stray flush (interpreter shutdown, buffered wrapper) must not
            # raise ValueError: I/O operation on closed file.
            tee.flush()
            tee.write("after close\n")  # real stdout still works


if __name__ == "__main__":
    unittest.main()