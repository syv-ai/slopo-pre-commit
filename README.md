# Slopo pre-commit

A reusable [pre-commit](https://pre-commit.com/) hook for
[Slopo](https://github.com/rafal-qa/slopo) semantic duplicate-code detection. It
indexes, embeds, and analyses the configured source tree. Unignored duplicates,
failed stages, and unavailable embedding providers fail the check.

## Setup

Requires Python 3.12 or later and an embedding service. Slopo and its dependencies
are installed in the isolated hook environment; the consuming project does not need
Slopo or uv installed. No `slopo.conf.yaml` is needed.

### Recommended local model: Jina with llama.cpp

Install [llama.cpp](https://github.com/ggml-org/llama.cpp) and start the
896-dimensional Jina code embedding model with IQ4_XS quantisation:

```bash
llama serve -hf jinaai/jina-code-embeddings-0.5b-GGUF:IQ4_XS \
  --embedding --pooling last --ctx-size 32768 \
  --alias jina-code-embeddings-0.5b --port 8080
```

The first run downloads the model from Hugging Face. Keep the server running while
the hook runs. The embedding flags enable the correct pooling, the alias fixes the
API model name, and the explicit port matches the endpoint below. Older llama.cpp
installations can use `llama-server` instead of `llama serve`.

### Example 1: a single embedding model

Add this to `.pre-commit-config.yaml` to use only the local Jina model:

```yaml
repos:
  - repo: https://github.com/syv-ai/slopo-pre-commit
    rev: v0.2.0
    hooks:
      - id: slopo
        args:
          - --embedding
          - http://localhost:8080/v1 # API base URL; 8080 is the server port
          - jina-code-embeddings-0.5b # Model ID matching the server alias
          - "896" # Embedding dimensions, not a port
```

No API key is needed for the local server.

### Example 2: two embedding models with fallback

This tries local Jina first, then OpenAI if the local service is unavailable. Set
`OPENAI_API_KEY` in your environment to enable the OpenAI fallback. OpenAI receives
source code when selected; omit the second provider to keep embeddings local.

```yaml
repos:
  - repo: https://github.com/syv-ai/slopo-pre-commit
    rev: v0.2.0
    hooks:
      - id: slopo
        args:
          - --embedding
          - http://localhost:8080/v1 # First provider's API base URL and port
          - jina-code-embeddings-0.5b # Local model ID
          - "896" # Local model's embedding dimensions
          - --embedding
          - https://api.openai.com/v1 # Fallback provider's API base URL
          - text-embedding-3-small # OpenAI model ID
          - "1536" # OpenAI model's embedding dimensions
          - OPENAI_API_KEY # Optional: environment variable NAME, never the key
```

Each repeatable `--embedding` takes `BASE_URL MODEL DIMENSIONS [API_KEY_ENV]`.
The URL is the OpenAI-compatible base URL, normally ending in `/v1`, not the
`/embeddings` URL. The optional fourth argument names the environment variable
containing the provider's API key. Never put the key itself in the YAML.
The first working provider is used for the entire check; if none work, it fails.

Run `pre-commit install`, then `pre-commit run slopo --all-files`.
Add `.slopo/` and `.slopo-check-*/` to your `.gitignore`. The hook prints the report
location and isolates caches by checkout, source tree, indexing threshold and
embedding configuration. It never creates a config in the project root.

## Source selection and optional configuration

By default, the hook scans the repository (`.`), including source in hidden
directories. It excludes common tooling, vendor and generated directories, including
`.git`, `.venv`, `venv`, `env`, `node_modules`, `vendor`, `.slopo`, `.slopo-check-*`,
`build`, `dist`, `__pycache__`, `.cache`, and Python/tool/framework caches. These
exclusions apply at any depth. The scan does not automatically use `.gitignore`.

To narrow the scan, append these entries to the hook's `args` list:

```yaml
          - --source-dir
          - src # Source directory, relative to the repository root
          - --exclude
          - "**/tests/**" # Exclusion pattern, relative to the source directory
```

`--source-dir` overrides the source path. Repeat `--exclude` to append
.gitignore-style patterns, relative to the selected source directory. Use
`--ignore-file path/to/slopo.ignore.txt` for reviewed duplicate exceptions without
YAML; otherwise Slopo uses `slopo.ignore.txt` in the repository root. Source and
ignore-file paths are resolved relative to the repository root, not the config.
A missing source directory fails the check.

Existing `slopo.conf.yaml` files are still read automatically. For advanced Slopo
settings such as similarity thresholds or native providers, keep an optional config
or select another with `--config path/to/slopo.conf.yaml`. Configured projects
retain their configured exclusions instead of the no-config defaults; CLI exclusions
append to them. Missing explicit configs and invalid configs fail the check rather
than falling back to defaults. Without a config, `--embedding` is required.

## Automatic upstream updates

Automation is **off by default**. The daily Slopo update workflow inspects stable
upstream releases; manual runs default to `dry_run: true`. Nothing is updated or
published while the repository variable `SLOPO_AUTOMATION_ENABLED` is unset or is
not exactly `true`.

When ready, allow GitHub Actions to create pull requests and set that variable to
`true`. Repository protections must permit the bot's normal merge; automation
never bypasses them. No personal access token or repository auto-merge setting is
needed. To stop future writes, unset the variable.

Enabled runs resolve and test the newest usable, non-yanked PyPI release newer
than the current Slopo pin (never backfilling 0.5.1). A bot PR assigned to
`saattrupdan` aligns the package version, exact Slopo pin, lock and both examples.
Explicitly dispatched CI gates a head-SHA-guarded merge, followed by main CI and an
immutable matching GitHub tag/release. Privileged jobs use trusted main code and
read candidate metadata only; they never install candidate dependencies. Daily
runs retry missed CI dispatches and incomplete publication. Policy denials and
version/tag collisions fail visibly rather than weakening repository protections.

## License

[AGPL-3.0-only](LICENSE). Copyright (c) 2026 [Syv AI](https://syv.ai).
