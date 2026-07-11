#!/usr/bin/env python3
"""Tests for code_symbols.py deterministic symbol extraction and outline."""

import json
import os
import shutil
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "llm-wiki", "scripts"))

import code_symbols


@pytest.mark.requires_tree_sitter
def test_extract_symbols_python(tmp_path):
    src = tmp_path / "sample.py"
    src.write_text(
        "import os\n"
        "\n"
        "def greet():\n"
        "    return \"hi\"\n"
        "\n"
        "class Greeter:\n"
        "    def hi(self):\n"
        "        return \"hi\"\n",
        encoding="utf-8",
    )

    symbols = code_symbols.extract_symbols(str(src))
    by_name = {s.name: s for s in symbols}

    assert {(s.name, s.kind) for s in symbols} == {
        ("os", "import"),
        ("greet", "function"),
        ("Greeter", "class"),
        ("hi", "method"),
    }
    assert by_name["os"].kind == "import"
    assert by_name["os"].line == 1
    # `hi` is a method (nested in a class), NOT a bare function.
    assert by_name["hi"].kind == "method"
    assert by_name["greet"].kind == "function"


@pytest.mark.requires_tree_sitter
def test_extract_symbols_multilang(tmp_path):
    js = tmp_path / "sample.js"
    js.write_text(
        "function greet() {}\n"
        "class Greeter {}\n",
        encoding="utf-8",
    )
    js_pairs = {(s.name, s.kind) for s in code_symbols.extract_symbols(str(js))}
    assert ("greet", "function") in js_pairs
    assert ("Greeter", "class") in js_pairs

    go = tmp_path / "sample.go"
    go.write_text(
        "package main\n"
        "\n"
        "func greet() {}\n"
        "\n"
        "type Greeter struct {}\n",
        encoding="utf-8",
    )
    go_pairs = {(s.name, s.kind) for s in code_symbols.extract_symbols(str(go))}
    assert ("greet", "function") in go_pairs
    assert ("Greeter", "class") in go_pairs


@pytest.mark.requires_tree_sitter
def test_symbols_outline_deterministic(tmp_path):
    src = tmp_path / "sample.py"
    src.write_text(
        "import os\n"
        "\n"
        "def greet():\n"
        "    return \"hi\"\n"
        "\n"
        "class Greeter:\n"
        "    def hi(self):\n"
        "        return \"hi\"\n",
        encoding="utf-8",
    )
    symbols = code_symbols.extract_symbols(str(src))

    out = code_symbols.symbols_outline(symbols)

    assert "## Symbols" in out
    assert "greet" in out and "function" in out
    # Byte-identical regardless of input ordering (stable, deterministic order).
    assert out == code_symbols.symbols_outline(symbols)
    assert out == code_symbols.symbols_outline(list(reversed(symbols)))


@pytest.mark.requires_tree_sitter
def test_unknown_language_safe(tmp_path):
    txt = tmp_path / "notes.txt"
    txt.write_text("just some prose, no code here\n", encoding="utf-8")
    assert code_symbols.extract_symbols(str(txt)) == []

    empty = tmp_path / "empty.py"
    empty.write_text("x = 1\n", encoding="utf-8")
    assert code_symbols.extract_symbols(str(empty)) == []


@pytest.mark.requires_tree_sitter
def test_go_receiver_methods(tmp_path):
    src = tmp_path / "sample.go"
    src.write_text(
        "package main\n"
        "\n"
        "func (r *R) Method() {}\n"
        "\n"
        "func Free() {}\n",
        encoding="utf-8",
    )
    by_name = {s.name: s for s in code_symbols.extract_symbols(str(src))}
    assert by_name["Method"].kind == "method"
    assert by_name["Method"].line == 3
    assert by_name["Free"].kind == "function"
    assert by_name["Free"].line == 5


@pytest.mark.requires_tree_sitter
def test_js_arrow_functions(tmp_path):
    src = tmp_path / "sample.js"
    src.write_text(
        "const App = () => {}\n"
        "export const f = (x) => x\n"
        "const g = function () {}\n"
        "const n = 5\n",
        encoding="utf-8",
    )
    by_name = {s.name: s for s in code_symbols.extract_symbols(str(src))}
    assert by_name["App"].kind == "function"
    assert by_name["App"].line == 1
    assert by_name["f"].kind == "function"
    assert by_name["f"].line == 2
    assert by_name["g"].kind == "function"
    assert "n" not in by_name


@pytest.mark.requires_tree_sitter
def test_ts_arrow_functions(tmp_path):
    ts_src = tmp_path / "sample.ts"
    ts_src.write_text(
        "const App = () => {}\n"
        "export const f = (x): number => x\n"
        "const g = function () {}\n",
        encoding="utf-8",
    )
    by_name = {s.name: s for s in code_symbols.extract_symbols(str(ts_src))}
    assert by_name["App"].kind == "function"
    assert by_name["App"].line == 1
    assert by_name["f"].kind == "function"
    assert by_name["g"].kind == "function"

    tsx_src = tmp_path / "sample.tsx"
    tsx_src.write_text(
        "const App = () => <div/>\n"
        "export const f = (x) => x\n",
        encoding="utf-8",
    )
    tsx_by_name = {s.name: s for s in code_symbols.extract_symbols(str(tsx_src))}
    assert tsx_by_name["App"].kind == "function"
    assert tsx_by_name["App"].line == 1
    assert tsx_by_name["f"].kind == "function"


