#!/usr/bin/env python3
"""Tests for index.py with mocked DB client."""

import sys
import os
import hashlib
import tempfile
import json
import pytest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "llm-wiki", "scripts"))

from index import (
    DbClient,
    LinkRef,
    WikiPage,
    compute_content_hash,
    parse_frontmatter,
    extract_links,
    extract_typed_links,
    parse_wiki_page,
    scan_wiki_pages,
    cmd_rebuild,
    cmd_sync,
    cmd_query,
    cmd_verify,
    _annotate_staleness,
    _parse_timeline_dates,
    _parse_symbols_outline,
    _get_db_embedding_dim,
    _migrate_embedding_dim,
    _average_embeddings,
    _merge_query_results,
    _upsert_page,
)
from embeddings import NullProvider


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_vault(tmp_path: Path, pages: dict[str, str]) -> Path:
    """Create a temporary vault with wiki pages."""
    wiki_dir = tmp_path / "wiki"
    wiki_dir.mkdir(parents=True, exist_ok=True)
    for name, content in pages.items():
        (wiki_dir / name).write_text(content, encoding="utf-8")
    return tmp_path


def _mock_db() -> MagicMock:
    """Create a mock DbClient."""
    db = MagicMock(spec=DbClient)
    db.query.return_value = []
    db.execute.return_value = 0
    db.ping.return_value = True
    return db


# ---------------------------------------------------------------------------
# Content hash tests
# ---------------------------------------------------------------------------

def test_content_hash_deterministic():
    h1 = compute_content_hash("hello world")
    h2 = compute_content_hash("hello world")
    assert h1 == h2


def test_content_hash_differs():
    h1 = compute_content_hash("hello")
    h2 = compute_content_hash("world")
    assert h1 != h2


# ---------------------------------------------------------------------------
# Frontmatter parsing tests
# ---------------------------------------------------------------------------

def test_parse_frontmatter_basic():
    content = "---\ntitle: Test\ntags: [a, b]\n---\n\n# Body"
    fm, body = parse_frontmatter(content)
    assert fm["title"] == "Test"
    assert fm["tags"] == ["a", "b"]
    assert "# Body" in body


def test_parse_frontmatter_no_frontmatter():
    content = "# Just a heading\n\nSome text."
    fm, body = parse_frontmatter(content)
    assert fm == {}
    assert body == content


def test_parse_frontmatter_boolean():
    content = "---\ndraft: true\npublished: false\n---\n\nBody"
    fm, body = parse_frontmatter(content)
    assert fm["draft"] is True
    assert fm["published"] is False


# ---------------------------------------------------------------------------
# Link extraction tests
# ---------------------------------------------------------------------------

def test_extract_links():
    content = "See [[page-one]] and [[page-two|display text]]."
    links = extract_links(content)
    targets = [l.target for l in links]
    assert "page-one" in targets
    assert "page-two" in targets
    assert len(links) == 2
    assert all(l.link_type == "references" for l in links)


def test_extract_links_none():
    content = "No links here."
    links = extract_links(content)
    assert links == []


def test_extract_typed_links():
    fm = 'links:\n  - {target: "foo", type: "extends"}\n  - {target: "bar", type: "references"}\n'
    links = extract_typed_links(fm)
    assert len(links) == 2
    assert links[0].target == "foo"
    assert links[0].link_type == "extends"
    assert links[1].target == "bar"
    assert links[1].link_type == "references"


# ---------------------------------------------------------------------------
# Page parsing tests
# ---------------------------------------------------------------------------

def test_parse_wiki_page():
    with tempfile.TemporaryDirectory() as tmp:
        vault = Path(tmp)
        wiki_dir = vault / "wiki"
        wiki_dir.mkdir()
        page_file = wiki_dir / "test-page.md"
        page_file.write_text(
            "---\ntags: [concept]\n---\n\n# Test Page\n\nContent here.\n\n"
            "See [[other-page]].\n\n---\n\n## Timeline\n\n- 2026-01-01: Created",
            encoding="utf-8",
        )
        page = parse_wiki_page(page_file, wiki_dir)

    assert page.slug == "test-page"
    assert page.title == "Test Page"
    assert "Content here." in page.compiled_truth
    assert "2026-01-01" in page.timeline
    assert any(l.target == "other-page" for l in page.links)
    assert "concept" in page.tags
    assert page.content_hash  # not empty


def test_parse_wiki_page_no_frontmatter():
    with tempfile.TemporaryDirectory() as tmp:
        vault = Path(tmp)
        wiki_dir = vault / "wiki"
        wiki_dir.mkdir()
        page_file = wiki_dir / "simple.md"
        page_file.write_text("# Simple\n\nJust text.", encoding="utf-8")
        page = parse_wiki_page(page_file, wiki_dir)

    assert page.slug == "simple"
    assert page.title == "Simple"
    assert page.timeline == ""


# ---------------------------------------------------------------------------
# Scan tests
# ---------------------------------------------------------------------------

def test_scan_wiki_pages():
    with tempfile.TemporaryDirectory() as tmp:
        vault = _make_vault(
            Path(tmp),
            {
                "page-a.md": "---\ntags: [concept]\n---\n\n# Page A\n\nContent A.",
                "page-b.md": "# Page B\n\nContent B.",
            },
        )
        pages = scan_wiki_pages(vault)

    assert len(pages) == 2
    slugs = {p.slug for p in pages}
    assert "page-a" in slugs
    assert "page-b" in slugs


