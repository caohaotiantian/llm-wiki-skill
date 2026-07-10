#!/usr/bin/env python3
"""Deterministic per-file code symbol extraction via tree-sitter.

Optional dependency: ``tree-sitter`` + ``tree-sitter-language-pack``. This module
is the sole importer of tree-sitter in the pipeline; when the optional dependency
is absent the module still imports cleanly and ``extract_symbols`` raises
``CodeSymbolsUnavailable`` so callers can degrade gracefully. ``symbols_outline``
is pure formatting and works with or without the dependency.

Usage (as a library):
    from code_symbols import extract_symbols, symbols_outline
    symbols = extract_symbols("path/to/file.py")
    section = symbols_outline(symbols)
"""

import os
from dataclasses import dataclass

try:
    import tree_sitter as _ts
    from tree_sitter_language_pack import get_language, get_parser

    TREE_SITTER_AVAILABLE = True
except ImportError:  # optional dependency absent — degrade, never crash at import
    TREE_SITTER_AVAILABLE = False


class CodeSymbolsUnavailable(ImportError):
    """Raised when a symbol operation needs tree-sitter but it is not installed."""


@dataclass(frozen=True)
class Symbol:
    """A single extracted definition. ``kind`` is one of function, class, method, import."""

    name: str
    kind: str
    line: int


# Extension -> tree-sitter language name, aligned with extract.py's code extensions
# and bounded to the M2 target language set.
EXT_TO_LANG = {
    ".py": "python",
    ".js": "javascript",
    ".jsx": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".ts": "typescript",
    ".tsx": "tsx",
    ".go": "go",
    ".rs": "rust",
    ".java": "java",
    ".rb": "ruby",
    ".c": "c",
    ".h": "c",
    ".cpp": "cpp",
    ".cc": "cpp",
    ".cxx": "cpp",
    ".hpp": "cpp",
    ".hh": "cpp",
    ".hxx": "cpp",
}

# Minimal hand-written definition queries per language. Capture names: @class and
# @import are taken verbatim; @method is always a method (no ancestry check); a
# @function is a method only when its nearest enclosing scope is a class body
# (resolved by the parent-walk below).
LANGUAGE_QUERIES = {
    "python": """
        (function_definition name: (identifier) @function)
        (class_definition name: (identifier) @class)
        (import_statement name: (dotted_name) @import)
        (import_statement name: (aliased_import (dotted_name) @import))
        (import_from_statement module_name: (dotted_name) @import)
    """,
    "javascript": """
        (function_declaration name: (identifier) @function)
        (method_definition name: (property_identifier) @function)
        (variable_declarator name: (identifier) @function value: [(arrow_function) (function_expression)])
        (class_declaration name: (identifier) @class)
        (import_statement source: (string (string_fragment) @import))
    """,
    "typescript": """
        (function_declaration name: (identifier) @function)
        (method_definition name: (property_identifier) @function)
        (variable_declarator name: (identifier) @function value: [(arrow_function) (function_expression)])
        (class_declaration name: (type_identifier) @class)
        (interface_declaration name: (type_identifier) @class)
        (import_statement source: (string (string_fragment) @import))
    """,
    "tsx": """
        (function_declaration name: (identifier) @function)
        (method_definition name: (property_identifier) @function)
        (variable_declarator name: (identifier) @function value: [(arrow_function) (function_expression)])
        (class_declaration name: (type_identifier) @class)
        (interface_declaration name: (type_identifier) @class)
        (import_statement source: (string (string_fragment) @import))
    """,
    "go": """
        (function_declaration name: (identifier) @function)
        (method_declaration name: (field_identifier) @method)
        (type_spec name: (type_identifier) @class)
        (import_spec (interpreted_string_literal) @import)
    """,
    "rust": """
        (function_item name: (identifier) @function)
        (function_signature_item name: (identifier) @function)
        (struct_item name: (type_identifier) @class)
        (trait_item name: (type_identifier) @class)
        (use_declaration argument: (scoped_identifier) @import)
    """,
    "java": """
        (method_declaration name: (identifier) @function)
        (constructor_declaration name: (identifier) @method)
        (class_declaration name: (identifier) @class)
        (interface_declaration name: (identifier) @class)
        (import_declaration (scoped_identifier) @import)
    """,
    "ruby": """
        (method name: (identifier) @function)
        (singleton_method name: (identifier) @method)
        (class name: (constant) @class)
        (module name: (constant) @class)
    """,
    "c": """
        (function_definition declarator: (function_declarator declarator: (identifier) @function))
        (struct_specifier name: (type_identifier) @class)
        (preproc_include path: (system_lib_string) @import)
        (preproc_include path: (string_literal) @import)
    """,
    "cpp": """
        (function_definition declarator: (function_declarator declarator: (identifier) @function))
        (function_definition declarator: (function_declarator declarator: (field_identifier) @function))
        (function_definition declarator: (function_declarator declarator: (qualified_identifier) @function))
        (class_specifier name: (type_identifier) @class)
        (struct_specifier name: (type_identifier) @class)
        (preproc_include path: (system_lib_string) @import)
        (preproc_include path: (string_literal) @import)
    """,
}

