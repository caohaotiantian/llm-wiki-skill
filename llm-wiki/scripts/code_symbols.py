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

import argparse
import hashlib
import json
import os
import re
import subprocess
from collections import deque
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

# Minimal hand-written reference queries per language. Each captures the callee
# identifier of a call site as @ref; the repo map links a file referencing name n
# to the file(s) defining n. These are name-based/approximate (Aider's own
# approach) — precise cross-file resolution is a later milestone.
REFERENCE_QUERIES = {
    "python": "(call function: (identifier) @ref)",
    "javascript": "(call_expression function: (identifier) @ref)",
    "typescript": "(call_expression function: (identifier) @ref)",
    "tsx": "(call_expression function: (identifier) @ref)",
    "go": "(call_expression function: (identifier) @ref)",
    "rust": "(call_expression function: (identifier) @ref)",
    "java": "(method_invocation name: (identifier) @ref)",
    "ruby": "(call method: (identifier) @ref)",
    "c": "(call_expression function: (identifier) @ref)",
    "cpp": "(call_expression function: (identifier) @ref)",
}

# Qualified-call reference queries for the cross-file code graph (M4). SEPARATE
# from ``REFERENCE_QUERIES`` (M2, left byte-identical): these additionally capture
# attribute/qualified calls ``X.y()`` as an ``@obj``/``@attr`` pair for the four
# import-aware languages, so ``build_codegraph`` can resolve a whole-module call
# through its import binding. The obj/attr pairing MUST be read via
# ``QueryCursor.matches()`` (per-match grouping); ``.captures()`` returns @obj and
# @attr in independent, non-deterministic orders and mis-pairs them. The other six
# languages capture only the bare callee, keeping M2's name-based edges.
M4_REFERENCE_QUERIES = {
    "python": """
        (call function: (identifier) @bare)
        (call function: (attribute object: (identifier) @obj attribute: (identifier) @attr))
    """,
    "javascript": """
        (call_expression function: (identifier) @bare)
        (call_expression function: (member_expression object: (identifier) @obj property: (property_identifier) @attr))
    """,
    "typescript": """
        (call_expression function: (identifier) @bare)
        (call_expression function: (member_expression object: (identifier) @obj property: (property_identifier) @attr))
    """,
    "tsx": """
        (call_expression function: (identifier) @bare)
        (call_expression function: (member_expression object: (identifier) @obj property: (property_identifier) @attr))
    """,
    "go": "(call_expression function: (identifier) @bare)",
    "rust": "(call_expression function: (identifier) @bare)",
    "java": "(method_invocation name: (identifier) @bare)",
    "ruby": "(call method: (identifier) @bare)",
    "c": "(call_expression function: (identifier) @bare)",
    "cpp": "(call_expression function: (identifier) @bare)",
}

