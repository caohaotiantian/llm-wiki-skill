#!/usr/bin/env python3
"""Tests for graph.py."""

import sys
import os
import json

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "llm-wiki", "scripts"))

import networkx as nx

from graph import (
    build_graph,
    find_neighbors,
    find_shortest_path,
    compute_centrality,
    detect_communities,
    find_orphans,
    graph_stats,
    export_html,
)


def _make_wiki(tmp_path):
    """Create a small wiki with typed links for testing."""
    wiki = tmp_path / "wiki"
    wiki.mkdir()

    (wiki / "concept-a.md").write_text(
        '''---
tags: [concept]
title: Concept A
links:
  - {target: "concept-b", type: "references"}
  - {target: "entity-x", type: "depends_on"}
---

# Concept A

Content about concept A with [[concept-b]] reference.
'''
    )

    (wiki / "concept-b.md").write_text(
        '''---
tags: [concept]
title: Concept B
links:
  - {target: "concept-a", type: "references"}
---

# Concept B

Content about concept B.
'''
    )

    (wiki / "entity-x.md").write_text(
        '''---
tags: [entity]
title: Entity X
links:
  - {target: "concept-a", type: "mentions"}
---

# Entity X

An entity page.
'''
    )

    (wiki / "orphan.md").write_text(
        '''---
tags: [concept]
title: Orphan Page
---

# Orphan

No links at all.
'''
    )

    return tmp_path


def test_build_graph(tmp_path):
    vault = _make_wiki(tmp_path)
    g = build_graph(vault)
    assert g.number_of_nodes() >= 3
    assert g.number_of_edges() >= 3


def test_find_neighbors(tmp_path):
    vault = _make_wiki(tmp_path)
    g = build_graph(vault)
    neighbors = find_neighbors(g, "concept-a", depth=1)
    slugs = [n["slug"] for n in neighbors]
    assert "concept-b" in slugs
    assert "entity-x" in slugs


def test_find_neighbors_depth2(tmp_path):
    vault = _make_wiki(tmp_path)
    g = build_graph(vault)
    neighbors = find_neighbors(g, "concept-a", depth=2)
    assert len(neighbors) >= 2


def test_find_shortest_path(tmp_path):
    vault = _make_wiki(tmp_path)
    g = build_graph(vault)
    path = find_shortest_path(g, "entity-x", "concept-b")
    assert path is not None
    assert len(path) >= 2


def test_find_shortest_path_no_path(tmp_path):
    vault = _make_wiki(tmp_path)
    g = build_graph(vault)
    path = find_shortest_path(g, "orphan", "concept-a")
    assert path is None or len(path) == 0


def test_compute_centrality(tmp_path):
    vault = _make_wiki(tmp_path)
    g = build_graph(vault)
    ranking = compute_centrality(g, metric="degree", limit=10)
    assert len(ranking) > 0
    assert all("slug" in r and "score" in r for r in ranking)


@pytest.mark.requires_scipy
def test_compute_centrality_pagerank(tmp_path):
    vault = _make_wiki(tmp_path)
    g = build_graph(vault)
    ranking = compute_centrality(g, metric="pagerank", limit=10)
    assert len(ranking) > 0


def test_detect_communities(tmp_path):
    vault = _make_wiki(tmp_path)
    g = build_graph(vault)
    communities = detect_communities(g)
    assert isinstance(communities, list)
    assert len(communities) >= 1


def test_find_orphans(tmp_path):
    vault = _make_wiki(tmp_path)
    g = build_graph(vault)
    orphans = find_orphans(g)
    assert "orphan" in orphans


def test_graph_stats(tmp_path):
    vault = _make_wiki(tmp_path)
    g = build_graph(vault)
    stats = graph_stats(g)
    assert "nodes" in stats
    assert "edges" in stats
    assert stats["nodes"] >= 3


def test_export_html(tmp_path):
    vault = _make_wiki(tmp_path)
    g = build_graph(vault)
    html = export_html(g)
    assert "cytoscape" in html.lower()
    assert "concept-a" in html
    assert "<html" in html.lower()


def test_build_graph_empty(tmp_path):
    wiki = tmp_path / "wiki"
    wiki.mkdir()
    g = build_graph(tmp_path)
    assert g.number_of_nodes() == 0


def _make_typed_digraph():
    g = nx.DiGraph()
    g.add_nodes_from(["a", "b", "c", "d"])
    g.add_edge("a", "b", link_types=["depends_on"])
    g.add_edge("a", "c", link_types=["references"])
    g.add_edge("d", "a", link_types=["depends_on"])
    return g


def test_neighbors_link_type_and_direction():
    g = _make_typed_digraph()

    out_depends = find_neighbors(g, "a", direction="out", link_types={"depends_on"})
    assert {n["slug"] for n in out_depends} == {"b"}

    in_depends = find_neighbors(g, "a", direction="in", link_types={"depends_on"})
    assert {n["slug"] for n in in_depends} == {"d"}

    out_all = find_neighbors(g, "a", direction="out")
    assert {n["slug"] for n in out_all} == {"b", "c"}


def test_neighbors_default_unchanged():
    g = _make_typed_digraph()

    result = find_neighbors(g, "a")
    assert {(n["slug"], n["distance"], n["link_type"]) for n in result} == {
        ("d", 1, "depends_on"),
        ("c", 1, "references"),
        ("b", 1, "depends_on"),
    }


def _make_multitype_wiki(tmp_path):
    """A wiki where one page links the same target under two different types."""
    wiki = tmp_path / "wiki"
    wiki.mkdir()

    (wiki / "alpha.md").write_text(
        '''---
tags: [concept]
title: Alpha
links:
  - {target: "beta", type: "references"}
  - {target: "beta", type: "depends_on"}
  - {target: "gamma", type: "references"}
---

# Alpha
'''
    )
    (wiki / "beta.md").write_text("---\ntags: [concept]\ntitle: Beta\n---\n\n# Beta\n")
    (wiki / "gamma.md").write_text("---\ntags: [concept]\ntitle: Gamma\n---\n\n# Gamma\n")
    return tmp_path


def test_parallel_typed_edges_both_queryable(tmp_path):
    """alpha declares beta under BOTH references and depends_on; neither is lost."""
    vault = _make_multitype_wiki(tmp_path)
    g = build_graph(vault)

    refs = {n["slug"] for n in find_neighbors(g, "alpha", direction="out", link_types={"references"})}
    deps = {n["slug"] for n in find_neighbors(g, "alpha", direction="out", link_types={"depends_on"})}

    # beta is reachable under EITHER declared type (the bug dropped one).
    assert "beta" in refs
    assert "beta" in deps
    # gamma is references-only, so the type filter still discriminates.
    assert "gamma" in refs
    assert "gamma" not in deps


def test_parallel_typed_edges_single_type_unchanged(tmp_path):
    """A target linked under a single type still reports that one type verbatim."""
    vault = _make_multitype_wiki(tmp_path)
    g = build_graph(vault)

    gamma = [n for n in find_neighbors(g, "alpha", direction="out") if n["slug"] == "gamma"]
    assert gamma and gamma[0]["link_type"] == "references"