def test_scan_wiki_pages_no_wiki_dir():
    with tempfile.TemporaryDirectory() as tmp:
        pages = scan_wiki_pages(Path(tmp))
    assert pages == []


# ---------------------------------------------------------------------------
# Rebuild tests (mocked DB)
# ---------------------------------------------------------------------------

def test_cmd_rebuild_calls_upsert(capsys):
    db = _mock_db()
    provider = NullProvider()

    with tempfile.TemporaryDirectory() as tmp:
        vault = _make_vault(
            Path(tmp),
            {"my-page.md": "---\ntags: [concept]\n---\n\n# My Page\n\nHello world."},
        )
        cmd_rebuild(db, vault, provider)

    # Should have called batch for upsert, chunks, links, tags
    assert db.batch.call_count > 0
    output = capsys.readouterr().out
    assert "my-page" in output
    assert "Rebuild complete" in output


def test_cmd_rebuild_empty_vault(capsys):
    db = _mock_db()
    provider = NullProvider()

    with tempfile.TemporaryDirectory() as tmp:
        vault = _make_vault(Path(tmp), {})
        cmd_rebuild(db, vault, provider)

    output = capsys.readouterr().out
    assert "No wiki pages found" in output


# ---------------------------------------------------------------------------
# Sync tests (mocked DB)
# ---------------------------------------------------------------------------

def test_cmd_sync_skips_unchanged(capsys):
    with tempfile.TemporaryDirectory() as tmp:
        content = "---\ntags: [concept]\n---\n\n# Stable\n\nUnchanged content."
        vault = _make_vault(Path(tmp), {"stable.md": content})
        pages = scan_wiki_pages(vault)
        page_hash = pages[0].content_hash

        db = _mock_db()
        # DB already has this page with same hash
        db.query.return_value = [{"slug": "stable", "content_hash": page_hash}]
        provider = NullProvider()

        cmd_sync(db, vault, provider)

    output = capsys.readouterr().out
    assert "skipped=1" in output


def test_cmd_sync_updates_changed(capsys):
    with tempfile.TemporaryDirectory() as tmp:
        vault = _make_vault(
            Path(tmp),
            {"changed.md": "# Changed\n\nNew content."},
        )
        db = _mock_db()
        db.query.return_value = [{"slug": "changed", "content_hash": "oldhash"}]
        provider = NullProvider()

        cmd_sync(db, vault, provider)

    output = capsys.readouterr().out
    assert "updated=1" in output
    assert "updated: changed" in output


def test_cmd_sync_removes_deleted(capsys):
    with tempfile.TemporaryDirectory() as tmp:
        vault = _make_vault(Path(tmp), {})
        db = _mock_db()
        db.query.return_value = [{"slug": "deleted-page", "content_hash": "somehash"}]
        provider = NullProvider()

        cmd_sync(db, vault, provider)

    output = capsys.readouterr().out
    assert "removed=1" in output


# ---------------------------------------------------------------------------
# Verify tests (mocked DB)
# ---------------------------------------------------------------------------

def test_cmd_verify_healthy(capsys):
    with tempfile.TemporaryDirectory() as tmp:
        content = "---\ntags: [concept]\n---\n\n# Good\n\nHealthy."
        vault = _make_vault(Path(tmp), {"good.md": content})
        pages = scan_wiki_pages(vault)

        db = _mock_db()
        db.query.side_effect = [
            # pages table
            [{"slug": "good", "content_hash": pages[0].content_hash}],
            # content_chunks with embeddings
            [{"page_slug": "good"}],
            # links
            [],
        ]

        result = cmd_verify(db, vault)

    assert result["disk_pages"] == 1
    assert result["db_pages"] == 1
    assert result["pages_with_embeddings"] == 1
    assert result["stale_pages"] == []
    assert result["orphan_pages"] == []


def test_cmd_verify_stale_page(capsys):
    with tempfile.TemporaryDirectory() as tmp:
        vault = _make_vault(Path(tmp), {"stale.md": "# Stale\n\nContent."})

        db = _mock_db()
        db.query.side_effect = [
            [{"slug": "stale", "content_hash": "wrong_hash"}],
            [],
            [],
        ]

        result = cmd_verify(db, vault)

    assert "stale" in result["stale_pages"]


def test_cmd_verify_orphan_page(capsys):
    with tempfile.TemporaryDirectory() as tmp:
        vault = _make_vault(Path(tmp), {})

        db = _mock_db()
        db.query.side_effect = [
            [{"slug": "ghost", "content_hash": "abc"}],
            [],
            [],
        ]

        result = cmd_verify(db, vault)

    assert "ghost" in result["orphan_pages"]


def test_cmd_verify_dangling_links(capsys):
    with tempfile.TemporaryDirectory() as tmp:
        vault = _make_vault(Path(tmp), {"exists.md": "# Exists\n\nContent."})

        db = _mock_db()
        pages = scan_wiki_pages(vault)
        db.query.side_effect = [
            [{"slug": "exists", "content_hash": pages[0].content_hash}],
            [],
            [{"to_slug": "nonexistent-target"}],
        ]

        result = cmd_verify(db, vault)

    assert "nonexistent-target" in result["dangling_links"]