@pytest.mark.requires_tree_sitter
def test_python_aliased_import(tmp_path):
    src = tmp_path / "sample.py"
    src.write_text(
        "import numpy as np\n"
        "import os\n"
        "from a.b import c\n",
        encoding="utf-8",
    )
    by_name = {s.name: s for s in code_symbols.extract_symbols(str(src))}
    assert by_name["numpy"].kind == "import"
    assert by_name["numpy"].line == 1
    assert by_name["os"].kind == "import"
    # The real module name is captured, not the alias.
    assert "np" not in by_name


@pytest.mark.requires_tree_sitter
def test_cpp_out_of_line_member(tmp_path):
    src = tmp_path / "sample.cpp"
    src.write_text(
        "void Widget::declared() {}\n"
        "void freefn() {}\n",
        encoding="utf-8",
    )
    by_name = {s.name: s for s in code_symbols.extract_symbols(str(src))}
    assert by_name["Widget::declared"].kind == "function"
    assert by_name["Widget::declared"].line == 1
    assert by_name["freefn"].kind == "function"


@pytest.mark.requires_tree_sitter
def test_nested_function_not_method(tmp_path):
    src = tmp_path / "sample.py"
    src.write_text(
        "class C:\n"
        "    def m(self):\n"
        "        def inner():\n"
        "            return 1\n"
        "        return inner\n",
        encoding="utf-8",
    )
    by_name = {s.name: s for s in code_symbols.extract_symbols(str(src))}
    assert by_name["m"].kind == "method"
    # A closure nested inside a method is a function, not a method.
    assert by_name["inner"].kind == "function"
    assert by_name["inner"].line == 3


@pytest.mark.requires_tree_sitter
def test_java_constructor(tmp_path):
    src = tmp_path / "Widget.java"
    src.write_text(
        "class Widget {\n"
        "    Widget() {}\n"
        "    void run() {}\n"
        "}\n",
        encoding="utf-8",
    )
    symbols = code_symbols.extract_symbols(str(src))
    pairs = {(s.name, s.kind) for s in symbols}
    assert ("Widget", "class") in pairs
    assert ("Widget", "method") in pairs
    assert ("run", "method") in pairs
    ctor = next(s for s in symbols if s.name == "Widget" and s.kind == "method")
    assert ctor.line == 2


@pytest.mark.requires_tree_sitter
def test_ruby_singleton_method(tmp_path):
    src = tmp_path / "sample.rb"
    src.write_text(
        "module M\n"
        "  def inst\n"
        "  end\n"
        "  def self.cls\n"
        "  end\n"
        "end\n",
        encoding="utf-8",
    )
    by_name = {s.name: s for s in code_symbols.extract_symbols(str(src))}
    assert by_name["cls"].kind == "method"
    assert by_name["cls"].line == 4
    # A def inside a module classifies as a method (module is class-like).
    assert by_name["inst"].kind == "method"
    assert by_name["M"].kind == "class"


@pytest.mark.requires_tree_sitter
def test_rust_trait_signature(tmp_path):
    src = tmp_path / "sample.rs"
    src.write_text(
        "trait T {\n"
        "    fn required(&self);\n"
        "    fn provided(&self) {}\n"
        "}\n",
        encoding="utf-8",
    )
    by_name = {s.name: s for s in code_symbols.extract_symbols(str(src))}
    # A body-less trait method signature is captured.
    assert by_name["required"].kind == "method"
    assert by_name["required"].line == 2
    assert by_name["provided"].kind == "method"
    assert by_name["T"].kind == "class"


@pytest.mark.requires_tree_sitter
def test_parse_once(tmp_path, monkeypatch):
    src = tmp_path / "sample.py"
    src.write_text(
        "import os\n"
        "\n"
        "def greet():\n"
        "    return \"hi\"\n"
        "\n"
        "class Greeter:\n"
        "    def hi(self):\n"
        "        return \"hi\"\n",
        encoding="utf-8",
    )

    counter = [0]
    real_get_parser = code_symbols.get_parser

    class _CountingParser:
        def __init__(self, real):
            self._real = real

        def parse(self, *args, **kwargs):
            counter[0] += 1
            return self._real.parse(*args, **kwargs)

        def __getattr__(self, name):
            return getattr(self._real, name)

    def counting_get_parser(lang):
        return _CountingParser(real_get_parser(lang))

    monkeypatch.setattr(code_symbols, "get_parser", counting_get_parser)

    code_symbols.extract_symbols(str(src))

    assert counter[0] == 1


def test_pagerank_scipy_free():
    # Out-edges point referencer -> definer, so A <- B, A <- C, B <- C means:
    # B -> A, C -> A, C -> B. A is referenced by B and C, B by C, C by nobody;
    # A is a dangling node (references nothing) so its mass must be redistributed.
    adjacency = {
        "A": [],
        "B": ["A"],
        "C": ["A", "B"],
    }

    scores = code_symbols.pagerank(adjacency)

    assert set(scores) == {"A", "B", "C"}
    assert all(v > 0 for v in scores.values())
    # Dangling mass handled -> a proper distribution summing to 1.0.
    assert abs(sum(scores.values()) - 1.0) < 1e-9
    # A (most-referenced) ranks highest; the full order is A > B > C.
    assert scores["A"] == max(scores.values())
    assert scores["A"] > scores["B"] > scores["C"]


def _write_repomap_fixture(root):
    (root / "a.py").write_text("def helper():\n    return 1\n", encoding="utf-8")
    (root / "b.py").write_text(
        "from a import helper\n\ndef use():\n    return helper()\n",
        encoding="utf-8",
    )
    (root / "c.py").write_text("x = 1\n", encoding="utf-8")


