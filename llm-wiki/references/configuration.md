# Configuration reference

Single source of truth for every environment variable the llm-wiki Python
pipeline reads. All are **optional** — with none set, the pipeline runs in a
fully local / no-network mode (null embedding provider, no query expansion,
embedded PGlite via the sidecar). Set only the ones you need.

Providers are chosen by a `<AREA>_PROVIDER` variable, with the API key resolved
through a documented fallback chain so a single `ANTHROPIC_API_KEY` /
`OPENAI_API_KEY` can serve multiple areas.

## Embeddings (`embeddings.py`)

Used for semantic search vectors.

| Variable | Purpose | Default / fallback |
|---|---|---|
| `EMBEDDING_PROVIDER` | Force the provider: `openai`/`remote`, `local`, or `null` | auto-detect: API key present → remote; else sentence-transformers installed → local; else null |
| `EMBEDDING_API_KEY` | API key for the remote provider | falls back to `OPENAI_API_KEY` |
| `EMBEDDING_BASE_URL` | Custom OpenAI-compatible endpoint (e.g. `http://localhost:11434/v1` for Ollama) | official OpenAI endpoint |
| `EMBEDDING_MODEL` | Embedding model name | `text-embedding-3-small` |
| `EMBEDDING_DIMENSION` | Override the vector dimension (auto-probed if unset) | provider default |

## Query expansion (`expansion.py`)

Used to generate query paraphrases for better retrieval recall. Every failure
path degrades to no expansion, so a missing key never breaks a query.

| Variable | Purpose | Default / fallback |
|---|---|---|
| `EXPANSION_PROVIDER` | Force the provider: `anthropic` or `openai` | auto-detect from the key chain below |
| `EXPANSION_API_KEY` | API key for the expansion provider | falls back to `ANTHROPIC_API_KEY`, then `OPENAI_API_KEY` |
| `EXPANSION_BASE_URL` | Custom OpenAI-compatible endpoint | provider default |
| `EXPANSION_MODEL` | Model name | anthropic: `claude-haiku-4-5-20251001`; openai: `gpt-4o-mini` |

## Shared credential keys

Referenced as fallbacks by both areas above, so one key can serve several
providers:

| Variable | Used by |
|---|---|
| `ANTHROPIC_API_KEY` | expansion (anthropic) |
| `OPENAI_API_KEY` | embeddings (remote), expansion (openai) |

## Index / database (`index.py`)

| Variable | Purpose | Default |
|---|---|---|
| `DATABASE_URL` | Connect to a native Postgres instead of the embedded PGlite sidecar | unset → use the sidecar |
| `PGLITE_URL` | URL of the PGlite sidecar JSON-RPC server | `http://localhost:5488` |

## Notes

- **Precedence** is always: an explicit `<AREA>_*` variable wins over its shared
  fallback (e.g. `EMBEDDING_API_KEY` over `OPENAI_API_KEY`).
- **No key set** is a supported mode: embeddings fall back to keyword-only search
  (null provider), expansion is skipped, and the DB uses the local sidecar.
- Each script's `--help` / module docstring lists the variables it reads; this
  page is the consolidated reference across scripts. When adding a new
  provider-selected variable to a script, add it here in the same commit so this
  file stays the single source of truth.
