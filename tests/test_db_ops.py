#!/usr/bin/env python3
"""Tests for db_ops.py using a mock database client."""

import sys
import os
import hashlib
from copy import deepcopy

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "llm-wiki", "scripts"))

import db_ops
from db_ops import (
    get_page_row,
    upsert_page_row,
    delete_page_row,
    list_page_rows,
    add_link_row,
    delete_links_from,
    get_backlink_rows,
    replace_tags,
    search_keyword_rows,
    search_hybrid_rows,
    search_symbol_rows,
    _type_tag_predicate,
    _like_escape,
)


# ---------------------------------------------------------------------------
# Mock database
# ---------------------------------------------------------------------------

class MockDb:
    """In-memory mock that records SQL calls and returns canned rows.

    Good enough to test that db_ops functions pass the right SQL/params
    and transform results correctly.
    """

    def __init__(self):
        self.calls: list[tuple[str, str, list]] = []  # (method, sql, params)
        self._query_results: list[list[dict]] = []  # FIFO of results for .query()
        self._execute_results: list[int] = []  # FIFO of results for .execute()

    def push_query_result(self, rows: list[dict]):
        self._query_results.append(rows)

    def push_execute_result(self, affected: int):
        self._execute_results.append(affected)

    def query(self, sql: str, params: list | None = None) -> list[dict]:
        self.calls.append(("query", sql, params or []))
        if self._query_results:
            return self._query_results.pop(0)
        return []

    def execute(self, sql: str, params: list | None = None) -> int:
        self.calls.append(("execute", sql, params or []))
        if self._execute_results:
            return self._execute_results.pop(0)
        return 0


# ---------------------------------------------------------------------------
# Tests — Page CRUD
# ---------------------------------------------------------------------------

def test_get_page_row_found():
    db = MockDb()
    row = {"slug": "foo", "type": "concept", "title": "Foo",
           "compiled_truth": "body", "timeline": "", "frontmatter": "{}",
           "content_hash": "abc123"}
    db.push_query_result([row])

    result = get_page_row(db, "foo")
    assert result == row
    assert len(db.calls) == 1
    assert db.calls[0][2] == ["foo"]


def test_get_page_row_not_found():
    db = MockDb()
    db.push_query_result([])
    assert get_page_row(db, "missing") is None


def test_upsert_page_row():
    db = MockDb()
    upsert_page_row(db, "s", "concept", "Title", "body", "tl", {"a": 1}, "hash")
    assert len(db.calls) == 1
    method, sql, params = db.calls[0]
    assert method == "execute"
    assert "INSERT INTO pages" in sql
    assert params[0] == "s"
    assert params[1] == "concept"
    # frontmatter should be serialized JSON
    assert '"a": 1' in params[5] or '"a":1' in params[5]


def test_upsert_page_row_string_frontmatter():
    """If frontmatter is already a JSON string, pass it through."""
    db = MockDb()
    upsert_page_row(db, "s", "concept", "T", "", "", '{"x":1}', "h")
    params = db.calls[0][2]
    assert params[5] == '{"x":1}'


def test_delete_page_row_found():
    db = MockDb()
    db.push_execute_result(1)
    assert delete_page_row(db, "foo") is True


def test_delete_page_row_not_found():
    db = MockDb()
    db.push_execute_result(0)
    assert delete_page_row(db, "nope") is False


def test_list_page_rows_no_filter():
    db = MockDb()
    rows = [{"slug": "a"}, {"slug": "b"}]
    db.push_query_result(rows)
    result = list_page_rows(db)
    assert result == rows
    assert "ORDER BY slug" in db.calls[0][1]


def test_list_page_rows_type_filter():
    db = MockDb()
    db.push_query_result([{"slug": "a"}])
    result = list_page_rows(db, where={"type": "entity"})
    assert len(result) == 1
    sql = db.calls[0][1]
    assert "type = $1" in sql
    assert db.calls[0][2] == ["entity"]


def test_list_page_rows_tag_filter():
    db = MockDb()
    db.push_query_result([])
    list_page_rows(db, where={"tag": "strategy"})
    sql = db.calls[0][1]
    assert "tags.tag = $1" in sql
    assert db.calls[0][2] == ["strategy"]


def test_list_page_rows_frontmatter_filter():
    db = MockDb()
    db.push_query_result([])
    list_page_rows(db, where={"status": "active"})
    sql = db.calls[0][1]
    assert "frontmatter->>'status'" in sql
    assert db.calls[0][2] == ["active"]