@pytest.mark.requires_tree_sitter
def test_build_repomap_graph(tmp_path):
    _write_repomap_fixture(tmp_path)

    repomap = code_symbols.build_repomap(str(tmp_path))

    # b.py calls helper(), a.py defines it -> edge b.py -> a.py.
    assert ("b.py", "a.py") in repomap["edges"]
    assert set(repomap["ranks"]) == {"a.py", "b.py", "c.py"}
    assert all(v > 0 for v in repomap["ranks"].values())
    assert abs(sum(repomap["ranks"].values()) - 1.0) < 1e-9
    # a.py (a referenced definer) outranks the isolated c.py.
    assert repomap["ranks"]["a.py"] > repomap["ranks"]["c.py"]


@pytest.mark.requires_tree_sitter
def test_repomap_cli_json(tmp_path, capsys):
    _write_repomap_fixture(tmp_path)

    code_symbols.main([str(tmp_path), "repomap", "--json"])
    data = json.loads(capsys.readouterr().out)

    edges = {(e["from"], e["to"]) for e in data["edges"]}
    assert ("b.py", "a.py") in edges

    ranked_files = [r["file"] for r in data["ranked"]]
    assert set(ranked_files) == {"a.py", "b.py", "c.py"}

    rank_of = {r["file"]: r["rank"] for r in data["ranked"]}
    assert rank_of["a.py"] > rank_of["c.py"]


@pytest.mark.requires_tree_sitter
def test_repomap_parses_each_file_once(tmp_path, monkeypatch):
    _write_repomap_fixture(tmp_path)

    counter = [0]
    real_get_parser = code_symbols.get_parser

    class _CountingParser:
        def __init__(self, real):
            self._real = real

        def parse(self, *args, **kwargs):
            counter[0] += 1
            return self._real.parse(*args, **kwargs)

        def __getattr__(self, name):
            return getattr(self._real, name)

    def counting_get_parser(lang):
        return _CountingParser(real_get_parser(lang))

    monkeypatch.setattr(code_symbols, "get_parser", counting_get_parser)

    code_symbols.build_repomap(str(tmp_path))

    # 3 source files, each parsed exactly once (def AND ref queries share one tree).
    assert counter[0] <= 3
    assert counter[0] == 3


@pytest.mark.requires_tree_sitter
def test_import_bindings(tmp_path):
    py = tmp_path / "m.py"
    py.write_text(
        "from util import helper\n"
        "from util import helper as h\n"
        "import util as u\n"
        "from .util import x\n",
        encoding="utf-8",
    )
    bindings = code_symbols.import_bindings(str(py))

    assert bindings["helper"] == {"module": "util", "orig": "helper", "kind": "named"}
    # `as h` — the local name is aliased but the ORIGINAL definition name is preserved.
    assert bindings["h"] == {"module": "util", "orig": "helper", "kind": "named"}
    assert bindings["u"] == {"module": "util", "orig": None, "kind": "module"}
    # `from .util import x` — leading dot preserved, kind relative, orig is the name.
    assert bindings["x"] == {"module": ".util", "orig": "x", "kind": "relative"}

    ts = tmp_path / "m.ts"
    ts.write_text("import {helper} from './util';\n", encoding="utf-8")
    ts_bindings = code_symbols.import_bindings(str(ts))
    assert ts_bindings["helper"] == {
        "module": "./util",
        "orig": "helper",
        "kind": "named",
    }


def test_resolve_module():
    repo_index = {
        "util.py",
        "util.ts",
        "util.tsx",
        "util.js",
        "pkg/mod.py",
        "pkg/mod/__init__.py",
        "pkg/util.py",
        "src/svc.py",
        "src/util.py",
    }
    resolve = code_symbols.resolve_module

    # Absolute dotted -> mod.py.
    assert resolve("util", "a.py", repo_index) == "util.py"
    # Module-file precedence over package __init__.
    assert resolve("pkg.mod", "a.py", repo_index) == "pkg/mod.py"
    # JS/TS relative specifier precedence: .ts > .tsx > .js.
    assert resolve("./util", "a.ts", repo_index) == "util.ts"
    # Python relative import resolves against the referrer's directory.
    assert resolve(".util", "pkg/b.py", repo_index) == "pkg/util.py"
    # Source-root search: repo-root tried BEFORE src/, so a name present in both
    # resolves at the repo root.
    assert resolve("util", "a.py", repo_index) == "util.py"
    # Src-layout: absent at repo root, found under src/.
    assert resolve("svc", "app.py", repo_index) == "src/svc.py"
    # Stdlib / absent module -> None (no edge; falls back to name-based).
    assert resolve("os", "a.py", repo_index) is None
    # A bare-dot relative import (`from . import x`) refers to the package itself:
    # it resolves to the package __init__.py, never a sibling `pkg.py` module file.
    assert resolve(".", "pkg/b.py", {"pkg.py", "pkg/__init__.py"}) == "pkg/__init__.py"


@pytest.mark.requires_tree_sitter
def test_import_bindings_unaliased_dotted(tmp_path):
    # `import a.b.c` binds the head name `a`, which denotes package `a` — so the
    # recorded module is the head `a` (not the full dotted path), so a later `a.foo()`
    # resolves to package `a`, not `a/b/c.py`.
    src = tmp_path / "m.py"
    src.write_text("import a.b.c\n", encoding="utf-8")
    b = code_symbols.import_bindings(str(src))
    assert b["a"] == {"module": "a", "orig": None, "kind": "module"}


@pytest.mark.requires_tree_sitter
def test_qualified_call_pairing():
    # Nested-argument call: three single-identifier-receiver qualified calls. The
    # M4 extractor pairs obj/attr via QueryCursor.matches() (per-match grouping),
    # so the pair set is deterministic. A .captures()-index implementation permutes
    # @obj/@attr independently and mis-pairs to {(a,foo),(b,baz),(c,bar)} — it fails.
    tree = code_symbols.get_parser("python").parse(b"a.foo(b.bar(), c.baz())\n")
    bare, qualified = code_symbols._m4_references_from_tree(tree, "python")
    assert qualified == {("a", "foo"), ("b", "bar"), ("c", "baz")}
    assert bare == set()


