# Slopo pre-commit

A reusable [pre-commit](https://pre-commit.com/) hook for
[Slopo](https://github.com/rafal-qa/slopo) semantic duplicate-code detection. It
indexes, embeds, and analyses the configured source tree. Unignored duplicates,
failed stages, and unavailable embedding providers fail the check.

## Setup

Requires Python 3.12 or later and an embedding service. Slopo 0.5.1 and its
dependencies are installed in the isolated hook environment; the consuming project
does not need Slopo or uv installed.

Commit a `slopo.conf.yaml` describing the source tree:

```yaml
source_dir: src
source_dir_exclude:
  - "**/tests/**"
```

Add the hook to `.pre-commit-config.yaml`:

```yaml
repos:
  - repo: https://github.com/syv-ai/slopo-pre-commit
    rev: v0.1.0
    hooks:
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

Each repeatable `--embedding` takes `BASE_URL MODEL DIMENSIONS [API_KEY_ENV]`.
The URL is the OpenAI-compatible base URL, normally ending in `/v1`, not the
`/embeddings` URL. The last argument names an environment variable, not a key.
Omit it for an unauthenticated local service. Remove the second provider if remote
fallback is not wanted.

For the local example, start Ollama and run
`ollama pull unclemusclez/jina-embeddings-v2-base-code`. Set `OPENAI_API_KEY` in
your environment to enable the optional OpenAI fallback. Never commit API keys.

Run `pre-commit install`, then `pre-commit run slopo --all-files`.
Use `args: [--config, path/to/slopo.conf.yaml, ...]` for another config path.
Add `.slopo/` and `.slopo-check-*/` to your `.gitignore`. The hook prints the report
location and isolates caches by checkout and embedding configuration. Configure
Slopo thresholds, exclusions, and reviewed duplicate exceptions in its config.

## Provider selection and privacy

Providers are tried in order using a five-second embeddings request containing
harmless fixed text. Missing named keys, failed requests, and invalid or
wrong-dimension vectors cause the next provider to be tried. The first working
provider is used for the entire analysis; the hook does not switch mid-analysis.
If none work, the check fails. For models other than `text-embedding-3*`, dimensions
are validated against the returned vector rather than sent as an API parameter.

Remote providers receive source code. Listing a remote fallback explicitly permits
that transfer when earlier providers are unavailable; assess its privacy terms
first. Changing embedding models can change duplicate decisions. Local-only
configurations should list only local endpoints.

Only the named key is used for an explicit provider. Providers without a key name
use a non-secret placeholder required by Slopo's OpenAI client; unrelated ambient
credentials are not used. Selected keys are passed through the child environment,
not written to generated configuration. Both probes and actual OpenAI-compatible
embedding requests refuse redirects.

For advanced native-provider configuration, omit `--embedding` and specify Slopo
embedding settings in `slopo.conf.yaml`. Native provider credentials follow Slopo
conventions. Redirect refusal applies to LiteLLM's synchronous OpenAI-compatible
transport; other native transports retain their own behaviour.

## GitHub Actions

This runs the same hook with a local Ollama service and the configuration above:

```yaml
name: Slopo
on: [push, pull_request]
jobs:
  slopo:
    runs-on: ubuntu-latest
    timeout-minutes: 20
    permissions:
      contents: read
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: "3.12"
      - run: python -m pip install pre-commit
      - run: docker run -d --name ollama -p 11434:11434 ollama/ollama
      - run: |
          for attempt in $(seq 1 30); do
            if curl -fsS --max-time 2 http://localhost:11434/api/tags; then
              exit 0
            fi
            sleep 1
          done
          docker logs ollama
          exit 1
      - run: docker exec ollama ollama pull unclemusclez/jina-embeddings-v2-base-code
      - run: pre-commit run slopo --all-files
```

For remote providers, supply the named key through GitHub Actions secrets and the
hook step's environment. No remote key is required for this local-only CI example.

## Development

```bash
uv sync --all-groups
uv run pytest
uv run ruff check
uv run ruff format --check
uv run python -m build
uv run pre-commit validate-manifest .pre-commit-hooks.yaml
```

The suite exercises the real Slopo pipeline against loopback embedding servers and
installs the committed hook into a fresh pre-commit environment. Commit code changes
before running the installation test. No external embedding provider is needed;
installing dependencies requires package-index access.

## License

MIT. Maintained by [Syv AI](https://github.com/syv-ai).