# ---------------------------------------------------------------------------
# Query tests (mocked DB)
# ---------------------------------------------------------------------------

def test_cmd_query_keyword_only(capsys):
    """Keyword-only query (NullProvider) returns formatted results."""
    db = _mock_db()
    provider = NullProvider()

    # Simulate keyword search results
    db.query.return_value = [
        {"page_slug": "alpha", "chunk_index": None, "chunk_source": "compiled_truth",
         "chunk_text": "Alpha page content here", "score": 0.75},
        {"page_slug": "beta", "chunk_index": None, "chunk_source": "compiled_truth",
         "chunk_text": "Beta page content here", "score": 0.50},
    ]

    with tempfile.TemporaryDirectory() as tmp:
        vault = Path(tmp)
        results = cmd_query(db, vault, provider, "test search")

    assert len(results) == 2
    assert results[0]["page_slug"] == "alpha"
    assert results[1]["page_slug"] == "beta"
    # Staleness annotation present
    assert "stale" in results[0]

    output = capsys.readouterr().out
    assert "alpha" in output
    assert "beta" in output
    assert "Found 2 results" in output


def test_cmd_query_no_results(capsys):
    """Empty result set handled gracefully."""
    db = _mock_db()
    provider = NullProvider()

    db.query.return_value = []

    with tempfile.TemporaryDirectory() as tmp:
        vault = Path(tmp)
        results = cmd_query(db, vault, provider, "nonexistent query")

    assert results == []
    output = capsys.readouterr().out
    assert "No results found" in output


def test_cmd_query_vector_branch_delegates_to_shared_rrf():
    """The vector branch delegates to db_ops.search_hybrid_rows (single RRF
    source of truth), passes the query embedding and limit=20, and still
    annotates staleness on the fused rows it returns."""
    db = _mock_db()
    provider = MagicMock()
    provider.dimension.return_value = 2
    provider.embed_batch.return_value = [[0.1, 0.2]]

    fused = [
        {"page_slug": "alpha", "chunk_source": "compiled_truth",
         "chunk_text": "Alpha content", "score": 0.9},
    ]
    with patch("index.search_hybrid_rows", return_value=list(fused)) as spy:
        with tempfile.TemporaryDirectory() as tmp:
            results = cmd_query(db, Path(tmp), provider, "test search")

    spy.assert_called_once_with(db, "test search", [0.1, 0.2], limit=20, type=None, tags=None)
    assert [r["page_slug"] for r in results] == ["alpha"]
    assert "stale" in results[0]


def test_cmd_query_vector_branch_threads_type_tag():
    """M5 AC-5: type/tags are forwarded into the shared RRF search call."""
    db = _mock_db()
    provider = MagicMock()
    provider.dimension.return_value = 2
    provider.embed_batch.return_value = [[0.1, 0.2]]

    with patch("index.search_hybrid_rows", return_value=[]) as spy:
        with tempfile.TemporaryDirectory() as tmp:
            cmd_query(db, Path(tmp), provider, "q", type="source", tags=["python"])

    spy.assert_called_once_with(db, "q", [0.1, 0.2], limit=20, type="source", tags=["python"])


def test_cmd_query_keyword_only_filtered():
    """M5 AC-4: the NullProvider inline keyword SQL carries the type/tag predicate.

    This is the path the L1 review showed would otherwise silently return
    unfiltered results (the inline fallback is not search_hybrid_rows).
    """
    db = _mock_db()
    provider = NullProvider()

    with tempfile.TemporaryDirectory() as tmp:
        cmd_query(db, Path(tmp), provider, "q", type="source", tags=["python"])

    # Select the keyword query (not the _annotate_staleness call, which has no tsquery).
    kw = [c for c in db.query.call_args_list if "websearch_to_tsquery" in c.args[0]]
    assert len(kw) == 1
    sql, params = kw[0].args[0], kw[0].args[1]
    assert "p.type = $2" in sql
    assert "EXISTS (SELECT 1 FROM tags WHERE tags.page_slug = p.slug AND tags.tag = $3)" in sql
    assert params == ["q", "source", "python"]


# Frozen sha256 of the unfiltered inline keyword SQL. If this breaks, the
# NullProvider no-filter path changed — confirm intentional, then update it.
_GOLDEN_INLINE_KEYWORD_SHA256 = (
    "f2be751fcab34e37abd9d4316b2bcbf197edf107786d10bc819908ed7604a079"
)


def test_cmd_query_keyword_only_unfiltered_unchanged():
    """No type/tags -> inline keyword SQL has no filter artifacts, one bound param."""
    db = _mock_db()
    provider = NullProvider()

    with tempfile.TemporaryDirectory() as tmp:
        cmd_query(db, Path(tmp), provider, "q")

    kw = [c for c in db.query.call_args_list if "websearch_to_tsquery" in c.args[0]]
    assert len(kw) == 1
    sql, params = kw[0].args[0], kw[0].args[1]
    assert "p.type = $" not in sql
    assert "EXISTS (SELECT 1 FROM tags" not in sql
    assert params == ["q"]
    # Byte-identity pin: catches a dropped `if pred else ""` guard that would
    # emit a dangling `AND` (which the negative asserts above would miss).
    assert hashlib.sha256(sql.encode()).hexdigest() == _GOLDEN_INLINE_KEYWORD_SHA256