def _write_collision_repo(root):
    (root / "a.py").write_text(
        "def helper():\n    return 1\n\n\ndef other():\n    return 2\n",
        encoding="utf-8",
    )
    (root / "dup.py").write_text("def helper():\n    return 3\n", encoding="utf-8")
    (root / "b.py").write_text(
        "from a import helper\n\n\ndef use():\n    return helper()\n",
        encoding="utf-8",
    )
    (root / "q.py").write_text(
        "import a\nimport dup\n\n\ndef use():\n    a.other()\n    dup.helper()\n",
        encoding="utf-8",
    )


@pytest.mark.requires_tree_sitter
def test_codegraph_resolves_and_beats_collision(tmp_path):
    _write_collision_repo(tmp_path)

    result = code_symbols.build_codegraph(str(tmp_path))

    resolved = {
        (src, dst)
        for src, dst, kind, res in result["edges"]
        if kind == "references" and res == "resolved"
    }
    # from a import helper -> b resolves to a; import a/dup with a.other()/dup.helper()
    # -> q resolves to a and dup. The import binding beats the helper name collision.
    assert resolved == {("b.py", "a.py"), ("q.py", "a.py"), ("q.py", "dup.py")}
    all_pairs = {(src, dst) for src, dst, _kind, _res in result["edges"]}
    assert ("b.py", "dup.py") not in all_pairs


@pytest.mark.requires_tree_sitter
def test_name_based_fallback_recall(tmp_path):
    (tmp_path / "a.py").write_text(
        "def helper():\n    return 1\n\n\ndef other():\n    return 2\n",
        encoding="utf-8",
    )
    (tmp_path / "dup.py").write_text("def helper():\n    return 3\n", encoding="utf-8")
    (tmp_path / "e.py").write_text("def zzz():\n    return 4\n", encoding="utf-8")
    (tmp_path / "c.py").write_text(
        "def use():\n    helper()\n    thing.zzz()\n",
        encoding="utf-8",
    )

    result = code_symbols.build_codegraph(str(tmp_path))

    name_based = {
        (src, dst)
        for src, dst, kind, res in result["edges"]
        if kind == "references" and res == "name_based"
    }
    # An un-imported bare helper() links BOTH definers (name-based recall preserved).
    assert ("c.py", "a.py") in name_based
    assert ("c.py", "dup.py") in name_based
    # A qualified thing.zzz() whose receiver `thing` is not a module binding keys the
    # name-based fallback on the attribute zzz -> its sole definer e.py.
    assert ("c.py", "e.py") in name_based
    resolved = {
        (src, dst)
        for src, dst, kind, res in result["edges"]
        if kind == "references" and res == "resolved"
    }
    assert resolved == set()


@pytest.mark.requires_tree_sitter
def test_typed_edges_and_diagnostic(tmp_path):
    _write_collision_repo(tmp_path)

    result = code_symbols.build_codegraph(str(tmp_path))
    edges = result["edges"]

    # b.py both imports a.py (from a import helper) AND references it (helper()).
    kinds_ba = {kind for src, dst, kind, _res in edges if (src, dst) == ("b.py", "a.py")}
    assert "imports" in kinds_ba
    assert "references" in kinds_ba
    depends_ba = [
        e for e in edges if e[0] == "b.py" and e[1] == "a.py" and e[2] == "depends_on"
    ]
    assert len(depends_ba) == 1

    assert result["resolved_edges"] == 3
    assert result["name_based_edges"] == 0
    assert result["resolution_rate"] > 0


@pytest.mark.requires_tree_sitter
def test_codegraph_pair_resolution_priority(tmp_path):
    # A file pair reached by BOTH a resolved (imported) and a name-based (un-imported)
    # reference yields ONE references edge, tagged resolved (resolved wins per pair),
    # so resolution_rate is measured per dependency pair.
    (tmp_path / "a.py").write_text(
        "def foo():\n    return 1\n\ndef bar():\n    return 2\n", encoding="utf-8"
    )
    (tmp_path / "b.py").write_text(
        "from a import foo\nfoo()\nbar()\n", encoding="utf-8"
    )
    result = code_symbols.build_codegraph(str(tmp_path))
    ref_edges = {
        (s, d, res) for s, d, kind, res in result["edges"] if kind == "references"
    }
    assert ("b.py", "a.py", "resolved") in ref_edges
    assert ("b.py", "a.py", "name_based") not in ref_edges
    assert result["resolved_edges"] == 1
    assert result["name_based_edges"] == 0
    assert result["resolution_rate"] == 1.0


@pytest.mark.requires_tree_sitter
def test_codegraph_parses_each_file_once(tmp_path, monkeypatch):
    _write_collision_repo(tmp_path)

    parse_counter = [0]
    real_get_parser = code_symbols.get_parser

    class _CountingParser:
        def __init__(self, real):
            self._real = real

        def parse(self, *args, **kwargs):
            parse_counter[0] += 1
            return self._real.parse(*args, **kwargs)

        def __getattr__(self, name):
            return getattr(self._real, name)

    monkeypatch.setattr(
        code_symbols,
        "get_parser",
        lambda lang: _CountingParser(real_get_parser(lang)),
    )

    walk_counter = [0]
    real_iter = code_symbols._iter_source_files

    def counting_iter(directory):
        walk_counter[0] += 1
        return list(real_iter(directory))

    monkeypatch.setattr(code_symbols, "_iter_source_files", counting_iter)

    code_symbols.build_codegraph(str(tmp_path))

    # 4 source files, each parsed once (defs + M4-refs + imports share one tree).
    assert parse_counter[0] == 4
    # The repo_index / file walk is built once, not once per reference.
    assert walk_counter[0] == 1


