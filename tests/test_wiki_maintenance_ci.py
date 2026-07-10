#!/usr/bin/env python3
"""Tests for the example CI workflow's source-drift step (examples/wiki-maintenance.yml)."""

import os

import yaml

WORKFLOW_PATH = os.path.join(
    os.path.dirname(__file__), "..", "examples", "wiki-maintenance.yml"
)


def _workflow_text() -> str:
    with open(WORKFLOW_PATH, encoding="utf-8") as f:
        return f.read()


def test_workflow_runs_scan_drift():
    text = _workflow_text()

    # (0) The workflow YAML still parses.
    yaml.safe_load(text)

    # (i) It invokes scan.py with --json.
    assert "scan.py" in text
    assert "--json" in text

    # (ii) Its drift logic keys off the parsed JSON's no_op and modified.
    assert "no_op" in text
    assert "modified" in text

    # (iii) The scan step is guarded on a present raw/ directory.
    assert '[ -d "$VAULT/raw" ]' in text