def test_cmd_query_thorough_forwards_type_tag():
    """M5 AC-6: --expand-thorough forwards type/tags into each recursive sub-query."""
    db = _mock_db()
    provider = NullProvider()

    with patch("index.expand_query", return_value=["q1", "q2"]):
        with tempfile.TemporaryDirectory() as tmp:
            cmd_query(db, Path(tmp), provider, "q", expand_thorough=True, type="source")

    kw = [c for c in db.query.call_args_list if "websearch_to_tsquery" in c.args[0]]
    assert len(kw) >= 2  # one keyword search per paraphrase
    for c in kw:
        assert "p.type = $2" in c.args[0]
        assert "source" in c.args[1]


def test_main_query_threads_type_tag(tmp_path):
    """M5 AC-5: the --type/--tag CLI flags are plumbed into cmd_query."""
    vault = _make_vault(tmp_path, {"a.md": "---\ntags: [source]\n---\n\n# A\n"})
    argv = ["index.py", "query", str(vault), "q",
            "--type", "source", "--tag", "python", "--provider", "null", "--json"]
    import index
    with patch.object(sys, "argv", argv), \
         patch("index.get_db_client", return_value=_mock_db()), \
         patch("index.get_provider", return_value=NullProvider()), \
         patch("index.cmd_query", return_value=[]) as mock_cq:
        index.main()

    mock_cq.assert_called_once()
    _, kwargs = mock_cq.call_args
    assert kwargs["type"] == "source"
    assert kwargs["tags"] == ["python"]


# ---------------------------------------------------------------------------
# Staleness detection tests
# ---------------------------------------------------------------------------

def test_parse_timeline_dates():
    """Extract YYYY-MM-DD dates from timeline entries."""
    timeline = "- 2026-04-10: Created from source\n- 2026-04-12: Updated with new info\n"
    dates = _parse_timeline_dates(timeline)
    assert dates == ["2026-04-10", "2026-04-12"]


def test_parse_timeline_dates_empty():
    """No dates in timeline returns empty list."""
    assert _parse_timeline_dates("") == []
    assert _parse_timeline_dates("No dated entries here") == []


def test_annotate_staleness_stale_page():
    """Page is stale when timeline has newer dates than frontmatter updated."""
    db = _mock_db()
    db.query.return_value = [
        {
            "slug": "my-page",
            "frontmatter": {"updated": "2026-04-01"},
            "timeline": "- 2026-04-10: New evidence added\n",
        }
    ]
    rows = [{"page_slug": "my-page", "chunk_text": "some text"}]
    _annotate_staleness(db, rows)
    assert rows[0]["stale"] is True


def test_annotate_staleness_fresh_page():
    """Page is fresh when updated date is newer than all timeline entries."""
    db = _mock_db()
    db.query.return_value = [
        {
            "slug": "my-page",
            "frontmatter": {"updated": "2026-04-15"},
            "timeline": "- 2026-04-10: Old entry\n",
        }
    ]
    rows = [{"page_slug": "my-page", "chunk_text": "some text"}]
    _annotate_staleness(db, rows)
    assert rows[0]["stale"] is False


def test_annotate_staleness_no_timeline():
    """Page without timeline is not stale."""
    db = _mock_db()
    db.query.return_value = [
        {
            "slug": "my-page",
            "frontmatter": {"updated": "2026-04-01"},
            "timeline": "",
        }
    ]
    rows = [{"page_slug": "my-page", "chunk_text": "some text"}]
    _annotate_staleness(db, rows)
    assert rows[0]["stale"] is False


def test_annotate_staleness_no_updated_date():
    """Page without updated date is not stale."""
    db = _mock_db()
    db.query.return_value = [
        {
            "slug": "my-page",
            "frontmatter": {},
            "timeline": "- 2026-04-10: Some entry\n",
        }
    ]
    rows = [{"page_slug": "my-page", "chunk_text": "some text"}]
    _annotate_staleness(db, rows)
    assert rows[0]["stale"] is False


def test_annotate_staleness_empty_rows():
    """Empty rows list is handled gracefully."""
    db = _mock_db()
    _annotate_staleness(db, [])
    db.query.assert_not_called()


def test_annotate_staleness_db_failure():
    """DB failure defaults to not-stale."""
    db = _mock_db()
    db.query.side_effect = Exception("connection lost")
    rows = [{"page_slug": "my-page", "chunk_text": "some text"}]
    _annotate_staleness(db, rows)
    assert rows[0]["stale"] is False


# ---------------------------------------------------------------------------
# Embedding dimension detection tests
# ---------------------------------------------------------------------------

def test_get_db_embedding_dim_from_string_data():
    """Detect dimension from string-encoded embedding data."""
    db = _mock_db()
    db.query.return_value = [{"embedding": "[0.1,0.2,0.3]"}]
    assert _get_db_embedding_dim(db) == 3