# Node types that mark a class-like scope. A captured @function whose nearest
# enclosing scope is one of these is a method rather than a free function.
CLASS_ANCESTOR_TYPES = {
    "class_definition",
    "class_declaration",
    "class_body",
    "interface_declaration",
    "interface_body",
    "enum_declaration",
    "enum_body",
    "impl_item",
    "trait_item",
    "class",
    "class_specifier",
    "struct_specifier",
}

# Per-language additions to the class-like scope set. ``module`` is Python's root
# node type, so it can only be treated as class-like where it genuinely is one.
LANG_CLASS_ANCESTOR_TYPES = {
    "ruby": {"module"},
}

# Node types that open a function-definition scope. The parent-walk stops at the
# nearest of these (below any class body) so a closure nested inside a method is
# classified a function, not a method.
FUNCTION_SCOPE_TYPES = {
    "function_definition",
    "function_declaration",
    "function_item",
    "function_signature_item",
    "method_declaration",
    "method_definition",
    "method",
    "singleton_method",
    "constructor_declaration",
    "arrow_function",
    "function_expression",
}

_language_cache = {}
_query_cache = {}


def _require_tree_sitter() -> None:
    if not TREE_SITTER_AVAILABLE:
        raise CodeSymbolsUnavailable(
            "tree-sitter is required for code symbol extraction. "
            "Install it with: pip install tree-sitter tree-sitter-language-pack"
        )


def _get_query(language_name: str):
    if language_name not in _query_cache:
        if language_name not in _language_cache:
            _language_cache[language_name] = get_language(language_name)
        _query_cache[language_name] = _ts.Query(
            _language_cache[language_name], LANGUAGE_QUERIES[language_name]
        )
    return _query_cache[language_name]


def _normalize_import_name(text: str) -> str:
    """Reduce a raw import token to a bare module name (strip quotes/brackets)."""
    return text.strip().strip("'\"<>")


def _is_method(node, class_ancestor_types) -> bool:
    """Return True iff the nearest scope enclosing ``node``'s definition is a class.

    The name's own definition scope is skipped first, then ancestors are walked
    outward: a class-like scope means method; a function scope reached first means
    the definition is nested in a function (a free function, not a method).
    """
    own_def = node
    while own_def is not None and own_def.type not in FUNCTION_SCOPE_TYPES:
        own_def = own_def.parent
    parent = own_def.parent if own_def is not None else node.parent
    while parent is not None:
        if parent.type in class_ancestor_types:
            return True
        if parent.type in FUNCTION_SCOPE_TYPES:
            return False
        parent = parent.parent
    return False


def _build_symbol(capture_name: str, node, class_ancestor_types) -> Symbol:
    name = node.text.decode("utf-8", errors="replace")
    line = node.start_point[0] + 1
    if capture_name == "import":
        return Symbol(name=_normalize_import_name(name), kind="import", line=line)
    if capture_name == "class":
        return Symbol(name=name, kind="class", line=line)
    if capture_name == "method":
        return Symbol(name=name, kind="method", line=line)
    kind = "method" if _is_method(node, class_ancestor_types) else "function"
    return Symbol(name=name, kind=kind, line=line)


def extract_symbols(path: str) -> list[Symbol]:
    """Return the definitions (functions, classes, methods, imports) in ``path``.

    The file is parsed exactly once. A file whose extension maps to no M2 language
    (or that has no definitions) yields an empty list rather than an error. Raises
    ``CodeSymbolsUnavailable`` when the optional tree-sitter dependency is absent.
    """
    _require_tree_sitter()

    ext = os.path.splitext(path)[1].lower()
    language_name = EXT_TO_LANG.get(ext)
    if language_name is None or language_name not in LANGUAGE_QUERIES:
        return []

    with open(path, "rb") as f:
        source = f.read()

    parser = get_parser(language_name)
    tree = parser.parse(source)
    query = _get_query(language_name)
    cursor = _ts.QueryCursor(query)
    captures = cursor.captures(tree.root_node)

    class_ancestor_types = CLASS_ANCESTOR_TYPES | LANG_CLASS_ANCESTOR_TYPES.get(
        language_name, set()
    )
    symbols = [
        _build_symbol(capture_name, node, class_ancestor_types)
        for capture_name, nodes in captures.items()
        for node in nodes
    ]
    symbols.sort(key=lambda s: (s.line, s.kind, s.name))
    return symbols


def symbols_outline(symbols: list[Symbol]) -> str:
    """Render a deterministic ``## Symbols`` markdown section.

    Ordering is stable and independent of the input order, so two calls on the
    same symbols are byte-identical.
    """
    ordered = sorted(symbols, key=lambda s: (s.line, s.kind, s.name))
    lines = ["## Symbols", ""]
    for symbol in ordered:
        lines.append(f"- {symbol.name} ({symbol.kind}, line {symbol.line})")
    return "\n".join(lines) + "\n"
