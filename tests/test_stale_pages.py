#!/usr/bin/env python3
"""Tests for stale_pages.py — changed-source -> stale-wiki-page mapping (M7)."""

import sys
import os
import json
import shutil
import subprocess

import pytest

_SCRIPTS = os.path.join(os.path.dirname(__file__), "..", "llm-wiki", "scripts")
sys.path.insert(0, _SCRIPTS)

import stale_pages
import scan


_GIT_ENV = {
    **os.environ,
    "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
    "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t",
}


def _git(root, *args):
    subprocess.run(["git", "-C", str(root), *args], check=True,
                   capture_output=True, env=_GIT_ENV)


requires_git = pytest.mark.skipif(shutil.which("git") is None, reason="git not available")


def _vault(tmp_path):
    vault = tmp_path / "vault"
    (vault / "wiki").mkdir(parents=True)
    (vault / "raw").mkdir()
    return vault


def _page(vault, name, frontmatter="", body=""):
    (vault / "wiki" / name).write_text(
        f"---\n{frontmatter}\n---\n\n{body}\n", encoding="utf-8"
    )


def _sources_of(result, page):
    return sorted(e["source"] for e in result["stale"] if e["page"] == page)


# T2.1 — footnote-def is the primary citation surface --------------------------

def test_footnote_def_primary(tmp_path):
    vault = _vault(tmp_path)
    _page(vault, "concept.md", "tags: [concept]\nsources: []",
          "# Concept\n\nBody.[^s]\n\n[^s]: [[raw/x/y.py]]\n")
    result = stale_pages.stale_pages(vault, ["raw/x/y.py"])
    assert [e["page"] for e in result["stale"]] == ["concept"]
    assert result["stale"][0]["via"] == "footnote"
    assert result["stale"][0]["source"] == "raw/x/y.py"


# T2.2 — a footnote def with surrounding prose still yields the pointer --------

def test_annotated_footnote_def(tmp_path):
    vault = _vault(tmp_path)
    _page(vault, "concept.md", "tags: [concept]",
          "# Concept\n\nBody.[^s]\n\n[^s]: See [[raw/x/y.py]] for details.\n")
    result = stale_pages.stale_pages(vault, ["raw/x/y.py"])
    assert [e["page"] for e in result["stale"]] == ["concept"]


# T2.3 — source_path (source pages) + sources: filters non-raw refs -----------

def test_source_path_and_sources_filter(tmp_path):
    vault = _vault(tmp_path)
    _page(vault, "src.md", 'tags: [source]\nsource_type: code\nsource_path: "raw/x/y.py"', "# Src\n")
    _page(vault, "topic.md", 'sources: ["[[wiki/concepts/foo]]", "[[raw/x/y.py]]"]', "# Topic\n")
    result = stale_pages.stale_pages(vault, ["raw/x/y.py"])
    pages = {e["page"] for e in result["stale"]}
    assert pages == {"src", "topic"}
    vias = {e["page"]: e["via"] for e in result["stale"]}
    assert vias["src"] == "source_path"
    # topic's only raw pointer is the [[raw/...]] entry; the [[wiki/...]] entry is ignored
    assert vias["topic"] == "sources"


# T2.4 — exact-with-extension AND extension-less both reconcile to a change ----

def test_exact_and_ext_less_match(tmp_path):
    vault = _vault(tmp_path)
    _page(vault, "ext.md", "tags: [concept]",
          "Body.[^s]\n\n[^s]: [[raw/x/y]]\n")  # extension-less footnote
    _page(vault, "exact.md", 'tags: [source]\nsource_path: "raw/x/y.py"', "# Exact\n")
    result = stale_pages.stale_pages(vault, ["raw/x/y.py"])
    assert {e["page"] for e in result["stale"]} == {"ext", "exact"}


# T2.5 — with-extension pointers are collision-free (util.c vs util.h) ---------