def test_get_db_embedding_dim_from_list_data():
    """Detect dimension from list embedding data."""
    db = _mock_db()
    db.query.return_value = [{"embedding": [0.1, 0.2, 0.3, 0.4]}]
    assert _get_db_embedding_dim(db) == 4


def test_get_db_embedding_dim_no_data():
    """Return None when no embeddings exist."""
    db = _mock_db()
    db.query.return_value = []
    assert _get_db_embedding_dim(db) is None


def test_get_db_embedding_dim_db_error():
    """Return None on DB error."""
    db = _mock_db()
    db.query.side_effect = Exception("table not found")
    assert _get_db_embedding_dim(db) is None


def test_get_db_embedding_dim_null_embedding():
    """Return None when embedding value is None."""
    db = _mock_db()
    db.query.return_value = [{"embedding": None}]
    assert _get_db_embedding_dim(db) is None


def test_migrate_embedding_dim(capsys):
    """Migration deletes chunks, alters column, and recreates index."""
    db = _mock_db()
    _migrate_embedding_dim(db, 1536)

    execute_calls = [str(c) for c in db.execute.call_args_list]
    assert any("DELETE FROM content_chunks" in c for c in execute_calls)
    assert any("ALTER TABLE" in c and "1536" in c for c in execute_calls)
    assert any("DROP INDEX" in c for c in execute_calls)
    assert any("CREATE INDEX" in c for c in execute_calls)

    err = capsys.readouterr().err
    assert "1536" in err
    assert "Migrating" in err


def test_rebuild_migrates_dimension(capsys):
    """Rebuild auto-migrates when embedding dimension changes."""
    db = _mock_db()
    dim_query_done = [False]

    def query_side_effect(sql, *args, **kwargs):
        if "content_chunks" in sql and "embedding" in sql and not dim_query_done[0]:
            dim_query_done[0] = True
            return [{"embedding": "[" + ",".join(["0.1"] * 384) + "]"}]
        return []

    db.query.side_effect = query_side_effect

    provider = MagicMock()
    provider.dimension.return_value = 1536
    provider.embed_batch.return_value = [[0.1] * 1536]

    with tempfile.TemporaryDirectory() as tmp:
        vault = _make_vault(Path(tmp), {"page.md": "---\ntags: [concept]\n---\n\n# Page\n\nContent."})
        cmd_rebuild(db, vault, provider)

    alter_calls = [c for c in db.execute.call_args_list if "ALTER TABLE" in str(c)]
    assert len(alter_calls) > 0

    err = capsys.readouterr().err
    assert "migrat" in err.lower()


def test_rebuild_no_migration_when_dim_matches(capsys):
    """Rebuild does not migrate when dimensions already match."""
    db = _mock_db()
    dim_query_done = [False]

    def query_side_effect(sql, *args, **kwargs):
        if "content_chunks" in sql and "embedding" in sql and not dim_query_done[0]:
            dim_query_done[0] = True
            return [{"embedding": "[" + ",".join(["0.1"] * 384) + "]"}]
        return []

    db.query.side_effect = query_side_effect

    provider = MagicMock()
    provider.dimension.return_value = 384
    provider.embed_batch.return_value = [[0.1] * 384]

    with tempfile.TemporaryDirectory() as tmp:
        vault = _make_vault(Path(tmp), {"page.md": "---\ntags: [concept]\n---\n\n# Page\n\nContent."})
        cmd_rebuild(db, vault, provider)

    alter_calls = [c for c in db.execute.call_args_list if "ALTER TABLE" in str(c)]
    assert len(alter_calls) == 0

    err = capsys.readouterr().err
    assert "migrat" not in err.lower()


def test_sync_aborts_on_dimension_mismatch(capsys):
    """Sync warns and aborts when embedding dimension changes."""
    db = _mock_db()
    call_count = [0]

    def query_side_effect(sql, *args, **kwargs):
        call_count[0] += 1
        if "content_chunks" in sql and "embedding" in sql:
            return [{"embedding": "[" + ",".join(["0.1"] * 384) + "]"}]
        if "slug" in sql and "content_hash" in sql:
            return []
        return []

    db.query.side_effect = query_side_effect

    provider = MagicMock()
    provider.dimension.return_value = 1536

    with tempfile.TemporaryDirectory() as tmp:
        vault = _make_vault(Path(tmp), {"page.md": "---\ntags: [concept]\n---\n\n# Page\n\nContent."})
        cmd_sync(db, vault, provider)

    err = capsys.readouterr().err
    assert "mismatch" in err.lower()
    # Should NOT have called INSERT (no upserts)
    insert_calls = [c for c in db.execute.call_args_list if "INSERT" in str(c)]
    assert len(insert_calls) == 0


def test_sync_no_abort_when_dim_matches(capsys):
    """Sync proceeds normally when dimensions match."""
    db = _mock_db()

    def query_side_effect(sql, *args, **kwargs):
        if "content_chunks" in sql and "embedding" in sql:
            return [{"embedding": "[" + ",".join(["0.1"] * 384) + "]"}]
        if "slug" in sql and "content_hash" in sql:
            return [{"slug": "page", "content_hash": "oldhash"}]
        return []

    db.query.side_effect = query_side_effect

    provider = MagicMock()
    provider.dimension.return_value = 384
    provider.embed_batch.return_value = [[0.1] * 384]

    with tempfile.TemporaryDirectory() as tmp:
        vault = _make_vault(Path(tmp), {"page.md": "---\ntags: [concept]\n---\n\n# Page\n\nContent."})
        cmd_sync(db, vault, provider)

    err = capsys.readouterr().err
    assert "mismatch" not in err.lower()
    # Should have proceeded with sync (batch was called for upserts)
    assert db.batch.call_count > 0


