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

Install and pin the hook revision:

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
using them. The hook performs no extra service/network readiness checks.

## GitHub Actions

This example runs a local OpenAI-compatible Ollama endpoint in CI, pulls the model,
and then runs the pinned hook:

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
```
