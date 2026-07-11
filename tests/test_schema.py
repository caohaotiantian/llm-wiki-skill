#!/usr/bin/env python3
"""Tests that schema.sql adds the M9 ``code_symbols`` table additively (AC-1)."""

import os
import re

SCHEMA_PATH = os.path.join(
    os.path.dirname(__file__), "..", "llm-wiki", "scripts", "schema.sql"
)


def _schema_text() -> str:
    with open(SCHEMA_PATH, encoding="utf-8") as f:
        return f.read()


def _normalized() -> str:
    # Collapse whitespace runs so column-aligned multi-space DDL matches simple fragments.
    return re.sub(r"\s+", " ", _schema_text())


def _code_symbols_block(norm: str) -> str:
    start = norm.index("CREATE TABLE IF NOT EXISTS code_symbols")
    return norm[start : norm.index(");", start) + 2]


def test_code_symbols_table_and_fk():
    norm = _normalized()
    block = _code_symbols_block(norm)

    # The FK/cascade must be anchored inside the code_symbols block: the bare fragment
    # also occurs for content_chunks/tags/timeline_entries, so a whole-file check would
    # not verify code_symbols itself carries the cascade FK (AC-4 / D2).
    assert "page_slug TEXT NOT NULL REFERENCES pages(slug) ON DELETE CASCADE" in block
    # Assert the full column fragments (not bare identifiers) so a removed column cannot
    # pass on an incidental token match elsewhere in the block.
    for fragment in (
        "id BIGSERIAL PRIMARY KEY",
        "file_path TEXT NOT NULL",
        "name TEXT NOT NULL",
        "kind TEXT NOT NULL",
        "line INT NOT NULL",
    ):
        assert fragment in block, f"missing column DDL '{fragment}' in code_symbols block"


def test_code_symbols_indexes():
    norm = _normalized()
    # Full-fragment index assertions (target column named) so a same-named index on the
    # wrong column/table cannot satisfy the check.
    assert "CREATE INDEX IF NOT EXISTS code_symbols_page_idx ON code_symbols (page_slug)" in norm
    assert "CREATE INDEX IF NOT EXISTS code_symbols_name_idx ON code_symbols (name)" in norm
    assert "code_symbols_name_trgm_idx" in norm  # shape/graceful-wrapper asserted below

    # The code_symbols trgm GIN index must sit inside a graceful DO $$ ... EXCEPTION WHEN
    # OTHERS block so a pg_trgm-less environment skips it without erroring. Anchor the check
    # to the code_symbols index specifically — the pre-existing pages_title_trgm_idx block
    # also carries gin_trgm_ops, so an unanchored any() would pass even if this index were
    # de-wrapped.
    do_blocks = re.findall(r"DO \$\$.*?END \$\$;", norm)
    assert any(
        "code_symbols_name_trgm_idx" in b and "gin_trgm_ops" in b and "EXCEPTION WHEN OTHERS" in b
        for b in do_blocks
    ), "code_symbols trgm index is not inside a graceful DO $$ ... EXCEPTION block"


def test_schema_change_is_additive():
    text = _schema_text()
    norm = _normalized()

    # The only pre-existing ALTER TABLE is the OpenAI-dims comment at schema.sql:4;
    # any new ALTER (of pages/content_chunks or otherwise) would break this count.
    assert norm.count("ALTER TABLE") == 1
    assert "ALTER TABLE pages" not in text

    # The single content_chunks CHECK constraint is unchanged.
    assert norm.count("CHECK (chunk_source IN") == 1

    # The pages search-vector trigger body is untouched.
    assert "to_tsvector(" in text
