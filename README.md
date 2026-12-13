# Slopo pre-commit

A reusable [pre-commit](https://pre-commit.com/) hook for
[Slopo](https://github.com/rafal-qa/slopo) semantic duplicate-code detection. It
indexes, embeds, and analyses the configured source tree. Unignored duplicates,
failed stages, and unavailable embedding providers fail the check.

## Setup

Requires Python 3.12 or later and an embedding service. Slopo and its dependencies
are installed in the isolated hook environment; the consuming project does not need
Slopo or uv installed.

Add the hook to `.pre-commit-config.yaml`; no `slopo.conf.yaml` is needed.
This tries local Jina first, then OpenAI:

```yaml
repos:
  - repo: https://github.com/syv-ai/slopo-pre-commit
    rev: v0.2.0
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
Add `.slopo/` and `.slopo-check-*/` to your `.gitignore`. The hook prints the report
location and isolates caches by checkout, source tree, indexing threshold and
embedding configuration. It never creates a config in the project root.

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

## Source selection and optional configuration

By default, the hook scans the repository (`.`), including source in hidden
directories. It excludes common tooling, vendor and generated directories, including
`.git`, `.venv`, `venv`, `env`, `node_modules`, `vendor`, `.slopo`, `.slopo-check-*`,
`build`, `dist`, `__pycache__`, `.cache`, and Python/tool/framework caches. These
exclusions apply at any depth. The scan does not automatically use `.gitignore`.

To narrow the scan, append these entries to the hook's `args` list:

```yaml
          - --source-dir
          - src
          - --exclude
          - "**/tests/**"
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
than falling back to defaults. Without a config, `--embedding` is required: the hook
never chooses a provider or sends source code to an implicit endpoint.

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

MIT. Maintained by [Syv AI](https://syv.ai).
