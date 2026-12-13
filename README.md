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

### Hook configuration with OpenAI fallback

Add the hook to `.pre-commit-config.yaml`. This tries local Jina first, then OpenAI:

```yaml
repos:
  - repo: https://github.com/syv-ai/slopo-pre-commit
    rev: v0.1.0
    hooks:
      - id: slopo
        args:
          - --embedding
          - http://localhost:8080/v1
          - jina-code-embeddings-0.5b
          - "896"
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

Set `OPENAI_API_KEY` in your environment to enable the optional OpenAI fallback.
No API key is needed for the local llama.cpp server. Never commit API keys.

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

This runs the same hook with the recommended local Jina model and the configuration
above. The Docker server downloads the GGUF model when it starts:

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
      - run: |
          docker run -d --name llama-server -p 127.0.0.1:8080:8080 \
            ghcr.io/ggml-org/llama.cpp:server \
            -hf jinaai/jina-code-embeddings-0.5b-GGUF:IQ4_XS \
            --embedding --pooling last --ctx-size 32768 \
            --alias jina-code-embeddings-0.5b --host 0.0.0.0 --port 8080
      - run: |
          for attempt in $(seq 1 120); do
            if curl -fsS --max-time 2 http://localhost:8080/health; then
              exit 0
            fi
            sleep 2
          done
          docker logs llama-server
          exit 1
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
