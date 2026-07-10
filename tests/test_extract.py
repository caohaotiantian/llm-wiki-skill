#!/usr/bin/env python3
"""Tests for extract.py universal ingest, classifiers, secret guard, and degrade."""

import ast
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "llm-wiki", "scripts"))

import extract


# T1.1 ---------------------------------------------------------------------

_POLYGLOT_CASES = [
    (".tsx", True, "export const App = () => <div>hi</div>;\n"),
    (".kt", True, "fun main() {\n    println(\"hi\")\n}\n"),
    (".scala", True, "object Main {\n  def main(a: Array[String]): Unit = ()\n}\n"),
    (".cs", True, "class Program {\n    static void Main() {}\n}\n"),
    (".php", True, "<?php\necho \"hi\";\n"),
    (".sql", True, "SELECT id, name FROM users WHERE id = 1;\n"),
    (".proto", True, "syntax = \"proto3\";\nmessage Ping {\n  int32 n = 1;\n}\n"),
    (".scss", True, "$c: #333;\n.box {\n  color: $c;\n}\n"),
    (".vue", True, "<template>\n  <div>hi</div>\n</template>\n"),
    (".toml", False, "[tool]\nname = \"demo\"\nversion = \"1.0\"\n"),
    (".rst", False, "Title\n=====\n\nBody paragraph.\n"),
]


@pytest.mark.parametrize("ext, is_code, body", _POLYGLOT_CASES)
def test_extract_fallback_admits_polyglot_syntaxes(tmp_path, ext, is_code, body):
    src = tmp_path / ("sample" + ext)
    src.write_text(body, encoding="utf-8")

    result = extract.extract_fallback(str(src))

    assert result  # non-empty, returned without raising
    if is_code:
        assert result == f"```{ext.lstrip('.')}\n{body}\n```"
    else:
        assert result == body
        assert not result.startswith("```")


# T1.2 ---------------------------------------------------------------------

def test_looks_like_text_nul_heuristic(tmp_path):
    text_file = tmp_path / "foo.xyz"
    text_file.write_text("plain unicode text: cafe check\n", encoding="utf-8")
    assert extract.looks_like_text(str(text_file)) is True

    nul_file = tmp_path / "bar.xyz"
    nul_file.write_bytes(b"text then\x00binary tail")
    assert extract.looks_like_text(str(nul_file)) is False


def test_looks_like_text_bounded_read(tmp_path):
    # Text through the first 8192 bytes; the only NUL sits at byte 9000, so a
    # read bounded to <=8192 bytes must still classify the file as text.
    p = tmp_path / "big.xyz"
    p.write_bytes(b"a" * 9000 + b"\x00" + b"trailing")
    assert extract.looks_like_text(str(p)) is True


# T1.3 ---------------------------------------------------------------------

def test_is_native_classifier(tmp_path):
    assert extract.is_native("a.py") is True
    assert extract.is_native("a.tsx") is True

    assert extract.is_native("a.pdf") is False
    assert extract.is_native("a.png") is False

    text_unknown = tmp_path / "text.xyz"
    text_unknown.write_text("just text\n", encoding="utf-8")
    assert extract.is_native(str(text_unknown)) is True

    binary_unknown = tmp_path / "binary.xyz"
    binary_unknown.write_bytes(b"bytes\x00more")
    assert extract.is_native(str(binary_unknown)) is False


# T1.4 ---------------------------------------------------------------------

def test_is_secret_denylist():
    for name in (".env", ".env.production", "id_rsa", "id_ed25519",
                 "server.pem", "client.key", "store.p12",
                 ".npmrc", ".netrc", "credentials"):
        assert extract.is_secret(name) is True, name
    for name in ("app.py", "README.md", "config.toml"):
        assert extract.is_secret(name) is False, name


# T1.5 ---------------------------------------------------------------------

def test_extract_fallback_sniffs_unknown_text(tmp_path):
    src = tmp_path / "foo.xyz"
    body = "unlisted extension but plain text\nsecond line\n"
    src.write_text(body, encoding="utf-8")

    result = extract.extract_fallback(str(src))

    assert result == body


# T1.6 ---------------------------------------------------------------------

def test_single_file_extract_routes_unknown_text_away_from_mineru(tmp_path, monkeypatch):
    raw = tmp_path / "raw"
    raw.mkdir()
    src = raw / "foo.xyz"
    body = "unknown-extension text content\n"
    src.write_text(body, encoding="utf-8")

    def _boom(*args, **kwargs):
        raise AssertionError("mineru must not be invoked for sniff-native text")

    monkeypatch.setattr(extract, "_require_mineru", _boom)
    monkeypatch.setattr(extract, "extract_with_mineru", _boom)
    monkeypatch.setattr(sys, "argv", ["extract.py", str(src)])

    extract.main()

    out = raw / "extracted" / "foo.xyz.md"
    assert out.exists()
    assert body in out.read_text(encoding="utf-8")


# T1.7 ---------------------------------------------------------------------

def test_html_graceful_degrade_without_mineru(tmp_path, monkeypatch):
    raw = tmp_path / "raw"
    raw.mkdir()

    def _no_mineru():
        raise FileNotFoundError("mineru CLI is required for this file type.")

    monkeypatch.setattr(extract, "_require_mineru", _no_mineru)

    html = raw / "page.html"
    html.write_text("<html><body><h1>Hi</h1><p>Para</p></body></html>\n", encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["extract.py", str(html)])
    extract.main()
    assert (raw / "extracted" / "page.html.md").exists()

    pdf = raw / "doc.pdf"
    pdf.write_bytes(b"%PDF-1.4\x00\x01 binary bytes")
    monkeypatch.setattr(sys, "argv", ["extract.py", str(pdf)])
    with pytest.raises(SystemExit) as exc:
        extract.main()
    assert exc.value.code != 0
    assert not (raw / "extracted" / "doc.pdf.md").exists()