# Import-binding queries for the import-aware languages (Python/JS/TS/TSX). These
# capture, per bound local name, its origin module and (for named imports) the
# original definition name. Each distinct binding surfaces as its OWN match, so
# multi-name statements (`from util import a as x, b as y`) MUST be read with
# ``QueryCursor.matches()`` — ``.captures()`` groups by capture-name in an
# independent, non-deterministic order and mis-pairs local/orig/module. The other
# six M2 languages have no import query and degrade to name-based edges.
IMPORT_QUERIES = {
    "python": """
        (import_statement name: (dotted_name) @imodule)
        (import_statement name: (aliased_import name: (dotted_name) @iorig alias: (identifier) @ialias))
        (import_from_statement module_name: (dotted_name) @fmodule name: (dotted_name) @fname)
        (import_from_statement module_name: (dotted_name) @fmodule name: (aliased_import name: (dotted_name) @forig alias: (identifier) @falias))
        (import_from_statement module_name: (relative_import) @frelmodule name: (dotted_name) @fname)
        (import_from_statement module_name: (relative_import) @frelmodule name: (aliased_import name: (dotted_name) @forig alias: (identifier) @falias))
    """,
    "javascript": """
        (import_statement (import_clause (named_imports (import_specifier) @tsspec)) source: (string (string_fragment) @tsmodule))
        (import_statement (import_clause (namespace_import (identifier) @tsns)) source: (string (string_fragment) @tsmodule))
        (import_statement (import_clause (identifier) @tsdefault) source: (string (string_fragment) @tsmodule))
    """,
    "typescript": """
        (import_statement (import_clause (named_imports (import_specifier) @tsspec)) source: (string (string_fragment) @tsmodule))
        (import_statement (import_clause (namespace_import (identifier) @tsns)) source: (string (string_fragment) @tsmodule))
        (import_statement (import_clause (identifier) @tsdefault) source: (string (string_fragment) @tsmodule))
    """,
    "tsx": """
        (import_statement (import_clause (named_imports (import_specifier) @tsspec)) source: (string (string_fragment) @tsmodule))
        (import_statement (import_clause (namespace_import (identifier) @tsns)) source: (string (string_fragment) @tsmodule))
        (import_statement (import_clause (identifier) @tsdefault) source: (string (string_fragment) @tsmodule))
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
_ref_query_cache = {}
_m4_ref_query_cache = {}
_import_query_cache = {}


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


def _get_ref_query(language_name: str):
    if language_name not in _ref_query_cache:
        if language_name not in _language_cache:
            _language_cache[language_name] = get_language(language_name)
        _ref_query_cache[language_name] = _ts.Query(
            _language_cache[language_name], REFERENCE_QUERIES[language_name]
        )
    return _ref_query_cache[language_name]


def _get_m4_ref_query(language_name: str):
    if language_name not in _m4_ref_query_cache:
        if language_name not in _language_cache:
            _language_cache[language_name] = get_language(language_name)
        _m4_ref_query_cache[language_name] = _ts.Query(
            _language_cache[language_name], M4_REFERENCE_QUERIES[language_name]
        )
    return _m4_ref_query_cache[language_name]


def _get_import_query(language_name: str):
    if language_name not in _import_query_cache:
        if language_name not in _language_cache:
            _language_cache[language_name] = get_language(language_name)
        _import_query_cache[language_name] = _ts.Query(
            _language_cache[language_name], IMPORT_QUERIES[language_name]
        )
    return _import_query_cache[language_name]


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


def _definition_names(captures) -> set[str]:
    """Names a file defines (functions, classes, methods; imports are not definers)."""
    names = set()
    for capture_name, nodes in captures.items():
        if capture_name == "import":
            continue
        for node in nodes:
            names.add(node.text.decode("utf-8", errors="replace"))
    return names


def _reference_names(captures) -> set[str]:
    """Names a file references (callee identifiers captured as @ref)."""
    names = set()
    for nodes in captures.values():
        for node in nodes:
            names.add(node.text.decode("utf-8", errors="replace"))
    return names


def _node_text(node) -> str:
    return node.text.decode("utf-8", errors="replace")


def _first_text(caps, name):
    nodes = caps.get(name)
    return _node_text(nodes[0]) if nodes else None


def _python_binding(caps: dict) -> tuple | None:
    """Turn one Python import-query match into ``(local, {module, orig, kind})``."""
    if "imodule" in caps:
        module = _first_text(caps, "imodule")
        # An unaliased whole-module import binds the head segment, which denotes the
        # head package (`import a.b.c` -> `a` -> package `a`), so the module is the head.
        head = module.split(".")[0]
        return head, {"module": head, "orig": None, "kind": "module"}
    if "iorig" in caps:
        return _first_text(caps, "ialias"), {
            "module": _first_text(caps, "iorig"),
            "orig": None,
            "kind": "module",
        }
    if "fmodule" in caps or "frelmodule" in caps:
        relative = "frelmodule" in caps
        module = _first_text(caps, "frelmodule" if relative else "fmodule")
        if "falias" in caps:
            local, orig = _first_text(caps, "falias"), _first_text(caps, "forig")
        else:
            local = orig = _first_text(caps, "fname")
        return local, {
            "module": module,
            "orig": orig,
            "kind": "relative" if relative else "named",
        }
    return None


def _js_binding(caps: dict) -> tuple | None:
    """Turn one JS/TS import-query match into ``(local, {module, orig, kind})``."""
    module = _first_text(caps, "tsmodule")
    if module is None:
        return None
    if "tsspec" in caps:
        spec = caps["tsspec"][0]
        name_node = spec.child_by_field_name("name")
        alias_node = spec.child_by_field_name("alias")
        orig = _node_text(name_node) if name_node is not None else None
        local = _node_text(alias_node) if alias_node is not None else orig
        return local, {"module": module, "orig": orig, "kind": "named"}
    if "tsns" in caps:
        return _first_text(caps, "tsns"), {"module": module, "orig": None, "kind": "module"}
    if "tsdefault" in caps:
        return _first_text(caps, "tsdefault"), {"module": module, "orig": None, "kind": "module"}
    return None


def _import_bindings_from_tree(tree, language_name: str) -> dict[str, dict]:
    """Map each bound local name to its ``{module, orig, kind}`` record.

    A tree-level helper mirroring ``_definition_names``/``_reference_names``: it
    consumes an already-parsed tree so a single cached parse feeds definitions,
    references and import-bindings. Uses ``QueryCursor.matches()`` so each binding
    keeps its own module/orig/local grouped correctly. Languages without an import
    query (the six non-import-aware M2 languages) yield ``{}``.
    """
    if language_name not in IMPORT_QUERIES:
        return {}
    build = _python_binding if language_name == "python" else _js_binding
    matches = _ts.QueryCursor(_get_import_query(language_name)).matches(tree.root_node)
    bindings: dict[str, dict] = {}
    for _pattern_index, caps in matches:
        result = build(caps)
        if result is not None and result[0] is not None:
            bindings[result[0]] = result[1]
    return bindings


def import_bindings(path: str) -> dict[str, dict]:
    """Return ``path``'s import bindings ``{local: {module, orig, kind}}``.

    The file is parsed once and delegated to ``_import_bindings_from_tree``. A file
    whose language is not import-aware (or that has no imports) yields ``{}`` rather
    than an error. Raises ``CodeSymbolsUnavailable`` when tree-sitter is absent.
    """
    _require_tree_sitter()

    ext = os.path.splitext(path)[1].lower()
    language_name = EXT_TO_LANG.get(ext)
    if language_name is None or language_name not in IMPORT_QUERIES:
        return {}

    with open(path, "rb") as f:
        source = f.read()
    tree = get_parser(language_name).parse(source)
    return _import_bindings_from_tree(tree, language_name)


def _m4_references_from_tree(tree, language_name: str):
    """Return a file's call references as ``(bare_names, qualified_pairs)``.

    A tree-level helper (parallel to ``_reference_names``) consuming an
    already-parsed tree, so ``build_codegraph`` runs it on the ONE cached parse.
    ``bare_names`` is the set of bare callee identifiers (``y()``); ``qualified_pairs``
    is the set of ``(object, attribute)`` tuples from attribute/qualified calls
    (``X.y()``) for the four import-aware languages. The obj/attr pairing is read via
    ``QueryCursor.matches()`` so each pair stays grouped (``.captures()`` mis-pairs).
    Languages without an M4 query yield empty sets.
    """
    bare: set[str] = set()
    qualified: set[tuple[str, str]] = set()
    if language_name not in M4_REFERENCE_QUERIES:
        return bare, qualified
    matches = _ts.QueryCursor(_get_m4_ref_query(language_name)).matches(tree.root_node)
    for _pattern_index, caps in matches:
        if "bare" in caps:
            for node in caps["bare"]:
                bare.add(_node_text(node))
        elif "obj" in caps and "attr" in caps:
            qualified.add((_node_text(caps["obj"][0]), _node_text(caps["attr"][0])))
    return bare, qualified


# Source roots searched (in this fixed order) when resolving an absolute dotted
# module: the repo root first, then a conventional ``src/`` layout.
_SOURCE_ROOTS = ("", "src")
# JS/TS relative-specifier resolution precedence (first match wins).
_JS_EXTENSIONS = (".ts", ".tsx", ".js")


def _candidate_in_index(candidate: str, repo_index) -> str | None:
    return candidate if candidate in repo_index else None


def resolve_module(module: str, from_file: str, repo_index) -> str | None:
    """Resolve an import ``module`` to a ``dir``-relative file in ``repo_index``.

    Pure path logic over the ``repo_index`` file set (no filesystem access), so it
    needs no parser. Handles JS/TS relative specifiers (``./x`` — precedence
    ``.ts > .tsx > .js > index``), Python relative imports (``.pkg`` — resolved
    against ``from_file``'s directory, up one level per extra leading dot), and
    absolute dotted Python modules (``pkg.mod`` -> ``pkg/mod.py`` before
    ``pkg/mod/__init__.py``, searched repo-root then ``src/``). Unresolvable
    (stdlib / third-party / path-aliased / absent) -> ``None``.
    """
    if not module:
        return None

    from_dir = os.path.dirname(from_file)

    # JS/TS relative specifier: ./x or ../x (a leading dot FOLLOWED BY a slash).
    if module.startswith("./") or module.startswith("../"):
        base = os.path.normpath(os.path.join(from_dir, module))
        for ext in _JS_EXTENSIONS:
            hit = _candidate_in_index(base + ext, repo_index)
            if hit is not None:
                return hit
        for ext in _JS_EXTENSIONS:
            hit = _candidate_in_index(os.path.join(base, "index" + ext), repo_index)
            if hit is not None:
                return hit
        return None

    # Python relative import: leading dots (no slash), walk up one level per extra dot.
    if module.startswith("."):
        dots = len(module) - len(module.lstrip("."))
        remainder = module[dots:].replace(".", os.sep)
        base = from_dir
        for _ in range(dots - 1):
            base = os.path.dirname(base)
        target = os.path.normpath(os.path.join(base, remainder)) if remainder else base
        # A bare dot (`from . import x`) refers to the package itself, never a sibling
        # module file, so only the __init__.py candidate applies.
        if remainder:
            candidates = (target + ".py", os.path.join(target, "__init__.py"))
        else:
            candidates = (os.path.join(target, "__init__.py"),)
        for candidate in candidates:
            hit = _candidate_in_index(candidate, repo_index)
            if hit is not None:
                return hit
        return None

    # Absolute dotted Python module, searched repo-root then src/.
    modpath = module.replace(".", os.sep)
    for root in _SOURCE_ROOTS:
        base = os.path.join(root, modpath) if root else modpath
        for candidate in (base + ".py", os.path.join(base, "__init__.py")):
            hit = _candidate_in_index(candidate, repo_index)
            if hit is not None:
                return hit
    return None


def _iter_source_files(directory: str):
    """Yield ``(full_path, rel_path, language_name)`` for supported source files.

    Hidden files and directories are skipped; a file whose extension has no M2
    definition or reference query is ignored (it ingests as M1 text elsewhere).
    """
    for root, dirs, names in os.walk(directory):
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        for name in sorted(names):
            if name.startswith("."):
                continue
            ext = os.path.splitext(name)[1].lower()
            language_name = EXT_TO_LANG.get(ext)
            if (
                language_name is None
                or language_name not in LANGUAGE_QUERIES
                or language_name not in REFERENCE_QUERIES
            ):
                continue
            full = os.path.join(root, name)
            yield full, os.path.relpath(full, directory), language_name


def pagerank(adjacency, damping: float = 0.85, max_iters: int = 100, tol: float = 1e-9):
    """Rank nodes by a scipy-free power-iteration PageRank.

    ``adjacency`` maps each node to the nodes it points to (out-edges); in the repo
    map an edge runs from a referencing file to a defining file, so a much-referenced
    definer accumulates rank. Dangling nodes (no out-edges) have their mass
    redistributed uniformly each iteration and the vector is renormalized, so the
    returned scores form a distribution summing to 1.0. Returns ``{node: score}``.
    """
    nodes = set(adjacency)
    for targets in adjacency.values():
        nodes.update(targets)
    nodes = sorted(nodes)
    n = len(nodes)
    if n == 0:
        return {}

    rank = {node: 1.0 / n for node in nodes}
    teleport = (1.0 - damping) / n
    for _ in range(max_iters):
        dangling = sum(rank[node] for node in nodes if not adjacency.get(node))
        base = teleport + damping * dangling / n
        new_rank = {node: base for node in nodes}
        for node in nodes:
            targets = adjacency.get(node)
            if not targets:
                continue
            share = damping * rank[node] / len(targets)
            for target in targets:
                new_rank[target] += share
        total = sum(new_rank.values())
        if total:
            new_rank = {node: score / total for node, score in new_rank.items()}
        delta = sum(abs(new_rank[node] - rank[node]) for node in nodes)
        rank = new_rank
        if delta < tol:
            break
    return rank


def build_repomap(directory: str) -> dict:
    """Build a name-based def/ref graph over ``directory`` and rank files by PageRank.

    Each source file is parsed exactly once; the definition and reference queries
    run on that single cached tree. A file referencing name ``n`` links to every
    other file defining ``n`` (self-references are not edges). Returns a dict with
    ``files`` (sorted), ``ranks`` (file -> score), and ``edges`` (sorted unique
    ``(referencer, definer)`` tuples). Raises ``CodeSymbolsUnavailable`` when the
    optional tree-sitter dependency is absent.
    """
    _require_tree_sitter()

    file_defs: dict[str, set[str]] = {}
    file_refs: dict[str, set[str]] = {}
    for full, rel, language_name in _iter_source_files(directory):
        with open(full, "rb") as f:
            source = f.read()
        parser = get_parser(language_name)
        root = parser.parse(source).root_node
        def_captures = _ts.QueryCursor(_get_query(language_name)).captures(root)
        ref_captures = _ts.QueryCursor(_get_ref_query(language_name)).captures(root)
        file_defs[rel] = _definition_names(def_captures)
        file_refs[rel] = _reference_names(ref_captures)

    definers: dict[str, set[str]] = {}
    for rel, names in file_defs.items():
        for name in names:
            definers.setdefault(name, set()).add(rel)

    files = sorted(file_defs)
    adjacency: dict[str, list[str]] = {rel: [] for rel in files}
    edge_set = set()
    for rel in files:
        for name in file_refs.get(rel, ()):
            for definer in definers.get(name, ()):
                if definer != rel:
                    edge_set.add((rel, definer))
    for src, dst in edge_set:
        adjacency[src].append(dst)
    for rel in adjacency:
        adjacency[rel].sort()

    return {
        "files": files,
        "ranks": pagerank(adjacency),
        "edges": sorted(edge_set),
    }


def build_codegraph(directory: str) -> dict:
    """Build an import-aware typed cross-file graph over ``directory``.

    Each source file is parsed exactly once; the definition, M4-reference and
    import-binding passes run on that single cached tree, and the ``repo_index``
    (the ``dir``-relative file set) is built once. Every reference is resolved
    import-first — a named import bound to a module→file that defines the original
    name, or a whole-module ``X.y()`` whose receiver resolves to a file — and falls
    back to M2 name-based edges keyed on the called name (bare) or the attribute
    (qualified) when it does not resolve. Returns a dict with sorted ``files``; a
    sorted ``edges`` list of ``(from, to, kind, resolution)`` tuples where ``kind``
    is ``imports`` / ``references`` / ``depends_on`` (the deduped union used for
    impact) and ``resolution`` is ``resolved`` / ``name_based``; and the resolution
    diagnostic ``resolved_edges`` / ``name_based_edges`` / ``resolution_rate`` over
    the reference edges. Raises ``CodeSymbolsUnavailable`` when the optional
    tree-sitter dependency is absent.
    """
    _require_tree_sitter()

    file_defs: dict[str, set[str]] = {}
    file_bare: dict[str, set[str]] = {}
    file_qualified: dict[str, set[tuple[str, str]]] = {}
    file_bindings: dict[str, dict[str, dict]] = {}
    for full, rel, language_name in _iter_source_files(directory):
        with open(full, "rb") as f:
            source = f.read()
        tree = get_parser(language_name).parse(source)
        def_captures = _ts.QueryCursor(_get_query(language_name)).captures(tree.root_node)
        file_defs[rel] = _definition_names(def_captures)
        file_bare[rel], file_qualified[rel] = _m4_references_from_tree(tree, language_name)
        file_bindings[rel] = _import_bindings_from_tree(tree, language_name)

    repo_index = set(file_defs)
    definers: dict[str, set[str]] = {}
    for rel, names in file_defs.items():
        for name in names:
            definers.setdefault(name, set()).add(rel)

    import_pairs: set[tuple[str, str]] = set()
    resolved_refs: set[tuple[str, str]] = set()
    name_based_refs: set[tuple[str, str]] = set()

    for rel in file_defs:
        bindings = file_bindings[rel]

        for binding in bindings.values():
            target = resolve_module(binding["module"], rel, repo_index)
            if target is not None and target != rel:
                import_pairs.add((rel, target))

        for name in file_bare[rel]:
            binding = bindings.get(name)
            resolved = None
            if binding is not None and binding["kind"] in ("named", "relative"):
                candidate = resolve_module(binding["module"], rel, repo_index)
                if (
                    candidate is not None
                    and candidate != rel
                    and binding["orig"] in file_defs.get(candidate, ())
                ):
                    resolved = candidate
            if resolved is not None:
                resolved_refs.add((rel, resolved))
            else:
                for definer in definers.get(name, ()):
                    if definer != rel:
                        name_based_refs.add((rel, definer))

        for obj, attr in file_qualified[rel]:
            binding = bindings.get(obj)
            resolved = None
            if binding is not None and binding["kind"] == "module":
                candidate = resolve_module(binding["module"], rel, repo_index)
                if candidate is not None and candidate != rel:
                    resolved = candidate
            if resolved is not None:
                resolved_refs.add((rel, resolved))
            else:
                for definer in definers.get(attr, ()):
                    if definer != rel:
                        name_based_refs.add((rel, definer))

    # A file pair reached by both a resolved and a name-based reference is a single
    # dependency: resolved wins, so each (src, dst) yields at most one references edge
    # and resolution_rate is measured per dependency pair, not per (pair, tag).
    name_based_refs -= resolved_refs

    edges: set[tuple[str, str, str, str]] = set()
    for src, dst in import_pairs:
        edges.add((src, dst, "imports", "resolved"))
    for src, dst in resolved_refs:
        edges.add((src, dst, "references", "resolved"))
    for src, dst in name_based_refs:
        edges.add((src, dst, "references", "name_based"))

    resolved_pairs = import_pairs | resolved_refs
    for src, dst in resolved_pairs | name_based_refs:
        resolution = "resolved" if (src, dst) in resolved_pairs else "name_based"
        edges.add((src, dst, "depends_on", resolution))

    resolved_edges = sum(
        1 for _s, _d, kind, res in edges if kind == "references" and res == "resolved"
    )
    name_based_edges = sum(
        1 for _s, _d, kind, res in edges if kind == "references" and res == "name_based"
    )
    total_refs = resolved_edges + name_based_edges
    return {
        "files": sorted(file_defs),
        "edges": sorted(edges),
        "resolved_edges": resolved_edges,
        "name_based_edges": name_based_edges,
        "resolution_rate": (resolved_edges / total_refs) if total_refs else 0.0,
    }


def _git_capture(directory: str, args) -> str | None:
    """Run ``git -C <directory> <args>``; return stdout, or None if git/repo absent.

    Git-optional (mirrors ``scan.py``'s ``_git_head``): a missing binary, timeout or
    non-zero exit degrades to ``None`` rather than raising, so ``--since`` never hard-
    depends on git.
    """
    try:
        result = subprocess.run(
            ["git", "-C", str(directory), *args],
            capture_output=True, text=True, timeout=5,
            encoding="utf-8", errors="surrogateescape",
        )
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        return None
    if result.returncode != 0:
        return None
    return result.stdout


def _read_git_head(directory: str) -> str | None:
    """Return the ``git_head`` recorded in ``<directory>/.last-update.json``, or None."""
    marker_path = os.path.join(directory, ".last-update.json")
    try:
        with open(marker_path, encoding="utf-8") as f:
            marker = json.load(f)
    except (OSError, json.JSONDecodeError):
        return None
    return marker.get("git_head")


def _since_changed_files(directory: str, graph_files: set[str]) -> list[str]:
    """Derive the ``dir``-relative changed set for ``--since`` from git + the marker.

    Reads ``git_head`` from ``<directory>/.last-update.json``, diffs it against ``HEAD``
    (``git diff --name-only`` emits git-root-relative paths), discovers the git root via
    ``rev-parse --show-toplevel`` to compute the ``dir``-relative prefix, strips it from
    each diff path, drops changes outside ``directory``, and intersects with the graph's
    ``dir``-relative keys. Reconciles the two path spaces instead of assuming they
    coincide. Missing marker/git/root degrades to an empty set.
    """
    git_head = _read_git_head(directory)
    if not git_head:
        return []
    toplevel = _git_capture(directory, ["rev-parse", "--show-toplevel"])
    if toplevel is None:
        return []
    git_root = toplevel.strip()
    # -z: NUL-separate paths and disable core.quotepath, so non-ASCII / newline-bearing
    # filenames are emitted verbatim rather than C-quoted (which would fail the prefix
    # match below and silently drop the change).
    diff = _git_capture(directory, ["diff", "-z", "--name-only", git_head, "HEAD"])
    if diff is None:
        return []

    # git rev-parse --show-toplevel returns a realpath-canonicalized root, so the
    # directory must be canonicalized the same way before computing the prefix —
    # otherwise a symlinked component (e.g. macOS /tmp -> /private/tmp) yields a
    # garbage prefix and every diff path is silently dropped.
    prefix = os.path.relpath(os.path.realpath(directory), os.path.realpath(git_root))
    changed: set[str] = set()
    for path in diff.split("\x00"):
        if not path:
            continue
        norm = os.path.normpath(path)
        if prefix == ".":
            rel = norm
        elif norm == prefix or not norm.startswith(prefix + os.sep):
            continue  # the dir node itself, or a change outside dir
        else:
            rel = norm[len(prefix) + 1:]
        if rel in graph_files:
            changed.add(rel)
    return sorted(changed)


def impact(directory: str, changed_files=None, since: bool = False) -> dict:
    """Return the files that transitively depend on any changed file in ``directory``.

    Builds the typed code graph, derives a reverse adjacency from its ``depends_on``
    edges, and BFS-closes from the changed set — so each impacted file is reported with
    its shortest path back to a changed file (``[impacted, …, changed]``). The changed
    set is either ``changed_files`` (``dir``-relative keys) or, when ``since`` is set,
    derived from ``<directory>/.last-update.json`` ``git_head`` via ``git diff``
    (path-normalized to the graph keys). Only changed files present in the graph seed the
    traversal. Returns a dict with the in-graph ``changed`` set and a sorted ``impacted``
    list of ``{file, path}``. Raises ``CodeSymbolsUnavailable`` when the optional
    tree-sitter dependency is absent.
    """
    _require_tree_sitter()
    if since and changed_files:
        raise ValueError("impact: pass either changed_files or since=True, not both")

    graph = build_codegraph(directory)
    graph_files = set(graph["files"])

    if since:
        changed = _since_changed_files(directory, graph_files)
    else:
        changed = sorted({f for f in (changed_files or []) if f in graph_files})

    reverse_adj: dict[str, set[str]] = {}
    for src, dst, kind, _res in graph["edges"]:
        if kind == "depends_on":
            reverse_adj.setdefault(dst, set()).add(src)

    changed_set = set(changed)
    paths: dict[str, list[str]] = {node: [node] for node in changed_set}
    queue = deque(sorted(changed_set))
    while queue:
        node = queue.popleft()
        for dependent in sorted(reverse_adj.get(node, ())):
            if dependent not in paths:
                paths[dependent] = [dependent] + paths[node]
                queue.append(dependent)

    impacted = sorted(
        (
            {"file": node, "path": path}
            for node, path in paths.items()
            if node not in changed_set
        ),
        key=lambda item: item["file"],
    )
    return {"changed": changed, "impacted": impacted}


def _repomap_ranked(repomap: dict):
    """Return ``(file, score)`` pairs sorted by descending score, then file name."""
    return sorted(repomap["ranks"].items(), key=lambda kv: (-kv[1], kv[0]))


def _repomap_json(repomap: dict) -> str:
    payload = {
        "ranked": [{"file": f, "rank": score} for f, score in _repomap_ranked(repomap)],
        "edges": [{"from": src, "to": dst} for src, dst in repomap["edges"]],
    }
    return json.dumps(payload, indent=2)


def _repomap_table(repomap: dict) -> str:
    lines = ["## Repo Map", "", "| Rank | File | Score |", "| --- | --- | --- |"]
    for position, (file, score) in enumerate(_repomap_ranked(repomap), start=1):
        lines.append(f"| {position} | {file} | {score:.4f} |")
    return "\n".join(lines)


def _codegraph_json(graph: dict) -> str:
    payload = {
        "files": graph["files"],
        "edges": [
            {"from": src, "to": dst, "kind": kind, "resolution": res}
            for src, dst, kind, res in graph["edges"]
        ],
        "resolved_edges": graph["resolved_edges"],
        "name_based_edges": graph["name_based_edges"],
        "resolution_rate": graph["resolution_rate"],
    }
    return json.dumps(payload, indent=2)


def _codegraph_table(graph: dict) -> str:
    lines = [
        "## Code Graph",
        "",
        "| From | To | Kind | Resolution |",
        "| --- | --- | --- | --- |",
    ]
    for src, dst, kind, res in graph["edges"]:
        lines.append(f"| {src} | {dst} | {kind} | {res} |")
    lines.append("")
    lines.append(
        f"resolved: {graph['resolved_edges']}, name-based: {graph['name_based_edges']}, "
        f"resolution rate: {graph['resolution_rate']:.2%}"
    )
    return "\n".join(lines)


def _impact_json(result: dict) -> str:
    payload = {
        "changed": result["changed"],
        "impacted": [
            {"file": item["file"], "path": item["path"]} for item in result["impacted"]
        ],
    }
    return json.dumps(payload, indent=2)


def _impact_table(result: dict) -> str:
    lines = ["## Impact", "", "| Impacted | Path |", "| --- | --- |"]
    for item in result["impacted"]:
        lines.append(f"| {item['file']} | {' <- '.join(item['path'])} |")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Code-wiki generation (deterministic per-file wiki pages under wiki/code/)
# ---------------------------------------------------------------------------

_CODEWIKI_MARKER = "codewiki"


def _slugify(rel: str) -> str:
    """Lowercase *rel* and collapse each non-[a-z0-9] run (separators included) to a single '-'."""
    return re.sub(r"[^a-z0-9]+", "-", rel.lower()).strip("-")


def _codewiki_slug(rel: str) -> str:
    """Injective, deterministic wiki slug for a dir-relative source path *rel*.

    ``_slugify`` alone is lossy (``a-b/c.py`` and ``a/b-c.py`` both slugify to ``a-b-c-py``); the
    8-hex ``sha1`` suffix restores injectivity while the readable prefix aids humans.
    """
    digest = hashlib.sha1(rel.encode("utf-8")).hexdigest()[:8]
    base = _slugify(rel)
    return f"{base}-{digest}" if base else digest


def _codewiki_content(source_path, symbols, deps_out, deps_in, rank) -> str:
    """Render one deterministic code-wiki page (fixed key order, no volatile fields)."""
    fm = ["---", "tags: [source]", "type: code", "source_type: code",
          f"source_path: {json.dumps(source_path)}", f"generated_by: {_CODEWIKI_MARKER}"]
    if deps_out:
        fm.append("links:")
        for target, kind in deps_out:
            fm.append(f'  - {{target: "{target}", type: "{kind}"}}')
    else:
        fm.append("links: []")
    fm.append("---")

    n_fn = sum(1 for s in symbols if s.kind == "function")
    n_cls = sum(1 for s in symbols if s.kind == "class")
    n_dep = len({t for t, _ in deps_out})
    summary = f"Defines {n_fn} function(s), {n_cls} class(es); depends on {n_dep} module(s)."

    body = ["", summary, "", symbols_outline(symbols).rstrip(), "", "## Dependencies Out", ""]
    # ``## Dependencies Out`` uses [[<slug>]] wikilinks (graph.py's third pass turns them into
    # edges) — already filtered to the generated set by the caller, so no pageless target.
    body += ([f"- [[{target}]] ({kind})" for target, kind in deps_out] or ["_none_"])
    body += ["", "## Dependencies In", ""]
    # ``## Dependencies In`` is PLAIN slug text (no [[ ]]) so it creates no spurious reverse edges.
    body += ([f"- {name} ({kind})" for name, kind in deps_in] or ["_none_"])
    body += ["", "## Rank", "", f"- repo-map PageRank: {rank:.6f}", ""]
    return "\n".join(fm) + "\n" + "\n".join(body) + "\n"


def build_codewiki(directory: str, vault: str | None = None) -> list[dict]:
    """Deterministic per-file code-wiki page specs from symbols + graph + repomap.

    Returns a sorted list of ``{"slug", "source_path", "content"}`` specs — one per source file
    in ``directory`` with at least one symbol (``extract_symbols``, imports included) or one
    outbound edge; symbol-less, dependency-less and inbound-only files are skipped. Pure and
    byte-stable (no clock/random; sorted lists; 6-decimal ranks; fixed frontmatter key order), so
    two calls on an unchanged tree return identical specs. ``links:`` and the ``## Dependencies
    Out`` wikilinks are filtered to targets in the generated set. Raises ``CodeSymbolsUnavailable``
    when tree-sitter is absent.
    """
    _require_tree_sitter()
    graph = build_codegraph(directory)
    ranks = build_repomap(directory)["ranks"]

    outbound: dict[str, set] = {}
    inbound: dict[str, set] = {}
    for src, dst, kind, _res in graph["edges"]:
        if kind in ("imports", "references"):
            outbound.setdefault(src, set()).add((dst, kind))
            inbound.setdefault(dst, set()).add((src, kind))

    symbols_by_file: dict[str, list] = {}
    generated: set = set()
    for rel in graph["files"]:
        syms = extract_symbols(os.path.join(directory, rel))
        symbols_by_file[rel] = syms
        if syms or outbound.get(rel):
            generated.add(rel)

    vroot = os.path.realpath(vault) if vault else None
    specs: list[dict] = []
    for rel in graph["files"]:
        if rel not in generated:
            continue
        source_path = rel
        if vroot:
            abs_path = os.path.realpath(os.path.join(directory, rel))
            if abs_path.startswith(vroot + os.sep):
                source_path = os.path.relpath(abs_path, vroot)

        deps_out = sorted(
            (_codewiki_slug(dst), kind)
            for dst, kind in outbound.get(rel, set())
            if dst in generated
        )
        deps_in = sorted(
            (_codewiki_slug(src), kind) for src, kind in inbound.get(rel, set())
        )
        content = _codewiki_content(
            source_path, symbols_by_file[rel], deps_out, deps_in, ranks.get(rel, 0.0)
        )
        specs.append({"slug": _codewiki_slug(rel), "source_path": source_path, "content": content})
    return specs


def _is_codewiki_page(path: str) -> bool:
    """True if the markdown file at *path* carries the ``generated_by: codewiki`` marker."""
    from frontmatter import parse as _parse_fm
    try:
        with open(path, encoding="utf-8") as f:
            fm, _ = _parse_fm(f.read())
    except (OSError, ValueError):
        return False
    return isinstance(fm, dict) and fm.get("generated_by") == _CODEWIKI_MARKER


def write_codewiki(directory: str, vault: str) -> dict:
    """Write per-file code-wiki pages under ``<vault>/wiki/code/`` and prune stale generated pages.

    The ``generated_by: codewiki`` frontmatter marker is the sole authority (no manifest): each
    spec is written (skipping an on-disk file of the same name that lacks the marker — a human
    file), then an unconditional sweep deletes marked pages not in the current set (prunes
    vanished-source and crash-orphan pages) and reports every unmarked file it leaves intact.
    Returns ``{"written", "pruned", "skipped", "count"}`` — ``written`` is the set of pages
    (re)written this run (every generated page, since the content is byte-stable, not just changed
    ones); ``pruned`` the deleted stale pages; ``skipped`` the unmarked human files left intact.
    Raises ``CodeSymbolsUnavailable`` when tree-sitter is absent.
    """
    from frontmatter import atomic_write as _atomic_write

    _require_tree_sitter()
    specs = build_codewiki(directory, vault=vault)
    code_dir = os.path.join(vault, "wiki", "code")
    os.makedirs(code_dir, exist_ok=True)

    current = {spec["slug"] for spec in specs}
    written: list[str] = []
    skipped: list[str] = []
    for spec in specs:
        path = os.path.join(code_dir, spec["slug"] + ".md")
        if os.path.exists(path) and not _is_codewiki_page(path):
            skipped.append(path)  # a human file at a generated slug (disjoint by sha1 — defensive)
            continue
        _atomic_write(path, spec["content"])
        written.append(path)

    pruned: list[str] = []
    for name in sorted(os.listdir(code_dir)):
        if not name.endswith(".md"):
            continue
        path = os.path.join(code_dir, name)
        if not os.path.isfile(path):
            continue  # a directory named "*.md" is not a page
        marked = _is_codewiki_page(path)
        if marked and name[:-3] not in current:
            os.remove(path)
            pruned.append(path)
        elif not marked and path not in skipped:
            skipped.append(path)  # a human file under wiki/code/ — left intact, reported

    return {
        "written": sorted(written),
        "pruned": sorted(pruned),
        "skipped": sorted(skipped),
        "count": len(specs),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Code symbol tools: ranked repo map, import-aware code graph, "
        "and change-impact over a source tree."
    )
    parser.add_argument("directory", help="Directory to scan for source files")
    parser.add_argument(
        "command", choices=["repomap", "codegraph", "impact", "codewiki"], help="Operation to run"
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit JSON instead of a markdown table",
    )
    parser.add_argument(
        "--out",
        metavar="VAULT",
        help="(codewiki) vault path to generate wiki/code/ pages into",
    )
    parser.add_argument(
        "--changed",
        nargs="+",
        metavar="FILE",
        help="(impact) directory-relative changed files to trace impact from",
    )
    parser.add_argument(
        "--since",
        action="store_true",
        help="(impact) derive changed files from <dir>/.last-update.json git_head via git diff",
    )
    args = parser.parse_args(argv)

    if args.command == "repomap":
        repomap = build_repomap(args.directory)
        print(_repomap_json(repomap) if args.json else _repomap_table(repomap))
    elif args.command == "codegraph":
        graph = build_codegraph(args.directory)
        print(_codegraph_json(graph) if args.json else _codegraph_table(graph))
    elif args.command == "codewiki":
        if not args.out:
            parser.error("codewiki requires --out VAULT")
        result = write_codewiki(args.directory, args.out)
        if args.json:
            print(json.dumps(result, indent=2))
        else:
            print(
                f"codewiki: {result['count']} page(s) written, "
                f"{len(result['pruned'])} pruned, {len(result['skipped'])} skipped"
            )
    else:
        if args.changed and args.since:
            parser.error("impact: pass either --changed FILE... or --since, not both")
        if not args.changed and not args.since:
            parser.error("impact requires --changed FILE... or --since")
        result = impact(args.directory, changed_files=args.changed, since=args.since)
        print(_impact_json(result) if args.json else _impact_table(result))


if __name__ == "__main__":
    main()
