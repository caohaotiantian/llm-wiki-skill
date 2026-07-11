#!/usr/bin/env python3
"""Tests for scan.py raw-tree hash, update marker, and no_op annotation."""

import sys
import os
import json
import shutil
import subprocess

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "llm-wiki", "scripts"))

import scan
import extract


_GIT_ENV = {
    **os.environ,
    "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
    "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t",
}


def _git(root, *args):
    subprocess.run(["git", "-C", str(root), *args], check=True,
                   capture_output=True, env=_GIT_ENV)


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


# T2.1 ---------------------------------------------------------------------

def test_native_extensions_shared_with_extract():
    assert scan.NATIVE_EXTENSIONS is extract.NATIVE_EXTENSIONS
    assert scan.is_native is extract.is_native
    assert scan.is_secret is extract.is_secret


# T2.2 ---------------------------------------------------------------------

def test_modified_native_source_named(tmp_path):
    vault = _make_vault(tmp_path, {"app.py": b"print('v1')\n"})
    raw = vault / "raw"
    app = raw / "app.py"
    current_sha = scan.file_sha256(str(app))
    manifest = {
        "version": 1,
        "sources": [
            {
                "path": "raw/app.py",
                "sha256": current_sha,
                "extracted": "raw/extracted/app.py.md",
            }
        ],
    }
    (raw / ".manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    # rewrite the native source so its hash no longer matches the manifest
    app.write_bytes(b"print('v2 -- changed')\n")

    report = scan.scan_raw(vault)
    modified_paths = [f["path"] for f in report["modified"]]
    new_paths = [f["path"] for f in report["new"]]
    assert any(p.endswith("app.py") for p in modified_paths)
    assert not any(p.endswith("app.py") for p in new_paths)
    assert not any(p.endswith("app.py") for p in report["ok"])

    # Legacy manifest: an entry without sha256 degrades gracefully (not modified)
    vault2 = _make_vault(tmp_path / "legacy", {"app.py": b"print('v1')\n"})
    raw2 = vault2 / "raw"
    manifest2 = {
        "version": 1,
        "sources": [{"path": "raw/app.py", "extracted": "raw/extracted/app.py.md"}],
    }
    (raw2 / ".manifest.json").write_text(json.dumps(manifest2), encoding="utf-8")
    (raw2 / "app.py").write_bytes(b"print('v2 -- changed')\n")

    report2 = scan.scan_raw(vault2)
    assert not any(f["path"].endswith("app.py") for f in report2["modified"])


# T2.3 ---------------------------------------------------------------------

def test_secret_files_skipped_in_scan(tmp_path):
    vault = _make_vault(tmp_path, {
        "id_rsa": b"-----BEGIN OPENSSH PRIVATE KEY-----\nnot-a-real-key\n",
        ".env": b"API_TOKEN=super-secret\n",
        "app.py": b"print('hello')\n",
    })

    report = scan.scan_raw(vault)
    skipped_paths = [f["path"] for f in report["skipped_secret"]]
    assert any(p.endswith("id_rsa") for p in skipped_paths)
    assert any(p.endswith(".env") for p in skipped_paths)

    actionable = (
        report["new"] + report["failed"] + report["low_quality"] + report["modified"]
    )
    actionable_paths = [f["path"] for f in actionable]
    assert not any(p.endswith("id_rsa") for p in actionable_paths)
    assert not any(p.endswith(".env") for p in actionable_paths)
    # Only app.py is actionable; the secrets do not inflate the count.
    assert report["stats"]["total_actionable"] == 1
    assert any(p.endswith("app.py") for p in actionable_paths)

    # A non-dotfile secret must not change raw_tree_hash (else it would false-flag drift).
    h_with = scan.raw_tree_hash(vault)
    (vault / "raw" / "id_rsa").unlink()
    h_without = scan.raw_tree_hash(vault)
    assert h_with == h_without


def test_skipped_secret_surfaced_in_human_report(tmp_path, monkeypatch, capsys):
    vault = _make_vault(tmp_path, {"id_rsa": b"-----BEGIN OPENSSH PRIVATE KEY-----\nx\n"})
    code, _, out = _run_main(monkeypatch, capsys, ["scan.py", str(vault)])
    # A skipped secret is informational (not actionable) but must be visible to the
    # user in the default human-readable report, not only in --json.
    assert "SKIPPED" in out
    assert "id_rsa" in out
    assert code == 0


# T2.4 ---------------------------------------------------------------------

def test_sniff_native_unknown_ext_classified_text(tmp_path):
    vault = _make_vault(tmp_path, {"foo.xyz": b"plain utf-8 text with no NUL bytes\n"})

    report = scan.scan_raw(vault)
    xyz_entries = [f for f in report["new"] if f["path"].endswith("foo.xyz")]
    assert len(xyz_entries) == 1
    assert xyz_entries[0]["type"] == "text"


# T1: changed_paths_since_marker (M7 Phase 1) ------------------------------

requires_git = pytest.mark.skipif(shutil.which("git") is None, reason="git not available")


@requires_git
def test_changed_paths_since_marker_durable(tmp_path):
    """The durable signal returns vault-relative raw/ paths changed since the marked commit."""
    vault = _make_vault(tmp_path, {"x/y.py": b"def f():\n    return 1\n"})
    _git(vault, "init")
    _git(vault, "add", "raw/x/y.py")
    _git(vault, "commit", "-m", "base")
    scan.write_marker(vault)  # records git_head = base commit; .last-update.json stays untracked
    (vault / "raw" / "x" / "y.py").write_bytes(b"def f():\n    return 2\n")
    _git(vault, "add", "raw/x/y.py")
    _git(vault, "commit", "-m", "change y")

    paths, available = scan.changed_paths_since_marker(vault)
    assert available is True
    assert paths == ["raw/x/y.py"]


@requires_git
def test_changed_paths_since_marker_nested_subdir(tmp_path):
    """When the vault is a git SUBDIRECTORY, paths are vault-relative (not <prefix>/raw/...)."""
    git_root = tmp_path / "repo"
    (git_root / "sub" / "raw" / "x").mkdir(parents=True)
    (git_root / "sub" / "wiki").mkdir(parents=True)
    (git_root / "sub" / "raw" / "x" / "y.py").write_bytes(b"a = 1\n")
    (git_root / "top.txt").write_text("top\n")  # a file outside the vault subdir
    _git(git_root, "init")
    _git(git_root, "add", "-A")
    _git(git_root, "commit", "-m", "base")
    vault = git_root / "sub"
    scan.write_marker(vault)
    (vault / "raw" / "x" / "y.py").write_bytes(b"a = 2\n")
    (git_root / "top.txt").write_text("top changed\n")  # a genuinely-changed out-of-vault file
    _git(git_root, "add", "sub/raw/x/y.py", "top.txt")
    _git(git_root, "commit", "-m", "change y + top")

    paths, available = scan.changed_paths_since_marker(vault)
    assert available is True
    # vault-relative (not "sub/raw/x/y.py"); the changed out-of-vault top.txt is dropped.
    assert paths == ["raw/x/y.py"]


@requires_git
def test_changed_paths_since_marker_unavailable(tmp_path):
    """No marker (or no git_head) degrades to ([], False), never a false empty all-clear."""
    vault = _make_vault(tmp_path, {"x/y.py": b"a = 1\n"})
    _git(vault, "init")
    _git(vault, "add", "-A")
    _git(vault, "commit", "-m", "base")
    # No .last-update.json written.
    paths, available = scan.changed_paths_since_marker(vault)
    assert paths == []
    assert available is False


@requires_git
def test_changed_paths_since_marker_nonascii(tmp_path):
    """Non-ASCII paths survive via git diff -z (not C-quoted and dropped)."""
    vault = _make_vault(tmp_path, {"café.py": b"a = 1\n"})
    _git(vault, "init")
    _git(vault, "add", "raw/café.py")
    _git(vault, "commit", "-m", "base")
    scan.write_marker(vault)
    (vault / "raw" / "café.py").write_bytes(b"a = 2\n")
    _git(vault, "add", "raw/café.py")
    _git(vault, "commit", "-m", "change café")

    paths, available = scan.changed_paths_since_marker(vault)
    assert available is True
    assert paths == ["raw/café.py"]
