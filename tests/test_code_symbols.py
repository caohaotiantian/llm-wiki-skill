#!/usr/bin/env python3
"""Tests for code_symbols.py deterministic symbol extraction and outline."""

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