# ---------------------------------------------------------------------------
# Query expansion helper tests
# ---------------------------------------------------------------------------

def test_average_embeddings_basic():
    """Average of two orthogonal vectors."""
    result = _average_embeddings([[1.0, 0.0, 0.0], [0.0, 1.0, 0.0]])
    assert len(result) == 3
    assert abs(result[0] - 0.5) < 1e-9
    assert abs(result[1] - 0.5) < 1e-9
    assert abs(result[2] - 0.0) < 1e-9


def test_average_embeddings_single():
    """Average of a single vector is itself."""
    result = _average_embeddings([[0.3, 0.6, 0.9]])
    assert len(result) == 3
    assert abs(result[0] - 0.3) < 1e-9


def test_average_embeddings_empty():
    """Empty input returns empty list."""
    assert _average_embeddings([]) == []


def test_merge_query_results_dedup():
    """Merge keeps highest-scored chunk and sums scores."""
    r1 = [{"page_slug": "a", "score": 0.5, "chunk_text": "low"}]
    r2 = [{"page_slug": "a", "score": 0.8, "chunk_text": "high"}]
    merged = _merge_query_results([r1, r2])
    assert len(merged) == 1
    assert merged[0]["page_slug"] == "a"
    assert merged[0]["chunk_text"] == "high"
    assert abs(merged[0]["score"] - 1.3) < 1e-9


def test_merge_query_results_limit():
    """Merge limits to 20 results."""
    results = [[{"page_slug": f"p-{i}", "score": 0.1, "chunk_text": f"t{i}"}] for i in range(30)]
    merged = _merge_query_results(results)
    assert len(merged) == 20


# ---------------------------------------------------------------------------
# Query expansion integration tests
# ---------------------------------------------------------------------------

def test_cmd_query_expand_fast(capsys):
    """Fast expansion averages embeddings."""
    db = _mock_db()

    # Mock expansion to return original + 1 paraphrase
    with patch("index.expand_query", return_value=["test query", "alternative phrasing"]):
        provider = MagicMock()
        provider.dimension.return_value = 3
        provider.embed_batch.return_value = [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0]]

        db.query.return_value = [
            {"page_slug": "result", "chunk_index": 0, "chunk_source": "compiled_truth",
             "chunk_text": "Result content", "score": 0.8},
        ]

        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp)
            results = cmd_query(db, vault, provider, "test query", expand=True)

    assert len(results) >= 1
    # embed_batch should have been called with both queries
    provider.embed_batch.assert_called_once()
    call_args = provider.embed_batch.call_args[0][0]
    assert len(call_args) == 2

    err = capsys.readouterr().err
    assert "fast" in err.lower() or "paraphrase" in err.lower()


def test_cmd_query_expand_thorough(capsys):
    """Thorough expansion runs multiple queries and merges."""
    db = _mock_db()
    call_count = [0]

    def query_side_effect(sql, *args, **kwargs):
        # Return different results for different calls
        if "websearch_to_tsquery" in sql:
            call_count[0] += 1
            return [
                {"page_slug": f"page-{call_count[0]}", "chunk_index": 0,
                 "chunk_source": "compiled_truth", "chunk_text": f"Content {call_count[0]}",
                 "score": 0.5},
            ]
        # For staleness queries
        return []

    db.query.side_effect = query_side_effect

    with patch("index.expand_query", return_value=["query1", "query2"]):
        provider = NullProvider()

        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp)
            results = cmd_query(db, vault, provider, "test query", expand_thorough=True)

    # Should have results from multiple queries
    assert len(results) >= 1

    err = capsys.readouterr().err
    assert "thorough" in err.lower() or "paraphrase" in err.lower()


def test_cmd_query_no_expand(capsys):
    """Without expand flags, no expansion happens."""
    db = _mock_db()
    db.query.return_value = [
        {"page_slug": "alpha", "chunk_index": None, "chunk_source": "compiled_truth",
         "chunk_text": "Alpha content", "score": 0.75},
    ]

    with patch("index.expand_query") as mock_expand:
        provider = NullProvider()
        with tempfile.TemporaryDirectory() as tmp:
            results = cmd_query(db, Path(tmp), provider, "test")

    mock_expand.assert_not_called()


def test_cmd_query_thorough_takes_precedence(capsys):
    """expand_thorough takes precedence over expand."""
    db = _mock_db()

    def query_side_effect(sql, *args, **kwargs):
        if "websearch_to_tsquery" in sql:
            return [{"page_slug": "p1", "chunk_index": 0,
                      "chunk_source": "compiled_truth", "chunk_text": "text",
                      "score": 0.5}]
        return []

    db.query.side_effect = query_side_effect

    with patch("index.expand_query", return_value=["q1", "q2"]) as mock_expand:
        provider = NullProvider()
        with tempfile.TemporaryDirectory() as tmp:
            results = cmd_query(db, Path(tmp), provider, "test",
                                expand=True, expand_thorough=True)

    err = capsys.readouterr().err
    assert "thorough" in err.lower()


