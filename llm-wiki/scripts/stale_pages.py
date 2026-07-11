#!/usr/bin/env python3
"""
Map changed source files to the wiki pages that document them (stale-page detection).

Disk-based and DB-free: reads the canonical markdown in ``wiki/`` and reverses the
source→page links so a source change names the pages that need review. Source pointers
come from *structured* surfaces only — footnote definitions ``[^id]: [[raw/...]]`` (the
lint-enforced v2 citation surface, primary), ``source_path`` frontmatter (source pages),
and any ``[[raw/...]]`` entries in the ``sources:`` frontmatter list.

Usage:
    python stale_pages.py <vault-path>                       # default: scan 'modified'
    python stale_pages.py <vault-path> --since               # durable git-diff signal
    python stale_pages.py <vault-path> --changed raw/a.py ...  # explicit change set
    python stale_pages.py <vault-path> --json
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from frontmatter import parse as _parse_fm
from lint_links import WIKILINK_RE, extract_link_target, parse_footnotes
from extract import NATIVE_EXTENSIONS
import scan


def ext_less(path: str) -> str:
    """Strip a single trailing ``.<ext>`` iff ``<ext>`` is a known source extension.

    Case-folded (``NATIVE_EXTENSIONS`` is lowercase), so ``Main.C`` strips like ``main.c``.
    An extension-less path, or a non-source suffix (``.gz``), passes through unchanged; a
    multi-dot name strips only its last known extension (``foo.min.js`` -> ``foo.min``).
    """
    base, ext = os.path.splitext(path)
    return base if ext.lower() in NATIVE_EXTENSIONS else path


def _page_pointers(fm: dict, body: str):
    """Yield ``(raw_target, via)`` source pointers for one page, in priority order.

    Footnote definitions first (primary), then ``source_path``, then ``sources:``.
    Non-``raw/`` targets (e.g. ``[[wiki/...]]`` page refs) are filtered out.
    """
    # Footnote definitions: the v2 citation surface. Find every [[...]] in each def's
    # text (so an annotated `See [[raw/x/y]] for details.` is not missed) and resolve it.
    _refs, defs = parse_footnotes(body)
    for d in defs:
        for inner in WIKILINK_RE.findall(d.text):
            target = extract_link_target(inner)
            if target.startswith("raw/"):
                yield target, "footnote"

    # source_path: a plain raw/ path WITH its real extension (Source-only pages). Kept
    # verbatim (not run through extract_link_target, which would fold a trailing .md).
    sp = fm.get("source_path")
    if isinstance(sp, str) and sp.strip().startswith("raw/"):
        yield sp.strip(), "source_path"

    # sources: a list of [[...]] wikilinks; keep the raw/ ones (skip [[wiki/...]] refs).
    sources = fm.get("sources")
    if isinstance(sources, list):
        for entry in sources:
            for inner in WIKILINK_RE.findall(str(entry)):
                target = extract_link_target(inner)
                if target.startswith("raw/"):
                    yield target, "sources"


def build_source_index(vault: str | Path) -> dict[str, list[dict]]:
    """Reverse map: normalized raw/ source pointer -> ``[{"page": slug, "via": ...}]``."""
    vault = Path(vault)
    index: dict[str, list[dict]] = {}
    wiki = vault / "wiki"
    seen: set = set()
    if wiki.is_dir():
        for md in sorted(wiki.rglob("*.md")):
            if md.name.endswith(".snapshot.md"):
                continue
            slug = md.stem
            fm, body = _parse_fm(md.read_text(encoding="utf-8", errors="replace"))
            for target, via in _page_pointers(fm, body):
                key = (target, slug)
                if key in seen:
                    continue
                seen.add(key)
                index.setdefault(target, []).append({"page": slug, "via": via})
    return index


def changed_sources(
    vault: str | Path, *, explicit: list[str] | None = None, mode: str = "scan"
) -> tuple[list[str], bool]:
    """Return ``(sources, available)`` for the selected change signal.

    ``explicit`` (caller-supplied) | ``mode="scan"`` (``scan_raw``'s ``modified`` bucket) |
    ``mode="since"`` (the durable ``scan.changed_paths_since_marker`` git-diff). ``available``
    is False only when ``--since`` cannot run (no marker / no git), so the caller can flag
    ``since_unavailable`` rather than emit a false all-clear.
    """
    if explicit is not None:
        return list(explicit), True
    vault = Path(vault)
    if mode == "since":
        paths, available = scan.changed_paths_since_marker(vault)
        raw = [
            p for p in paths
            if p.startswith("raw/") and not os.path.basename(p).startswith(".")
        ]
        return raw, available
    # default: the scan 'modified' bucket (entries are dicts).
    report = scan.scan_raw(vault)
    return [m["path"] for m in report.get("modified", [])], True


def stale_pages(vault: str | Path, changed: list[str]) -> dict:
    """Flag the pages documenting each changed source (two-tier exact / ext-less match)."""
    index = build_source_index(vault)
    stale: list[dict] = []
    matched = 0
    unmatched: list[str] = []
    for source in changed:
        keys = [source]
        el = ext_less(source)
        if el != source:
            keys.append(el)
        by_page: dict[str, str] = {}  # page -> via (first, priority-ordered)
        for key in keys:
            for entry in index.get(key, []):
                by_page.setdefault(entry["page"], entry["via"])
        if by_page:
            matched += 1
            for page in sorted(by_page):
                stale.append({
                    "page": page,
                    "source": source,
                    "via": by_page[page],
                    "reason": "source changed since page was written",
                })
        else:
            unmatched.append(source)
    stale.sort(key=lambda e: (e["source"], e["page"]))
    return {
        "stale": stale,
        "stats": {
            "changed": len(changed),
            "matched_sources": matched,
            "unmatched_sources": sorted(unmatched),
        },
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Map changed sources to the wiki pages that document them."
    )
    parser.add_argument("vault_path", help="Path to the wiki vault")
    parser.add_argument(
        "--changed", nargs="+", metavar="RAW_PATH",
        help="Explicit changed raw/ paths (overrides the default/--since signal)",
    )
    parser.add_argument(
        "--since", action="store_true",
        help="Durable signal: raw/ files changed since .last-update.json git_head",
    )
    parser.add_argument("--json", dest="json_output", action="store_true", help="JSON output")
    args = parser.parse_args(argv)

    vault = Path(args.vault_path)

    if args.changed is not None:
        sources, available = changed_sources(vault, explicit=args.changed)
        mode = "changed"
    elif args.since:
        sources, available = changed_sources(vault, mode="since")
        mode = "since"
    else:
        sources, available = changed_sources(vault, mode="scan")
        mode = "scan"

    result = stale_pages(vault, sources)
    if mode == "since" and not available:
        result["stats"]["since_unavailable"] = True

    if args.json_output:
        print(json.dumps(result, indent=2))
    else:
        if result["stats"].get("since_unavailable"):
            print("--since unavailable (no .last-update.json git_head / no git); nothing to report.")
        elif not result["stale"]:
            print("No stale pages: no documenting page found for the changed sources.")
        else:
            print(f"{len(result['stale'])} stale page reference(s):\n")
            for e in result["stale"]:
                print(f"  * {e['page']}  <-  {e['source']}  ({e['via']})")
        unmatched = result["stats"]["unmatched_sources"]
        if unmatched:
            print(f"\n{len(unmatched)} changed source(s) with no documenting page:")
            for s in unmatched:
                print(f"  ? {s}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