# ---------------------------------------------------------------------------
# Tests — Links
# ---------------------------------------------------------------------------

def test_add_link_row():
    db = MockDb()
    add_link_row(db, "a", "b", "references")
    assert len(db.calls) == 1
    assert "INSERT INTO links" in db.calls[0][1]
    assert db.calls[0][2] == ["a", "b", "references"]


def test_delete_links_from():
    db = MockDb()
    db.push_execute_result(3)
    result = delete_links_from(db, "a")
    assert result == 3
    assert "DELETE FROM links" in db.calls[0][1]


def test_get_backlink_rows():
    db = MockDb()
    db.push_query_result([
        {"from_slug": "x", "to_slug": "target", "link_type": "references"},
    ])
    rows = get_backlink_rows(db, "target")
    assert len(rows) == 1
    assert rows[0]["from_slug"] == "x"


# ---------------------------------------------------------------------------
# Tests — Tags
# ---------------------------------------------------------------------------

def test_replace_tags():
    db = MockDb()
    replace_tags(db, "page", ["alpha", "beta", "alpha"])  # duplicate
    # First call: DELETE, then two INSERTs (alpha deduplicated)
    assert db.calls[0][1].startswith("DELETE FROM tags")
    insert_calls = [c for c in db.calls if "INSERT INTO tags" in c[1]]
    assert len(insert_calls) == 2  # alpha, beta (set dedup)


# ---------------------------------------------------------------------------
# Tests — Search
# ---------------------------------------------------------------------------

def test_search_keyword_rows():
    db = MockDb()
    db.push_query_result([
        {"page_slug": "p1", "chunk_source": "compiled_truth",
         "chunk_text": "some text", "score": 0.5},
    ])
    rows = search_keyword_rows(db, "test query", limit=5)
    assert len(rows) == 1
    assert rows[0]["page_slug"] == "p1"
    assert db.calls[0][2] == ["test query", 5]


def test_search_hybrid_rows():
    db = MockDb()
    db.push_query_result([
        {"page_slug": "p1", "chunk_text": "txt", "chunk_source": "compiled_truth", "score": 0.8},
        {"page_slug": "p2", "chunk_text": "txt2", "chunk_source": "timeline", "score": 0.3},
    ])
    embedding = [0.1, 0.2, 0.3]
    rows = search_hybrid_rows(db, "q", embedding, limit=5)
    # Should be sorted descending by score
    assert rows[0]["page_slug"] == "p1"
    assert len(rows) == 2
    # Check embedding literal was built
    assert "[0.1,0.2,0.3]" in db.calls[0][2][0]


def test_search_hybrid_rows_limit():
    db = MockDb()
    many = [{"page_slug": f"p{i}", "chunk_text": "", "chunk_source": "compiled_truth", "score": i}
            for i in range(20)]
    db.push_query_result(many)
    rows = search_hybrid_rows(db, "q", [0.0], limit=3)
    assert len(rows) == 3


# ---------------------------------------------------------------------------
# Tests — type/tag filter (M5)
# ---------------------------------------------------------------------------

def test_type_tag_predicate_alias_anchored():
    """AC-7: the predicate is anchored to the CTE alias, never the bare `pages`."""
    fragment, params, next_index = _type_tag_predicate("p", type="source", tags=[], first_index=3)
    assert "p.type = $3" in fragment
    assert params == ["source"]
    assert next_index == 4
    # The bare table name would raise "invalid reference to FROM-clause entry"
    # inside an aliased CTE — it must never appear.
    assert "pages.slug" not in fragment
    assert "pages.type" not in fragment


def test_type_tag_predicate_multi_tag_numbering():
    """AC-2: each tag becomes its own positionally-numbered EXISTS from first_index."""
    fragment, params, next_index = _type_tag_predicate(
        "p", type=None, tags=["source", "python"], first_index=3
    )
    assert fragment.count("EXISTS (SELECT 1 FROM tags WHERE tags.page_slug = p.slug") == 2
    assert "tags.tag = $3" in fragment
    assert "tags.tag = $4" in fragment
    assert " AND " in fragment  # the two EXISTS are AND-joined
    assert params == ["source", "python"]
    assert next_index == 5


def test_type_tag_predicate_type_and_tags_combined():
    """type first ($first_index), then each tag; AND-joined."""
    fragment, params, next_index = _type_tag_predicate(
        "p", type="source", tags=["python"], first_index=3
    )
    assert fragment == (
        "p.type = $3 AND EXISTS (SELECT 1 FROM tags "
        "WHERE tags.page_slug = p.slug AND tags.tag = $4)"
    )
    assert params == ["source", "python"]
    assert next_index == 5