# T1.8 ---------------------------------------------------------------------

def test_secret_skipped_on_ingest(tmp_path, monkeypatch, capsys):
    raw = tmp_path / "raw"
    raw.mkdir()
    key = raw / "id_rsa"
    key.write_text(
        "-----BEGIN OPENSSH PRIVATE KEY-----\nb3BlbnNzaA==\n-----END-----\n",
        encoding="utf-8",
    )

    monkeypatch.setattr(sys, "argv", ["extract.py", str(key)])
    extract.main()
    assert not (raw / "extracted" / "id_rsa.md").exists()
    assert "id_rsa" in capsys.readouterr().err

    monkeypatch.setattr(sys, "argv", ["extract.py", str(key), "--allow-secrets"])
    extract.main()
    assert (raw / "extracted" / "id_rsa.md").exists()

    batch = tmp_path / "batchvault" / "raw"
    batch.mkdir(parents=True)
    (batch / "id_rsa").write_text("-----BEGIN KEY-----\nzzz\n", encoding="utf-8")
    (batch / "app.py").write_text("print('hi')\n", encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["extract.py", str(batch)])
    extract.main()
    assert (batch / "extracted" / "app.py.md").exists()
    assert not (batch / "extracted" / "id_rsa.md").exists()


# T2.1 ---------------------------------------------------------------------

@pytest.mark.requires_tree_sitter
def test_symbols_section_enriches_single_file(tmp_path, monkeypatch):
    raw = tmp_path / "raw"
    raw.mkdir()
    src = raw / "mod.py"
    src.write_text('def greet():\n    return "hi"\n', encoding="utf-8")

    monkeypatch.setattr(sys, "argv", ["extract.py", str(src)])
    extract.main()

    out = raw / "extracted" / "mod.py.md"
    assert out.exists()
    text = out.read_text(encoding="utf-8")

    symbols_start = text.index("## Symbols")
    fence_start = text.index("```")
    # header, then the ## Symbols outline, then the fenced code block
    assert text.index("# Extracted:") < symbols_start < fence_start
    # the outline names the known symbol and the fenced source block survives
    assert "greet" in text[symbols_start:fence_start]
    assert "```py" in text


# T2.2 ---------------------------------------------------------------------

@pytest.mark.requires_tree_sitter
def test_symbols_section_enriches_batch(tmp_path, monkeypatch):
    raw = tmp_path / "raw"
    raw.mkdir()
    (raw / "mod.py").write_text('def greet():\n    return "hi"\n', encoding="utf-8")

    monkeypatch.setattr(sys, "argv", ["extract.py", str(raw)])
    extract.main()

    out = raw / "extracted" / "mod.py.md"
    assert out.exists()
    text = out.read_text(encoding="utf-8")

    symbols_start = text.index("## Symbols")
    fence_start = text.index("```")
    assert text.index("# Extracted:") < symbols_start < fence_start
    assert "greet" in text[symbols_start:fence_start]
    assert "```py" in text


# T2.3 ---------------------------------------------------------------------

def test_extract_degrades_without_code_symbols(tmp_path, monkeypatch):
    # extract.py must carry no module-level tree-sitter / code_symbols import,
    # so importing it can never hard-depend on the optional dependency.
    with open(extract.__file__, "r", encoding="utf-8") as f:
        source = f.read()
    module_imports: set[str] = set()
    for node in ast.parse(source).body:
        if isinstance(node, ast.Import):
            for alias in node.names:
                module_imports.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.module:
            module_imports.add(node.module.split(".")[0])
    assert "tree_sitter" not in module_imports
    assert "tree_sitter_language_pack" not in module_imports
    assert "code_symbols" not in module_imports

    # code_symbols import forced to fail: extract must still produce M1 output.
    monkeypatch.setitem(sys.modules, "code_symbols", None)

    raw = tmp_path / "raw"
    raw.mkdir()
    src = raw / "mod.py"
    body = 'def greet():\n    return "hi"\n'
    src.write_text(body, encoding="utf-8")

    monkeypatch.setattr(sys, "argv", ["extract.py", str(src)])
    extract.main()

    out = raw / "extracted" / "mod.py.md"
    assert out.exists()
    text = out.read_text(encoding="utf-8")

    # Exactly the M1 output: no Symbols section, fenced block only, no exception.
    assert "## Symbols" not in text
    expected = (
        "# Extracted: mod.py\n\n> Extraction method: fallback\n\n"
        f"```py\n{body}\n```"
    )
    assert text == expected


def test_extract_degrades_when_tree_sitter_unavailable(tmp_path, monkeypatch):
    # The realistic production degrade path: code_symbols.py ships with the repo,
    # but tree-sitter is not installed, so TREE_SITTER_AVAILABLE is False.
    import code_symbols
    monkeypatch.setattr(code_symbols, "TREE_SITTER_AVAILABLE", False)

    raw = tmp_path / "raw"
    raw.mkdir()
    src = raw / "mod.py"
    body = 'def greet():\n    return "hi"\n'
    src.write_text(body, encoding="utf-8")

    monkeypatch.setattr(sys, "argv", ["extract.py", str(src)])
    extract.main()

    text = (raw / "extracted" / "mod.py.md").read_text(encoding="utf-8")
    assert "## Symbols" not in text
    expected = (
        "# Extracted: mod.py\n\n> Extraction method: fallback\n\n"
        f"```py\n{body}\n```"
    )
    assert text == expected
