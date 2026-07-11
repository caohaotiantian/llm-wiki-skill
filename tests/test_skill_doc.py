#!/usr/bin/env python3
"""Tests that llm-wiki/SKILL.md documents the shipped M1 capabilities (D-7 / AC-7)."""

import os

SKILL_PATH = os.path.join(
    os.path.dirname(__file__), "..", "llm-wiki", "SKILL.md"
)

SCHEMA_PATH = os.path.join(
    os.path.dirname(__file__), "..", "llm-wiki", "references", "schema.md"
)


def _skill_text() -> str:
    with open(SKILL_PATH, encoding="utf-8") as f:
        return f.read()


def _schema_text() -> str:
    with open(SCHEMA_PATH, encoding="utf-8") as f:
        return f.read()


def test_skill_documents_m1_capabilities():
    text = _skill_text()

    # (i) Expanded native file-syntax support: source/code/config syntaxes beyond
    # md/txt are ingested natively. Assert a couple of the newly-admitted
    # extensions are named.
    assert ".tsx" in text
    assert ".toml" in text
    assert ".sql" in text

    # (i) Secret-skip guard: likely-secret files are skipped at ingest, with an
    # --allow-secrets override and a scan-side skipped_secret bucket.
    assert "--allow-secrets" in text
    assert "skipped_secret" in text

    # (ii) Directed / typed graph traversal on neighbors.
    assert "--link-type" in text
    assert "--direction" in text

    # (iii) The CI drift step runs scan.py --json to detect source drift. Assert
    # the example workflow filename (absent from SKILL.md before this section was
    # added) so the check actually gates the CI-drift documentation — "scan.py"
    # alone already appears in the pre-existing auto-ingest section.
    assert "wiki-maintenance.yml" in text
    assert "scan.py" in text


def test_skill_documents_m2_code_symbols():
    text = _skill_text()

    # (i) The optional code-symbol capability: code_symbols.py extracts a
    # per-file `## Symbols` outline. Both tokens are absent from the pre-M2
    # SKILL.md, so they gate the M2 code-structure section.
    assert "code_symbols" in text
    assert "## Symbols" in text

    # (ii) The ranked repo-map command.
    assert "repomap" in text

    # (iii) The optional tree-sitter install (degrades gracefully when absent).
    assert "tree-sitter" in text


def test_skill_documents_m4_codegraph():
    text = _skill_text()

    # (i) The M4 cross-file commands: the import-aware code graph and change-impact.
    # Both are absent from the pre-M4 SKILL.md (the M2 section documents only
    # `repomap`), so they gate the M4 additions.
    assert "codegraph" in text
    assert "impact --changed" in text
    assert "--since" in text

    # (ii) The import-aware / approximate scope. "import-aware" and "compiler-precise"
    # are both absent pre-M4 — the M2 repomap paragraph already says "approximate", so
    # that word alone is not a tripwire; these two are.
    assert "import-aware" in text
    assert "compiler-precise" in text

    # (iii) The resolution diagnostic that surfaces name-based fallback. "resolution_rate"
    # and the underscore edge tag "name_based" are absent pre-M4 (the M2 section uses the
    # hyphenated "name-based"), so they gate the diagnostic documentation.
    assert "resolution_rate" in text
    assert "name_based" in text


def test_skill_documents_m7_stale_pages():
    text = _skill_text()

    # The stale-page command + the honest-signal token. Both are absent from the
    # pre-M7 SKILL.md, so they gate the M7 documentation.
    assert "stale_pages" in text
    assert "since_unavailable" in text


def test_schema_documents_stale_page_anchors():
    text = _schema_text()

    # schema.md must state that stale_pages consumes the footnote-def / source_path
    # anchors (the token "stale_pages" is absent from the pre-M7 schema.md).
    assert "stale_pages" in text


def test_skill_documents_m8_codewiki():
    text = _skill_text()

    # The code-wiki generation command + its namespace. Both absent from the pre-M8
    # SKILL.md, so they gate the M8 documentation.
    assert "codewiki" in text
    assert "wiki/code/" in text


def test_schema_documents_codewiki_pages():
    text = _schema_text()

    # schema.md must document the generated code-wiki page family (token absent pre-M8).
    assert "codewiki" in text


def test_skill_documents_deferred_extension_points():
    text = _skill_text()

    # The still-not-built SCIP seam remains documented.
    assert "SCIP" in text
    assert "index.scip" in text

    # M9 shipped the symbol-granular DB table, so the "deliberately not built" claim
    # for it must be gone — the load-bearing doc must not both ship and disclaim it.
    assert "waits for a concrete symbol-query workload" not in text


def test_skill_documents_m9_symbol_query():
    text = _skill_text()

    # The shipped symbol-lookup CLI (absent from the pre-M9 SKILL.md).
    assert "query --symbol" in text
    assert "--kind" in text


def test_skill_documents_m5_query_filters():
    text = _skill_text()

    # The inline scored filters on `query`. `--type`/`--tag` and the distinctive
    # phrase are absent from the pre-M5 SKILL.md (query_filter.py used `--where`),
    # so they gate the M5 documentation.
    assert "--type concept" in text
    assert "--tag source" in text
    assert "hard pre-filter to both retrieval arms" in text