def test_type_tag_predicate_empty_is_noop():
    """No filters -> empty fragment, no params, index unchanged."""
    assert _type_tag_predicate("p", type=None, tags=None, first_index=3) == ("", [], 3)
    assert _type_tag_predicate("p", type=None, tags=[], first_index=3) == ("", [], 3)


def test_search_hybrid_rows_filtered_both_ctes():
    """AC-1 present / AC-3 construction: predicate lands in BOTH CTEs + JOIN in vector_hits."""
    db = MockDb()
    db.push_query_result([
        {"page_slug": "p1", "chunk_text": "t", "chunk_source": "compiled_truth", "score": 0.8},
    ])
    search_hybrid_rows(db, "q", [0.1, 0.2], limit=20, type="source", tags=["python"])
    sql = db.calls[0][1]
    params = db.calls[0][2]
    # vector_hits gains the FK join so it can filter on pages.type/tags
    assert "JOIN pages p ON p.slug = content_chunks.page_slug" in sql
    # The full predicate appears in BOTH the vector_hits and keyword_hits CTEs
    assert sql.count("p.type = $3") == 2
    assert sql.count("tags.tag = $4") == 2
    # One param set, appended once after [emb_literal, query]
    assert params == ["[0.1,0.2]", "q", "source", "python"]


# Frozen sha256 of the original (pre-M5) hybrid SQL. If a future edit to
# _HYBRID_SQL changes the emitted no-filter query, this digest breaks: confirm
# the change is intentional, then update this constant.
GOLDEN_NOFILTER_HYBRID_SHA256 = (
    "1bec0c84cfe44683d716b6129ca50c5f3818d28b91f38815a386c0f64b0af102"
)


def test_search_hybrid_rows_unfiltered_byte_identical():
    """AC-1 byte-identity: no type/tags -> no filter artifacts, exactly 2 bound params."""
    db = MockDb()
    db.push_query_result([])
    search_hybrid_rows(db, "q", [0.1, 0.2], limit=20)
    sql = db.calls[0][1]
    params = db.calls[0][2]
    # The unfiltered path injects nothing.
    assert "JOIN pages p" not in sql
    assert "p.type = $" not in sql
    assert "EXISTS (SELECT 1 FROM tags" not in sql
    assert params == ["[0.1,0.2]", "q"]
    # The unfiltered branch returns the _HYBRID_SQL constant verbatim ...
    assert sql == db_ops._HYBRID_SQL
    # ... and that constant is frozen byte-for-byte to the original literal.
    assert hashlib.sha256(sql.encode()).hexdigest() == GOLDEN_NOFILTER_HYBRID_SHA256


# ---------------------------------------------------------------------------
# Tests — symbol search (M9)
# ---------------------------------------------------------------------------

def test_like_escape():
    # Backslash escaped first, then % and _ .
    assert _like_escape("get_provider") == "get\\_provider"
    assert _like_escape("a%b") == "a\\%b"
    assert _like_escape("a\\b") == "a\\\\b"
    assert _like_escape("plain") == "plain"


def test_search_symbol_rows_exact_and_substring():
    db = MockDb()
    db.push_query_result([{"page_slug": "p", "file_path": "a/b.py",
                           "name": "login", "kind": "function", "line": 40}])
    rows = search_symbol_rows(db, "login")
    assert rows[0]["file_path"] == "a/b.py"

    method, sql, params = db.calls[0]
    assert method == "query"
    assert "name = $1" in sql
    assert "name ILIKE $2 ESCAPE" in sql
    assert "ORDER BY (name = $1) DESC" in sql
    assert "AND kind" not in sql
    # exact name bound to $1, escaped %substring% to $2, default limit last
    assert params == ["login", "%login%", 20]


def test_search_symbol_rows_escapes_snakecase():
    db = MockDb()
    db.push_query_result([])
    search_symbol_rows(db, "get_provider")
    params = db.calls[0][2]
    # the underscore is escaped so it is a literal substring, not a LIKE wildcard
    assert params[0] == "get_provider"
    assert params[1] == "%get\\_provider%"


def test_search_symbol_rows_kind_filter():
    db = MockDb()
    db.push_query_result([])
    search_symbol_rows(db, "login", kind="function", limit=5)
    sql = db.calls[0][1]
    params = db.calls[0][2]
    assert "AND kind = $3" in sql
    assert params == ["login", "%login%", "function", 5]