@pytest.mark.requires_tree_sitter
def test_repomap_unchanged(tmp_path, capsys):
    # The fixture CONTAINS a qualified call u.f(); under M2's bare-identifier-only
    # REFERENCE_QUERIES it yields NO edge. If the M4 qualified-call query leaked into
    # build_repomap, a spurious a.py -> u.py edge would appear and diverge from this
    # golden, captured from the pre-M4 build_repomap.
    (tmp_path / "u.py").write_text("def f():\n    return 1\n", encoding="utf-8")
    (tmp_path / "a.py").write_text("import u\nu.f()\n", encoding="utf-8")

    code_symbols.main([str(tmp_path), "repomap", "--json"])
    data = json.loads(capsys.readouterr().out)

    assert data == {
        "ranked": [
            {"file": "a.py", "rank": 0.5},
            {"file": "u.py", "rank": 0.5},
        ],
        "edges": [],
    }


def _write_chain_repo(root):
    # a <- b <- c : c depends_on b depends_on a (b imports+calls a, c imports+calls b).
    (root / "a.py").write_text("def fa():\n    return 1\n", encoding="utf-8")
    (root / "b.py").write_text(
        "from a import fa\n\n\ndef fb():\n    return fa()\n", encoding="utf-8"
    )
    (root / "c.py").write_text(
        "from b import fb\n\n\ndef fc():\n    return fb()\n", encoding="utf-8"
    )


@pytest.mark.requires_tree_sitter
def test_impact_reverse_closure(tmp_path):
    _write_chain_repo(tmp_path)

    result = code_symbols.impact(str(tmp_path), ["a.py"])

    impacted = {i["file"] for i in result["impacted"]}
    # b.py depends on a.py directly; c.py depends on b.py -> transitively on a.py.
    assert impacted == {"b.py", "c.py"}
    paths = {i["file"]: i["path"] for i in result["impacted"]}
    # Each impacted file carries its shortest path back to the changed file a.py.
    assert paths["b.py"] == ["b.py", "a.py"]
    assert paths["c.py"] == ["c.py", "b.py", "a.py"]

    # c.py is a leaf in the reverse-dependency graph: nothing depends on it.
    leaf = code_symbols.impact(str(tmp_path), ["c.py"])
    assert leaf["impacted"] == []


@pytest.mark.requires_tree_sitter
def test_impact_since_path_normalization(tmp_path):
    if shutil.which("git") is None:
        pytest.skip("git binary not available")
    import subprocess

    git_root = tmp_path / "repo"
    subdir = git_root / "pkg"
    subdir.mkdir(parents=True)
    _write_chain_repo(subdir)

    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t",
    }
    subprocess.run(["git", "-C", str(git_root), "init"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(git_root), "add", "-A"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(git_root), "commit", "-m", "init"], check=True,
                   capture_output=True, env=env)
    head = subprocess.run(
        ["git", "-C", str(git_root), "rev-parse", "HEAD"],
        check=True, capture_output=True, text=True,
    ).stdout.strip()

    # The vault for M4 is `dir` (the subdir), so the marker lives at <subdir>/.last-update.json.
    (subdir / ".last-update.json").write_text(
        json.dumps({"raw_tree_hash": "x", "git_head": head, "updated_at": "t"}),
        encoding="utf-8",
    )

    # Change a.py under the subdir and commit; git diff lists it git-root-relative as pkg/a.py.
    (subdir / "a.py").write_text("def fa():\n    return 99\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(git_root), "add", "-A"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(git_root), "commit", "-m", "change a"], check=True,
                   capture_output=True, env=env)

    result = code_symbols.impact(str(subdir), since=True)

    # The path spaces are reconciled: git's pkg/a.py normalizes to the dir-relative key a.py
    # (the out-of-graph pkg/.last-update.json is dropped), so the join actually happens.
    assert result["changed"] == ["a.py"]
    impacted = {i["file"] for i in result["impacted"]}
    assert impacted == {"b.py", "c.py"}


@pytest.mark.requires_tree_sitter
def test_impact_since_symlinked_dir(tmp_path):
    # Regression: when `dir` is reached through a symlink, --since must still join.
    # git rev-parse --show-toplevel returns a realpath, so `dir` must be canonicalized
    # the same way; otherwise the prefix is garbage and --since silently returns {}
    # (the K5 silent-empty failure). pytest's tmp_path is pre-resolved, so this test
    # deliberately introduces a symlink whose path != its realpath.
    if shutil.which("git") is None:
        pytest.skip("git binary not available")
    import subprocess

    git_root = tmp_path / "repo"
    subdir = git_root / "pkg"
    subdir.mkdir(parents=True)
    _write_chain_repo(subdir)
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t",
    }
    subprocess.run(["git", "-C", str(git_root), "init"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(git_root), "add", "-A"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(git_root), "commit", "-m", "init"], check=True,
                   capture_output=True, env=env)
    head = subprocess.run(["git", "-C", str(git_root), "rev-parse", "HEAD"],
                          check=True, capture_output=True, text=True).stdout.strip()
    (subdir / ".last-update.json").write_text(
        json.dumps({"git_head": head}), encoding="utf-8")
    (subdir / "a.py").write_text("def fa():\n    return 99\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(git_root), "add", "-A"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(git_root), "commit", "-m", "change a"], check=True,
                   capture_output=True, env=env)

    link = tmp_path / "linkpkg"
    link.symlink_to(subdir)
    assert os.path.realpath(str(link)) != str(link)  # the masking condition is present

    result = code_symbols.impact(str(link), since=True)
    assert result["changed"] == ["a.py"]
    assert {i["file"] for i in result["impacted"]} == {"b.py", "c.py"}