# ---------------------------------------------------------------------------
# Batch transaction tests
# ---------------------------------------------------------------------------

def test_dbclient_batch_method_exists():
    """Batch method exists on DbClient with correct signature."""
    assert hasattr(DbClient, 'batch')
    import inspect
    sig = inspect.signature(DbClient.batch)
    params = list(sig.parameters.keys())
    assert "self" in params
    assert "statements" in params


def test_upsert_page_uses_batch():
    """_upsert_page should call db.batch() instead of individual executes."""
    db = _mock_db()
    db.batch = MagicMock(return_value=[])
    provider = NullProvider()

    page = WikiPage(
        slug="test-page",
        path=Path("/tmp/test-page.md"),
        title="Test Page",
        page_type="concept",
        compiled_truth="Some content about testing.",
        timeline="",
        frontmatter={"tags": ["concept"]},
        content_hash="abc123",
        raw_content="---\ntags: [concept]\n---\n\n# Test Page\n\nSome content about testing.",
        links=[LinkRef(target="other-page", link_type="references")],
        tags=["concept"],
    )
    _upsert_page(db, page, provider, use_vectors=False)

    # Should have called batch once with multiple statements
    db.batch.assert_called_once()
    statements = db.batch.call_args[0][0]
    # At minimum: upsert page, delete chunks, insert chunk(s), delete links, insert link, delete tags, insert tag
    assert len(statements) >= 3
    # First statement should be the page upsert
    assert "INSERT INTO pages" in statements[0][0]
    # Should not have called execute directly for page data
    db.execute.assert_not_called()


def test_cmd_rebuild_no_begin_commit():
    """cmd_rebuild should not call begin/commit — batch handles transactions."""
    db = _mock_db()
    db.batch = MagicMock(return_value=[])
    provider = NullProvider()

    with tempfile.TemporaryDirectory() as tmp:
        vault = _make_vault(
            Path(tmp),
            {"page.md": "---\ntags: [concept]\n---\n\n# Page\n\nContent."},
        )
        cmd_rebuild(db, vault, provider)

    db.begin.assert_not_called()
    db.commit.assert_not_called()
    db.rollback.assert_not_called()


# ---------------------------------------------------------------------------
# Symbol outline parsing + code_symbols population (M9)
# ---------------------------------------------------------------------------

def test_parse_symbols_outline_wellformed():
    section = "## Symbols\n\n- login (function, line 40)\n- User (class, line 12)\n"
    assert _parse_symbols_outline(section) == [
        ("login", "function", 40),
        ("User", "class", 12),
    ]


def test_parse_symbols_outline_dotted_import():
    # Import names keep dots (_normalize_import_name strips quotes/brackets, not dots),
    # so the permissive name capture must not drop them.
    section = "## Symbols\n\n- os.path (import, line 3)\n"
    assert _parse_symbols_outline(section) == [("os.path", "import", 3)]


def test_parse_symbols_outline_ignores_malformed():
    section = (
        "## Symbols\n\n"
        "- login (function, line 40)\n"
        "- foo\n"                       # no (kind, line N) tail
        "just prose here\n"
        "- bar (function)\n"            # missing line
    )
    assert _parse_symbols_outline(section) == [("login", "function", 40)]


def test_parse_symbols_outline_no_section():
    assert _parse_symbols_outline("# Title\n\nNo symbols section here.") == []


def test_parse_symbols_outline_stops_at_next_section():
    """Guard the ## Symbols section boundary against a greedy-regex regression: a
    symbol-shaped line in a LATER section must be excluded (full codewiki layout)."""
    body = (
        "Defines 1 function(s).\n\n"
        "## Symbols\n\n"
        "- os.path (import, line 3)\n"
        "- login (function, line 40)\n\n"
        "## Dependencies Out\n\n"
        "- [[mod-x]] (imports)\n\n"
        "## Dependencies In\n\n"
        "- caller (references)\n\n"
        "## Rank\n\n"
        "- decoy (function, line 999)\n"   # symbol-shaped but outside ## Symbols → excluded
    )
    assert _parse_symbols_outline(body) == [
        ("os.path", "import", 3),
        ("login", "function", 40),
    ]


def _symbol_page(source_path=None, body="## Symbols\n\n- login (function, line 40)\n"):
    fm = {"tags": ["source"], "type": "code"}
    if source_path is not None:
        fm["source_path"] = source_path
    return WikiPage(
        slug="mod-a-b",
        path=Path("/tmp/mod-a-b.md"),
        title="a/b.py",
        page_type="code",
        compiled_truth=body,
        timeline="",
        frontmatter=fm,
        content_hash="h",
        raw_content="---\n---\n\n" + body,
        links=[],
        tags=["source"],
    )


def test_upsert_page_populates_code_symbols():
    db = _mock_db()
    db.batch = MagicMock(return_value=[])
    _upsert_page(db, _symbol_page(source_path="a/b.py"), NullProvider(), use_vectors=False)

    statements = db.batch.call_args[0][0]
    sqls = [s[0] for s in statements]
    assert any("DELETE FROM code_symbols WHERE page_slug = $1" in s for s in sqls)
    inserts = [s for s in statements if "INSERT INTO code_symbols" in s[0]]
    assert len(inserts) == 1
    assert inserts[0][1] == ["mod-a-b", "a/b.py", "login", "function", 40]