def test_collision_free_same_stem_diff_ext(tmp_path):
    vault = _vault(tmp_path)
    _page(vault, "a.md", 'tags: [source]\nsource_path: "raw/x/util.c"', "# A\n")
    _page(vault, "b.md", 'tags: [source]\nsource_path: "raw/x/util.h"', "# B\n")
    result = stale_pages.stale_pages(vault, ["raw/x/util.c", "raw/x/util.h"])
    assert _sources_of(result, "a") == ["raw/x/util.c"]
    assert _sources_of(result, "b") == ["raw/x/util.h"]


def test_source_path_md_py_boundary(tmp_path):
    """AC-2 negative: source_path raw/x/y.py is NOT flagged by a change to raw/x/y.md.

    Load-bearing because .md IS in NATIVE_EXTENSIONS, so ext_less(raw/x/y.md)==raw/x/y —
    a naive collapse would cross-flag. The with-extension source_path pointer must not.
    """
    vault = _vault(tmp_path)
    _page(vault, "src.md", 'tags: [source]\nsource_path: "raw/x/y.py"', "# Src\n")
    assert stale_pages.stale_pages(vault, ["raw/x/y.md"])["stale"] == []
    assert stale_pages.stale_pages(vault, ["raw/x/y.py"])["stale"] != []


# T2.6 — extension edge cases -------------------------------------------------

def test_ext_less_source_exact_only(tmp_path):
    vault = _vault(tmp_path)
    _page(vault, "run.md", 'tags: [source]\nsource_path: "raw/bin/run"', "# Run\n")
    # an unrelated page pointing at a real file that shares no stem
    _page(vault, "other.md", "tags: [concept]", "Body.[^s]\n\n[^s]: [[raw/bin/run.py]]\n")
    result = stale_pages.stale_pages(vault, ["raw/bin/run"])
    # only the exact ext-less pointer matches; run.py (a different file) is not flagged
    assert {e["page"] for e in result["stale"]} == {"run"}


def test_uppercase_extension_case_folded(tmp_path):
    vault = _vault(tmp_path)
    _page(vault, "m.md", "tags: [concept]", "Body.[^s]\n\n[^s]: [[raw/x/Main]]\n")
    result = stale_pages.stale_pages(vault, ["raw/x/Main.C"])  # uppercase .C
    assert {e["page"] for e in result["stale"]} == {"m"}


def test_ext_less_helper(tmp_path):
    assert stale_pages.ext_less("raw/x/y.py") == "raw/x/y"
    assert stale_pages.ext_less("raw/x/Main.C") == "raw/x/Main"   # case-folded
    assert stale_pages.ext_less("raw/bin/run") == "raw/bin/run"   # no extension
    assert stale_pages.ext_less("raw/x/data.tar.gz") == "raw/x/data.tar.gz"  # .gz not a source ext
    assert stale_pages.ext_less("raw/x/foo.min.js") == "raw/x/foo.min"  # only last known ext


# T2.7 — change signals -------------------------------------------------------