def test_impact_cli_requires_changed_or_since(tmp_path):
    # `impact` with neither --changed nor --since errors (not a silent empty result);
    # passing both is rejected (ambiguous). parser.error raises SystemExit before any
    # graph build, so no tree-sitter is needed.
    with pytest.raises(SystemExit):
        code_symbols.main([str(tmp_path), "impact"])
    with pytest.raises(SystemExit):
        code_symbols.main([str(tmp_path), "impact", "--changed", "a.py", "--since"])


@pytest.mark.requires_tree_sitter
def test_impact_both_args_raises(tmp_path):
    # The library-level equivalent of the CLI guard: passing both is ambiguous.
    (tmp_path / "a.py").write_text("def f():\n    return 1\n", encoding="utf-8")
    with pytest.raises(ValueError):
        code_symbols.impact(str(tmp_path), changed_files=["a.py"], since=True)


@pytest.mark.requires_tree_sitter
def test_impact_since_nonascii_filename(tmp_path):
    # Regression: git diff C-quotes non-ASCII paths under the default core.quotepath;
    # --since must still pick up a changed `café.py` (via -z), not silently drop it.
    if shutil.which("git") is None:
        pytest.skip("git binary not available")
    import subprocess

    root = tmp_path / "repo"
    root.mkdir()
    (root / "café.py").write_text("def f():\n    return 1\n", encoding="utf-8")
    (root / "b.py").write_text("import os\nos.getcwd()\n", encoding="utf-8")
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t",
    }

    def git(*a):
        subprocess.run(["git", "-C", str(root), *a], check=True, capture_output=True, env=env)

    git("init")
    git("add", "-A")
    git("commit", "-m", "init")
    head = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "HEAD"],
        check=True, capture_output=True, text=True,
    ).stdout.strip()
    (root / ".last-update.json").write_text(json.dumps({"git_head": head}), encoding="utf-8")
    (root / "café.py").write_text("def f():\n    return 2\n", encoding="utf-8")
    git("add", "-A")
    git("commit", "-m", "change café")

    result = code_symbols.impact(str(root), since=True)
    # The non-ASCII changed path normalizes to the graph key and is not dropped.
    assert "café.py" in result["changed"]


@pytest.mark.requires_tree_sitter
def test_codegraph_impact_cli_json(tmp_path, capsys):
    _write_chain_repo(tmp_path)

    code_symbols.main([str(tmp_path), "codegraph", "--json"])
    graph = json.loads(capsys.readouterr().out)

    edges = {
        (e["from"], e["to"], e["kind"], e["resolution"]) for e in graph["edges"]
    }
    # b.py depends_on a.py, resolved through the import binding.
    assert ("b.py", "a.py", "depends_on", "resolved") in edges
    assert "resolution_rate" in graph
    assert graph["resolved_edges"] >= 1

    code_symbols.main([str(tmp_path), "impact", "--changed", "a.py", "--json"])
    result = json.loads(capsys.readouterr().out)

    impacted = {i["file"] for i in result["impacted"]}
    # a.py's dependents surface: b.py directly, c.py transitively.
    assert impacted == {"b.py", "c.py"}
    paths = {i["file"]: i["path"] for i in result["impacted"]}
    assert paths["b.py"] == ["b.py", "a.py"]


def test_codegraph_degrade_and_robust(tmp_path, monkeypatch):
    real_available = code_symbols.TREE_SITTER_AVAILABLE

    (tmp_path / "a.py").write_text("def fa():\n    return 1\n", encoding="utf-8")

    # Forced tree-sitter absence: both entry points raise the clean sentinel, no crash.
    monkeypatch.setattr(code_symbols, "TREE_SITTER_AVAILABLE", False)
    with pytest.raises(code_symbols.CodeSymbolsUnavailable):
        code_symbols.build_codegraph(str(tmp_path))
    with pytest.raises(code_symbols.CodeSymbolsUnavailable):
        code_symbols.impact(str(tmp_path), ["a.py"])

    if not real_available:
        return

    # With tree-sitter present: a syntax-error file and an unsupported-language file
    # in the repo are skipped, not crashed.
    monkeypatch.setattr(code_symbols, "TREE_SITTER_AVAILABLE", True)
    (tmp_path / "broken.py").write_text("def (:\n", encoding="utf-8")
    (tmp_path / "notes.txt").write_text("just prose, not code\n", encoding="utf-8")

    graph = code_symbols.build_codegraph(str(tmp_path))
    assert "a.py" in graph["files"]
    assert "notes.txt" not in graph["files"]

    result = code_symbols.impact(str(tmp_path), ["a.py"])
    assert isinstance(result["impacted"], list)


# ---------------------------------------------------------------------------
# M8: code-wiki generation (codewiki)
# ---------------------------------------------------------------------------

def _write_codewiki_repo(root):
    """a.py imports + calls b.py; b.py defines a function (survives the skip filter)."""
    (root / "a.py").write_text("import b\n\n\ndef fa():\n    return b.fb()\n", encoding="utf-8")
    (root / "b.py").write_text("def fb():\n    return 1\n", encoding="utf-8")


