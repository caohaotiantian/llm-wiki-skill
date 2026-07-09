#!/usr/bin/env python3
"""Tests for scan.py raw-tree hash, update marker, and no_op annotation."""

import sys
import os
import json
import shutil

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "llm-wiki", "scripts"))

import scan


def _make_vault(tmp_path, sources=None):
    """Create a minimal vault with a raw/ dir and the given {relpath: bytes} sources."""
    vault = tmp_path / "vault"
    raw = vault / "raw"
    raw.mkdir(parents=True)
    (vault / "wiki").mkdir()
    if sources is None:
        sources = {"a.md": b"# A\ncontent a\n", "b.txt": b"content b\n"}
    for rel, data in sources.items():
        p = raw / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    return vault


def _run_main(monkeypatch, capsys, argv):
    """Run scan.main() with the given argv; return (exit_code, parsed_json_or_none, stdout)."""
    monkeypatch.setattr(sys, "argv", argv)
    with pytest.raises(SystemExit) as exc:
        scan.main()
    out = capsys.readouterr().out
    parsed = None
    if "--json" in argv:
        parsed = json.loads(out)
    return exc.value.code, parsed, out


# T1 -----------------------------------------------------------------------

def test_raw_tree_hash_deterministic_and_change_sensitive(tmp_path):
    vault = _make_vault(tmp_path, {"a.md": b"aaa", "b.txt": b"bbb"})

    # (a) deterministic
    h_first = scan.raw_tree_hash(vault)
    assert h_first == scan.raw_tree_hash(vault)

    # (b) editing a source changes it
    (vault / "raw" / "a.md").write_bytes(b"aaa-changed")
    h_edit = scan.raw_tree_hash(vault)
    assert h_edit != h_first

    # (c) adding a source changes it
    (vault / "raw" / "c.md").write_bytes(b"ccc")
    h_add = scan.raw_tree_hash(vault)
    assert h_add != h_edit

    # (d) removing that source returns to the pre-add value
    (vault / "raw" / "c.md").unlink()
    assert scan.raw_tree_hash(vault) == h_edit

    # (e) renaming a source (same bytes, new path) changes it
    (vault / "raw" / "a.md").rename(vault / "raw" / "a2.md")
    assert scan.raw_tree_hash(vault) != h_edit


# T2 -----------------------------------------------------------------------

def test_marker_isolation(tmp_path, monkeypatch, capsys):
    vault = _make_vault(tmp_path)
    h1 = scan.raw_tree_hash(vault)
    _run_main(monkeypatch, capsys, ["scan.py", str(vault), "--commit-state"])
    assert (vault / ".last-update.json").exists()
    h2 = scan.raw_tree_hash(vault)
    assert h1 == h2


# T3 -----------------------------------------------------------------------

def test_no_op_true(tmp_path, monkeypatch, capsys):
    vault = _make_vault(tmp_path)
    _run_main(monkeypatch, capsys, ["scan.py", str(vault), "--commit-state"])
    code, report, _ = _run_main(monkeypatch, capsys, ["scan.py", str(vault), "--json"])
    assert report["no_op"] is True
    for bucket in ("new", "failed", "low_quality", "modified", "ok", "stats"):
        assert bucket in report


# T4 -----------------------------------------------------------------------

def test_no_op_false_on_change(tmp_path, monkeypatch, capsys):
    vault = _make_vault(tmp_path)
    _run_main(monkeypatch, capsys, ["scan.py", str(vault), "--commit-state"])
    # add a new raw source
    (vault / "raw" / "new-source.md").write_bytes(b"# New\nfresh content\n")
    code, report, _ = _run_main(monkeypatch, capsys, ["scan.py", str(vault), "--json"])
    assert report["no_op"] is False
    new_paths = [f["path"] for f in report["new"]]
    assert any(p.endswith("new-source.md") for p in new_paths)


# T5 -----------------------------------------------------------------------

def test_detection_not_suppressed_by_no_op(tmp_path, monkeypatch, capsys):
    vault = _make_vault(tmp_path, {})  # start empty raw/
    raw = vault / "raw"
    # a binary source
    pdf = raw / "doc.pdf"
    pdf.write_bytes(b"%PDF-1.4 binary bytes \x00\x01\x02 fake pdf")
    real_sha = scan.file_sha256(str(pdf))
    # its extracted file
    extracted = raw / "extracted" / "doc.pdf.md"
    extracted.parent.mkdir(parents=True, exist_ok=True)
    extracted.write_text("# Doc\n" + "extracted body text " * 10, encoding="utf-8")
    # manifest entry with the REAL sha256 so scan routes it to failed (not modified)
    manifest = {
        "version": 1,
        "sources": [
            {
                "path": "raw/doc.pdf",
                "sha256": real_sha,
                "extracted": "raw/extracted/doc.pdf.md",
            }
        ],
    }
    (raw / ".manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    _run_main(monkeypatch, capsys, ["scan.py", str(vault), "--commit-state"])
    # delete the extracted file out-of-band (does not touch raw_tree_hash)
    extracted.unlink()

    code, report, _ = _run_main(monkeypatch, capsys, ["scan.py", str(vault), "--json"])
    assert report["no_op"] is True
    assert len(report["failed"]) > 0


# T6 -----------------------------------------------------------------------

def test_git_optional_non_git(tmp_path, monkeypatch, capsys):
    vault = _make_vault(tmp_path)
    _run_main(monkeypatch, capsys, ["scan.py", str(vault), "--commit-state"])
    marker = json.loads((vault / ".last-update.json").read_text(encoding="utf-8"))
    assert marker["git_head"] is None
    code, report, _ = _run_main(monkeypatch, capsys, ["scan.py", str(vault), "--json"])
    assert report["no_op"] is True


def test_git_optional_git_vault(tmp_path, monkeypatch, capsys):
    if shutil.which("git") is None:
        pytest.skip("git binary not available")
    import subprocess

    vault = _make_vault(tmp_path)
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t",
    }
    subprocess.run(["git", "-C", str(vault), "init"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(vault), "add", "-A"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(vault), "commit", "-m", "init"], check=True,
                   capture_output=True, env=env)

    _run_main(monkeypatch, capsys, ["scan.py", str(vault), "--commit-state"])
    marker = json.loads((vault / ".last-update.json").read_text(encoding="utf-8"))
    assert marker["git_head"] is not None
    assert len(marker["git_head"]) == 40
    int(marker["git_head"], 16)  # valid hex

    # wiki/-only change + commit: HEAD moves, raw/ unchanged
    (vault / "wiki" / "page.md").write_text("# Page\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(vault), "add", "-A"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(vault), "commit", "-m", "wiki change"], check=True,
                   capture_output=True, env=env)

    code, report, _ = _run_main(monkeypatch, capsys, ["scan.py", str(vault), "--json"])
    assert report["no_op"] is True


# T7 -----------------------------------------------------------------------

def test_backward_compat_no_marker(tmp_path, monkeypatch, capsys):
    vault = _make_vault(tmp_path, {})  # empty raw/
    (vault / "raw" / "fresh.md").write_bytes(b"# Fresh\nnew source\n")
    assert not (vault / ".last-update.json").exists()

    code, report, _ = _run_main(monkeypatch, capsys, ["scan.py", str(vault), "--json"])
    assert report["no_op"] is False
    new_paths = [f["path"] for f in report["new"]]
    assert any(p.endswith("fresh.md") for p in new_paths)
    assert code == 1  # new source => actionable => exit 1
