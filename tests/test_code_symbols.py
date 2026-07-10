#!/usr/bin/env python3
"""Tests for code_symbols.py deterministic symbol extraction and outline."""

import json
import os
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