def test_codewiki_slug_injective():
    import re
    s1 = code_symbols._codewiki_slug("a-b/c.py")
    s2 = code_symbols._codewiki_slug("a/b-c.py")
    assert s1 != s2  # the round-1 lossy-collision case
    assert code_symbols._codewiki_slug("a/util.py") != code_symbols._codewiki_slug("b/util.py")
    for s in (s1, s2):
        assert re.fullmatch(r"[a-z0-9-]+", s)
        assert re.search(r"-[0-9a-f]{8}$", s)  # 8-hex disambiguating suffix
    # deterministic
    assert code_symbols._codewiki_slug("a-b/c.py") == s1


@pytest.mark.requires_tree_sitter
def test_codewiki_deterministic(tmp_path):
    _write_codewiki_repo(tmp_path)
    first = code_symbols.build_codewiki(str(tmp_path))
    second = code_symbols.build_codewiki(str(tmp_path))
    assert [s["content"] for s in first] == [s["content"] for s in second]
    assert [s["slug"] for s in first] == [s["slug"] for s in second]


@pytest.mark.requires_tree_sitter
def test_codewiki_page_contract(tmp_path):
    from frontmatter import parse as parse_fm
    _write_codewiki_repo(tmp_path)
    specs = {s["slug"]: s for s in code_symbols.build_codewiki(str(tmp_path))}
    a_slug = code_symbols._codewiki_slug("a.py")
    b_slug = code_symbols._codewiki_slug("b.py")
    spec = specs[a_slug]
    fm, body = parse_fm(spec["content"])
    assert fm["tags"] == ["source"]
    assert fm["type"] == "code"
    assert fm["source_type"] == "code"
    assert fm["generated_by"] == "codewiki"
    assert "source_path" in fm
    targets = {(l["target"], l["type"]) for l in fm["links"]}
    assert (b_slug, "imports") in targets
    assert not any(t == "depends_on" for _, t in targets)  # not the union kind
    for section in ("## Symbols", "## Dependencies Out", "## Dependencies In", "## Rank"):
        assert section in body
    assert body.lstrip().startswith("Defines ")  # the one-line summary


@pytest.mark.requires_tree_sitter
def test_codewiki_edges_filtered_to_generated_set(tmp_path):
    # a.py imports a truly-empty package __init__.py (skipped) -> no links/body wikilink to it.
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "a.py").write_text("import pkg\n\n\ndef fa():\n    return 1\n", encoding="utf-8")
    from frontmatter import parse as parse_fm
    specs = {s["slug"]: s for s in code_symbols.build_codewiki(str(tmp_path))}
    a_slug = code_symbols._codewiki_slug("a.py")
    init_slug = code_symbols._codewiki_slug("pkg/__init__.py")
    fm, body = parse_fm(specs[a_slug]["content"])
    # (i) no links: to the skipped file
    assert all(l["target"] != init_slug for l in fm.get("links", []))
    # (ii) no body wikilink to the skipped file (graph.py 3rd pass would mint a pageless node)
    assert f"[[{init_slug}]]" not in body
    # (iii) Dependencies In carries no [[ ]] (plain text, no reverse edges)
    deps_in = body.split("## Dependencies In", 1)[1].split("## Rank", 1)[0]
    assert "[[" not in deps_in


@pytest.mark.requires_tree_sitter
def test_codewiki_empty_file_skip(tmp_path):
    (tmp_path / "empty.py").write_text("", encoding="utf-8")            # 0 symbols, 0 edges -> skip
    (tmp_path / "impo.py").write_text("import os\n", encoding="utf-8")  # import symbol -> generated
    slugs = {s["slug"] for s in code_symbols.build_codewiki(str(tmp_path))}
    assert code_symbols._codewiki_slug("empty.py") not in slugs
    assert code_symbols._codewiki_slug("impo.py") in slugs


@pytest.mark.requires_tree_sitter
def test_codewiki_source_path_vault_relative(tmp_path):
    """source_path is vault-relative when the dir is under the vault; the slug stays dir-relative."""
    from frontmatter import parse as parse_fm
    vault = tmp_path / "vault"
    repo = vault / "raw" / "repo"
    repo.mkdir(parents=True)
    _write_codewiki_repo(repo)
    specs = {s["slug"]: s for s in code_symbols.build_codewiki(str(repo), vault=str(vault))}
    a_slug = code_symbols._codewiki_slug("a.py")  # slug keyed on dir-relative path, unchanged
    fm, _ = parse_fm(specs[a_slug]["content"])
    assert fm["source_path"] == "raw/repo/a.py"  # vault-relative (for M7)


def test_codewiki_graceful_degrade(tmp_path, monkeypatch):
    # UNMARKED (no requires_tree_sitter): must run in the tree-sitter-absent CI leg.
    (tmp_path / "a.py").write_text("def fa():\n    return 1\n", encoding="utf-8")
    monkeypatch.setattr(code_symbols, "TREE_SITTER_AVAILABLE", False)
    with pytest.raises(code_symbols.CodeSymbolsUnavailable):
        code_symbols.build_codewiki(str(tmp_path))


# --- M8 Phase 2: write_codewiki + CLI ---------------------------------------

def _hash_dir(d):
    import hashlib as _h
    out = {}
    for p in sorted(d.rglob("*.md")):
        out[p.name] = _h.sha256(p.read_bytes()).hexdigest()
    return out


@pytest.mark.requires_tree_sitter
def test_write_codewiki_writes_pages(tmp_path):
    repo = tmp_path / "repo"; repo.mkdir(); _write_codewiki_repo(repo)
    vault = tmp_path / "vault"; (vault / "wiki").mkdir(parents=True)
    result = code_symbols.write_codewiki(str(repo), str(vault))
    code_dir = vault / "wiki" / "code"
    a_slug = code_symbols._codewiki_slug("a.py")
    assert (code_dir / f"{a_slug}.md").exists()
    assert set(result) >= {"written", "pruned", "skipped", "count"}
    assert result["count"] == 2
    assert not (code_dir / ".codewiki-manifest.json").exists()  # marker authority, no manifest


