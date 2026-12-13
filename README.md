# Slopo pre-commit

A reusable pre-commit hook that runs Slopo 0.5.1 over the configured source tree.
It indexes, embeds, and analyses the full tree; unignored duplicate code fails the
commit. Slopo and its dependencies are installed in pre-commit's isolated Python
environment, independently of the consumer project's dependencies.

## Setup

Install pre-commit and commit a `slopo.conf.yaml` configuration. For example:

```yaml
source_dir: src
source_dir_exclude:
  - "**/tests/**"
embedding_model: ollama/unclemusclez/jina-embeddings-v2-base-code
embedding_dimensions: 768
```

Install and pin the hook revision. For example, the following repeatable hook
arguments configure an explicitly ordered local endpoint followed by OpenAI:

```yaml
repos:
  - repo: https://github.com/syv-ai/slopo-pre-commit
    rev: v0.1.0
    hooks:
      - id: slopo
```

Then run `pre-commit install`. Slopo's default configuration path is
`slopo.conf.yaml`; change it by setting the hook `args` to `--config path/to/file`.
The hook manages a worktree-local cache beneath `.slopo/` (or a sibling if `.slopo`
is a symlink) and prints the report location after analysis.

## Embeddings and privacy

The example uses a local Ollama model. Install Ollama, then run
`ollama pull unclemusclez/jina-embeddings-v2-base-code` before committing. Local
models avoid sending code to a third party. For remote providers, set credentials
using Slopo's supported `SLOPO_EMBEDDING_API_KEY` environment variable or the
provider's environment variables; do not commit secrets. Remote embedding providers
receive source-code content, so assess their data-handling and privacy terms before
using them. Configure providers in order with repeated hook arguments. The first provider that
answers a bounded embeddings readiness request is used for the entire analysis; the
request uses harmless fixed text. Provider order explicitly consents to sending source
to the selected endpoint. For example, try a local endpoint before OpenAI:

```yaml
      - id: slopo
        args:
          - --embedding
          - http://localhost:11434/v1
          - unclemusclez/jina-embeddings-v2-base-code
          - "768"
          - --embedding
          - https://api.openai.com/v1
          - text-embedding-3-small
          - "1536"
          - OPENAI_API_KEY
```

The API-key variable name is optional. Only explicitly named environment variables
are used; endpoints without one receive a transport placeholder key because Slopo's
embedding client requires a key, but inherited credentials are not used. For these
OpenAI-compatible endpoints, both the readiness probe and actual embedding requests
refuse redirects. Each Slopo stage runs through the hook environment's Python, using
LiteLLM's supported synchronous HTTP client setting rather than a consumer executable.
Providers are probed before analysis and are not changed mid-analysis. Changing embedding models can change which code is classified as a
duplicate.

For advanced configuration, omit the hook arguments and provide embedding settings
in `slopo.conf.yaml` instead. The redirect-refusing transport applies to LiteLLM's
synchronous OpenAI-compatible path; other native provider transports retain their
own behaviour.

## GitHub Actions

This example runs Ollama in CI, waits for service readiness, and then runs the pinned
hook:

```yaml
name: Slopo
on: [push, pull_request]
jobs:
  slopo:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: "3.12"
      - uses: astral-sh/setup-uv@v5
      - run: uv tool install pre-commit
      - run: curl -fsSL https://ollama.com/install.sh | sh
      - run: ollama serve &
      - run: ollama pull unclemusclez/jina-embeddings-v2-base-code
      - run: |
          ready=false
          for attempt in $(seq 1 30); do
            if curl -fsS http://localhost:11434/api/tags >/dev/null; then
              ready=true
              break
            fi
            sleep 1
          done
          test "$ready" = true
      - run: pre-commit run --all-files
```

The Ollama service uses the example model endpoint expected by Slopo's Ollama
provider. For other local embedding services or remote providers, configure Slopo
accordingly and provide credentials through GitHub Actions secrets/environment.

## Development

```bash
uv sync --all-groups
uv run pytest
uv run ruff check
uv run ruff format --check
uv run python -m build
uv run pre-commit validate-manifest .pre-commit-hooks.yaml
```

The suite includes loopback HTTP embedding tests and installs the real hook manifest
from the checkout's committed `HEAD` in a fresh pre-commit environment. Commit local
implementation changes before running the installation test. No external embedding
provider is needed; installing the hook dependencies requires package-index access.