def test_upsert_page_no_source_path_deletes_but_no_insert():
    db = _mock_db()
    db.batch = MagicMock(return_value=[])
    # A plain doc page with no source_path — the DELETE always runs, but no INSERT.
    _upsert_page(db, _symbol_page(source_path=None), NullProvider(), use_vectors=False)

    statements = db.batch.call_args[0][0]
    sqls = [s[0] for s in statements]
    assert any("DELETE FROM code_symbols WHERE page_slug = $1" in s for s in sqls)
    assert not any("INSERT INTO code_symbols" in s for s in sqls)


# ---------------------------------------------------------------------------
# query --symbol CLI (M9)
# ---------------------------------------------------------------------------

def test_main_symbol_path_calls_cmd_symbol(tmp_path, capsys):
    """AC-6(i): --symbol runs the symbol path (not cmd_query), skips get_provider, JSON parses."""
    vault = _make_vault(tmp_path, {"a.md": "---\ntags: [source]\n---\n\n# A\n"})
    argv = ["index.py", "query", str(vault), "--symbol", "login",
            "--kind", "function", "--json"]
    import index
    provider_spy = MagicMock()
    rows = [{"page_slug": "p", "file_path": "a/b.py",
             "name": "login", "kind": "function", "line": 40}]
    with patch.object(sys, "argv", argv), \
         patch("index.get_db_client", return_value=_mock_db()), \
         patch("index.get_provider", provider_spy), \
         patch("index.search_symbol_rows", return_value=rows) as mock_ss, \
         patch("index.cmd_query") as mock_cq:
        index.main()

    mock_ss.assert_called_once()
    call_args, call_kwargs = mock_ss.call_args
    assert "login" in call_args or call_kwargs.get("name") == "login"
    assert call_kwargs.get("kind") == "function"
    provider_spy.assert_not_called()   # pure SQL lookup — no embedding model
    mock_cq.assert_not_called()        # not the hybrid path
    # AC-6(i): --json output parses to the list of {file_path, line, kind, ...}
    parsed = json.loads(capsys.readouterr().out)
    assert parsed == rows


@pytest.mark.parametrize("extra", [
    ["--type", "code"], ["--tag", "source"], ["--expand"], ["--expand-thorough"],
])
def test_main_symbol_rejects_hybrid_flags(tmp_path, extra):
    """The hybrid-only flags are an error with --symbol (not silently ignored)."""
    vault = _make_vault(tmp_path, {"a.md": "---\ntags: [source]\n---\n\n# A\n"})
    argv = ["index.py", "query", str(vault), "--symbol", "login"] + extra
    import index
    with patch.object(sys, "argv", argv), \
         patch("index.get_db_client", return_value=_mock_db()):
        with pytest.raises(SystemExit):
            index.main()


def test_main_symbol_and_query_mutually_exclusive(tmp_path):
    """AC-6(ii): a positional query AND --symbol is an error."""
    vault = _make_vault(tmp_path, {"a.md": "---\ntags: [source]\n---\n\n# A\n"})
    argv = ["index.py", "query", str(vault), "q", "--symbol", "login"]
    import index
    with patch.object(sys, "argv", argv), \
         patch("index.get_db_client", return_value=_mock_db()):
        with pytest.raises(SystemExit):
            index.main()


def test_main_query_requires_query_or_symbol(tmp_path):
    """AC-6(ii): neither a positional query nor --symbol is an error."""
    vault = _make_vault(tmp_path, {"a.md": "---\ntags: [source]\n---\n\n# A\n"})
    argv = ["index.py", "query", str(vault)]
    import index
    with patch.object(sys, "argv", argv), \
         patch("index.get_db_client", return_value=_mock_db()):
        with pytest.raises(SystemExit):
            index.main()


def test_main_kind_requires_symbol(tmp_path):
    """AC-6(ii): --kind without --symbol is an error."""
    vault = _make_vault(tmp_path, {"a.md": "---\ntags: [source]\n---\n\n# A\n"})
    argv = ["index.py", "query", str(vault), "q", "--kind", "function"]
    import index
    with patch.object(sys, "argv", argv), \
         patch("index.get_db_client", return_value=_mock_db()):
        with pytest.raises(SystemExit):
            index.main()


def test_cmd_symbol_empty_graceful(capsys):
    """AC-7: no rows -> clean message, exit 0, no crash."""
    from index import cmd_symbol
    with patch("index.search_symbol_rows", return_value=[]):
        cmd_symbol(_mock_db(), "nope")
    assert "No symbols found" in capsys.readouterr().out


def test_cmd_symbol_prints_file_line(capsys):
    from index import cmd_symbol
    with patch("index.search_symbol_rows",
               return_value=[{"page_slug": "p", "file_path": "a/b.py",
                              "name": "login", "kind": "function", "line": 40}]):
        cmd_symbol(_mock_db(), "login")
    out = capsys.readouterr().out
    assert "a/b.py:40" in out
    assert "login" in out