@pytest.mark.requires_tree_sitter
def test_write_codewiki_idempotent(tmp_path):
    repo = tmp_path / "repo"; repo.mkdir(); _write_codewiki_repo(repo)
    vault = tmp_path / "vault"; (vault / "wiki").mkdir(parents=True)
    code_symbols.write_codewiki(str(repo), str(vault))
    before = _hash_dir(vault / "wiki" / "code")
    code_symbols.write_codewiki(str(repo), str(vault))
    assert _hash_dir(vault / "wiki" / "code") == before  # byte-identical re-run


@pytest.mark.requires_tree_sitter
def test_write_codewiki_marker_sweep_prune(tmp_path):
    repo = tmp_path / "repo"; repo.mkdir(); _write_codewiki_repo(repo)
    (repo / "c.py").write_text("def fc():\n    return 3\n", encoding="utf-8")
    vault = tmp_path / "vault"; (vault / "wiki").mkdir(parents=True)
    code_symbols.write_codewiki(str(repo), str(vault))
    c_slug = code_symbols._codewiki_slug("c.py")
    assert (vault / "wiki" / "code" / f"{c_slug}.md").exists()
    (repo / "c.py").unlink()  # source vanishes
    result = code_symbols.write_codewiki(str(repo), str(vault))  # no manifest anywhere
    assert not (vault / "wiki" / "code" / f"{c_slug}.md").exists()  # marker sweep pruned it
    assert f"{c_slug}.md" in [os.path.basename(p) for p in result["pruned"]]


@pytest.mark.requires_tree_sitter
def test_write_codewiki_no_clobber(tmp_path):
    repo = tmp_path / "repo"; repo.mkdir(); _write_codewiki_repo(repo)
    vault = tmp_path / "vault"; (vault / "wiki" / "code").mkdir(parents=True)
    (vault / "wiki" / "notes.md").write_text("# Human note\n", encoding="utf-8")
    keep = vault / "wiki" / "code" / "keep.md"
    keep.write_text("# Hand-authored, no marker\n", encoding="utf-8")  # unmarked
    result = code_symbols.write_codewiki(str(repo), str(vault))
    assert (vault / "wiki" / "notes.md").read_text() == "# Human note\n"  # untouched
    assert keep.read_text() == "# Hand-authored, no marker\n"  # not overwritten/deleted
    assert "keep.md" in [os.path.basename(p) for p in result["skipped"]]


@pytest.mark.requires_tree_sitter
def test_write_codewiki_graph_integration(tmp_path):
    import graph
    repo = tmp_path / "repo"; repo.mkdir(); _write_codewiki_repo(repo)  # a imports+calls b
    vault = tmp_path / "vault"; (vault / "wiki").mkdir(parents=True)
    code_symbols.write_codewiki(str(repo), str(vault))
    a_slug = code_symbols._codewiki_slug("a.py")
    b_slug = code_symbols._codewiki_slug("b.py")
    (vault / "wiki" / "topic.md").write_text(
        f"---\ntags: [concept]\n---\n\n# Topic\n\nSee [[{a_slug}]] for the auth code.\n",
        encoding="utf-8",
    )
    g = graph.build_graph(vault)
    # (a) code->code imports edge
    assert g.has_edge(a_slug, b_slug)
    assert "imports" in g.edges[a_slug, b_slug]["link_types"]
    # (b) human->code edge
    assert g.has_edge("topic", a_slug)
    # (c) no spurious reverse edge (Dependencies In is plain text)
    assert not g.has_edge(b_slug, a_slug)
    # (d) no pageless placeholder node (every node is a real page)
    assert all(g.nodes[n].get("node_type") != "default" for n in g.nodes)


@pytest.mark.requires_tree_sitter
def test_codewiki_cli(tmp_path, capsys):
    repo = tmp_path / "repo"; repo.mkdir(); _write_codewiki_repo(repo)
    vault = tmp_path / "vault"; (vault / "wiki").mkdir(parents=True)
    code_symbols.main([str(repo), "codewiki", "--out", str(vault), "--json"])
    out = json.loads(capsys.readouterr().out)
    assert out["count"] == 2
    a_slug = code_symbols._codewiki_slug("a.py")
    assert (vault / "wiki" / "code" / f"{a_slug}.md").exists()


def test_codewiki_cli_requires_out(tmp_path):
    """codewiki without --out errors via parser.error (SystemExit 2)."""
    repo = tmp_path / "repo"; repo.mkdir(); _write_codewiki_repo(repo)
    with pytest.raises(SystemExit) as exc:
        code_symbols.main([str(repo), "codewiki"])
    assert exc.value.code == 2


@pytest.mark.requires_tree_sitter
def test_write_codewiki_no_clobber_at_generated_slug(tmp_path):
    """An UNMARKED human file squatting a generated slug is preserved, skipped, not written."""
    repo = tmp_path / "repo"; repo.mkdir(); _write_codewiki_repo(repo)
    vault = tmp_path / "vault"; (vault / "wiki" / "code").mkdir(parents=True)
    a_slug = code_symbols._codewiki_slug("a.py")
    squat = vault / "wiki" / "code" / f"{a_slug}.md"
    squat.write_text("# Human file at a generated slug, no marker\n", encoding="utf-8")
    result = code_symbols.write_codewiki(str(repo), str(vault))
    assert squat.read_text() == "# Human file at a generated slug, no marker\n"  # preserved
    assert str(squat) in result["skipped"]
    assert str(squat) not in result["written"]
