# Examples

Copyable templates for automating an llm-wiki knowledge vault.

## `wiki-maintenance.yml` — scheduled drift detection → GitHub issue

A GitHub Actions workflow that periodically runs the llm-wiki **read-only health
checks** against your vault and, when it finds drift, opens or updates a single
GitHub issue. It is **non-destructive**: it never edits the vault and never opens
a pull request.

### What it detects

Using only the file-based tools (no database/sidecar needed):

- **Dead links** — alias mismatches and missing wikilink targets (`lint_links.py`).
- **Stale pages** — compiled truth older than the latest timeline entry
  (`--stale`).
- **Unbalanced pages** — many timeline entries since the last rewrite
  (`--unbalanced`).
- **Footnote violations (v2 pages)** — L-1..L-4 (`--footnotes`).
- **Orphans** — pages with no incoming links (`graph.py orphans`). These are
  **reported for visibility but do not by themselves open an issue** (orphan
  pages are frequently intentional). See "Tuning" to include them.

`index.py verify` (disk↔DB consistency) is intentionally **not** used here — it
requires a Postgres/PGlite backend; this template stays file-only so it runs with
just `pip install pyyaml networkx`.

### Install

1. Copy `wiki-maintenance.yml` into your vault repository at
   `.github/workflows/wiki-maintenance.yml`.
2. Ensure your vault repo root contains a `wiki/` directory (and optionally
   `raw/`). If your vault lives in a subdirectory, set `VAULT` in the "Detect
   drift" step to that path.
3. Getting the detection scripts — choose one:
   - **Option A (default in the template):** the workflow checks out the
     `llm-wiki-skill` repo into `.llm-wiki-skill/` and runs its
     `llm-wiki/scripts/`. Adjust the `repository:` slug to your fork/source.
     Anonymous checkout works only if that repo is **public**; for a private
     fork, add a `token:` (a PAT with repo read) to the checkout step.
   - **Option B (vendor):** copy `llm-wiki/scripts/` into your vault repo, delete
     the second checkout step, and point `SCRIPTS` at your vendored path.
4. No secrets to configure — the workflow uses the built-in `GITHUB_TOKEN`
   (`issues: write`) to file the issue.

### Behavior

- Runs weekly (Monday 08:00 UTC) and on manual dispatch (`workflow_dispatch`).
- On drift, finds an open issue titled **"Wiki maintenance drift"** and comments
  the new report on it, or creates one if none exists — so the tracker gets a
  single running issue, not a new one each run.
- On a clean run it does nothing (no empty issue) — the drift guard mirrors
  OpenWiki's empty-artifact guard.

### Tuning

- **Trigger on orphans too:** add `|| grep -qE '^\| [a-z0-9]' "$report"` to the
  drift condition in the "Detect drift" step.
- **Change the schedule:** edit the `cron:` expression.
- **Scope to changed files:** pass `--files <paths...>` to `lint_links.py` if you
  only want to check part of the vault.