def test_changed_sources_scan_projection(tmp_path):
    vault = _vault(tmp_path)
    (vault / "raw" / "a.py").write_bytes(b"a = 1\n")
    manifest = {"version": 1, "sources": [{"path": "raw/a.py", "sha256": "deadbeef"}]}
    (vault / "raw" / ".manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    # on-disk sha != manifest sha -> scan reports it modified
    srcs, available = stale_pages.changed_sources(vault, mode="scan")
    assert "raw/a.py" in srcs
    assert available is True  # scan is always "available"


def test_changed_sources_explicit(tmp_path):
    vault = _vault(tmp_path)
    srcs, available = stale_pages.changed_sources(vault, explicit=["raw/a.py", "raw/b.py"])
    assert srcs == ["raw/a.py", "raw/b.py"]
    assert available is True


# T2.8 — --since is durable across re-ingest (survives a manifest update) ------

@requires_git
def test_since_durable_across_reingest(tmp_path):
    vault = _vault(tmp_path)
    (vault / "raw" / "x").mkdir()
    (vault / "raw" / "x" / "y.py").write_bytes(b"a = 1\n")
    _git(vault, "init")
    _git(vault, "add", "raw/x/y.py")
    _git(vault, "commit", "-m", "base")
    scan.write_marker(vault)  # git_head = base
    (vault / "raw" / "x" / "y.py").write_bytes(b"a = 2\n")
    _git(vault, "add", "raw/x/y.py")
    _git(vault, "commit", "-m", "change y")
    # Simulate re-ingest: manifest now records the NEW sha, so scan 'modified' is empty.
    new_sha = scan.file_sha256(str(vault / "raw" / "x" / "y.py"))
    manifest = {"version": 1, "sources": [{"path": "raw/x/y.py", "sha256": new_sha,
                                           "extracted": "raw/extracted/x/y.py.md"}]}
    (vault / "raw" / ".manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    scan_srcs, _ = stale_pages.changed_sources(vault, mode="scan")
    since_srcs, available = stale_pages.changed_sources(vault, mode="since")
    assert "raw/x/y.py" not in scan_srcs     # scan signal has cleared post-re-ingest
    assert since_srcs == ["raw/x/y.py"]        # durable signal still reports it
    assert available is True


def test_since_drops_bookkeeping(tmp_path):
    """--since keeps raw/ source paths but drops raw/.manifest.json bookkeeping."""
    if shutil.which("git") is None:
        pytest.skip("git not available")
    vault = _vault(tmp_path)
    (vault / "raw" / "a.py").write_bytes(b"a = 1\n")
    _git(vault, "init")
    _git(vault, "add", "raw/a.py")
    _git(vault, "commit", "-m", "base")
    scan.write_marker(vault)
    (vault / "raw" / "a.py").write_bytes(b"a = 2\n")
    (vault / "raw" / ".manifest.json").write_text('{"version":1,"sources":[]}', encoding="utf-8")
    _git(vault, "add", "raw/a.py", "raw/.manifest.json")
    _git(vault, "commit", "-m", "change + manifest")
    srcs, available = stale_pages.changed_sources(vault, mode="since")
    assert srcs == ["raw/a.py"]  # raw/.manifest.json dropped


# T2.9 — --since unavailable is signalled, not a false all-clear ---------------

def test_since_unavailable(tmp_path):
    vault = _vault(tmp_path)  # no .last-update.json, not a git repo
    srcs, available = stale_pages.changed_sources(vault, mode="since")
    assert srcs == []
    assert available is False


def test_stale_pages_since_unavailable_flag(tmp_path, monkeypatch, capsys):
    vault = _vault(tmp_path)
    code = stale_pages.main([str(vault), "--since", "--json"])
    out = json.loads(capsys.readouterr().out)
    assert out["stats"].get("since_unavailable") is True


# T2.10 — coverage stats surface unmatched changed sources --------------------

def test_coverage_stats(tmp_path):
    vault = _vault(tmp_path)
    _page(vault, "concept.md", "tags: [concept]", "Body.[^s]\n\n[^s]: [[raw/x/y.py]]\n")
    result = stale_pages.stale_pages(vault, ["raw/x/y.py", "raw/undocumented.py"])
    assert result["stats"]["changed"] == 2
    assert result["stats"]["matched_sources"] == 1
    assert result["stats"]["unmatched_sources"] == ["raw/undocumented.py"]


# T2.11 — CLI + JSON contract -------------------------------------------------

def test_main_changed_json(tmp_path, capsys):
    vault = _vault(tmp_path)
    _page(vault, "concept.md", "tags: [concept]", "Body.[^s]\n\n[^s]: [[raw/x/y.py]]\n")
    code = stale_pages.main([str(vault), "--changed", "raw/x/y.py", "--json"])
    out = json.loads(capsys.readouterr().out)
    assert isinstance(out["stale"], list)
    assert out["stale"][0]["page"] == "concept"
    assert code == 0


# T2.12 — the core path imports no DB and no tree-sitter ----------------------

def test_no_db_no_tree_sitter():
    code = (
        "import stale_pages, sys; "
        "assert not any('tree_sitter' in m for m in sys.modules), 'tree_sitter leaked'; "
        "assert 'code_symbols' not in sys.modules, 'code_symbols leaked'; "
        "assert 'db_ops' not in sys.modules, 'db_ops leaked'"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        env={**os.environ, "PYTHONPATH": _SCRIPTS},
        capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr
