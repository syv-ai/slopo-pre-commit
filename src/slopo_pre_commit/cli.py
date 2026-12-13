"""Run Slopo's full analysis pipeline from a pre-commit environment."""

import argparse
import hashlib
import json
import math
import os
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import yaml

_SUMMARY = re.compile(
    r"^Similarity ratio \(including exact copies\):\s*"
    r"([0-9]+(?:\.[0-9]+)?%) \(([0-9]+)\/([0-9]+) units flagged as similar\)$",
    re.MULTILINE,
)
_CLEAN_OUTCOMES = {
    "No similar pairs found.",
    "No similar code units found for configured similarity and rerank thresholds.",
    "All similar code clusters are in the ignore list.",
}


def main() -> int:
    """Run Slopo using the selected config in the current repository."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default="slopo.conf.yaml")
    parser.add_argument("--embedding", action="append", nargs="+")
    args = parser.parse_args()
    providers = _parse_providers(args.embedding) if args.embedding else None
    return run_check(Path.cwd(), Path(args.config), providers)


def run_check(
    repository: Path,
    config_path: Path,
    providers: list[tuple[str, str, int, str | None]] | None = None,
) -> int:
    """Execute all Slopo stages and reject ambiguous or unignored duplicates."""
    repository = repository.resolve()
    config_path = (repository / config_path).resolve()
    try:
        config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
        if not isinstance(config, dict):
            raise TypeError("configuration must be a YAML mapping")
        source = config.get("source_dir")
        if not isinstance(source, str) or not source:
            raise ValueError("configuration must set source_dir")
        config["source_dir"] = str((repository / source).resolve())
        if config.get("ignore_file"):
            config["ignore_file"] = str((repository / config["ignore_file"]).resolve())
        if providers is not None:
            provider = _select_provider(providers)
            if provider is None:
                raise ValueError("No configured embedding provider is available")
            base_url, model, dimensions, api_env = provider
            config["embedding_model"] = f"openai/{model}"
            config["embedding_dimensions"] = dimensions
            config["embedding_params"] = {
                **config.get("embedding_params", {}),
                "api_base": base_url,
            }
            os.environ["SLOPO_EMBEDDING_API_KEY"] = (
                os.environ.get(api_env, "") if api_env else "dummy"
            )
            os.environ["LITELLM_DROP_PARAMS"] = "true"
        work_dir = _cache_directory(
            repository, provider if providers is not None else None
        )
        if work_dir.is_symlink():
            raise OSError("Refusing to use linked Slopo cache directory")
        work_dir.mkdir(parents=True, exist_ok=True)
        isolated_config = work_dir / "slopo.conf.yaml"
        if isolated_config.is_symlink():
            raise OSError(
                f"Refusing to overwrite linked Slopo config: {isolated_config}"
            )
        config["db_file"] = str(work_dir / "slopo.db")
        config["report_dir"] = str(work_dir / "report")
        for path in (work_dir / "slopo.db", work_dir / "report"):
            if path.is_symlink():
                raise OSError(f"Refusing to use linked Slopo cache path: {path}")
        isolated_config.write_text(yaml.safe_dump(config), encoding="utf-8")
        report_path = config["report_dir"]
        for stage in ("index", "embed", "analyze"):
            output = _run_stage(stage, isolated_config, repository)
            if output is None:
                print(f"Slopo report: {report_path}")
                return 1
            if stage == "analyze":
                print(f"Slopo report: {report_path}")
                return _check_analysis(output)
    except (OSError, ValueError, TypeError, yaml.YAMLError) as error:
        print(f"Slopo setup failed: {error}", file=sys.stderr)
        return 1
    return 1


def _parse_providers(values: list[list[str]]) -> list[tuple[str, str, int, str | None]]:
    providers = []
    for value in values:
        if len(value) not in (3, 4):
            raise ValueError(
                "--embedding requires BASE_URL MODEL DIMENSIONS [API_KEY_ENV]"
            )
        base_url, model, raw_dimensions = value[:3]
        parsed = urllib.parse.urlsplit(base_url)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.netloc
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError(
                "Embedding endpoint must be a safe http(s) URL without credentials or query"
            )
        try:
            dimensions = int(raw_dimensions)
        except ValueError as error:
            raise ValueError(
                "Embedding dimensions must be a positive integer"
            ) from error
        if dimensions < 1 or not model:
            raise ValueError("Embedding model and dimensions must be valid")
        providers.append(
            (
                base_url.rstrip("/"),
                model,
                dimensions,
                value[3] if len(value) == 4 else None,
            )
        )
    return providers


def _select_provider(
    providers: list[tuple[str, str, int, str | None]],
) -> tuple[str, str, int, str | None] | None:
    for provider in providers:
        base_url, model, dimensions, api_env = provider
        key = os.environ.get(api_env) if api_env else None
        if api_env and not key:
            continue
        request = urllib.request.Request(
            f"{base_url}/embeddings",
            data=json.dumps(
                {
                    "model": model,
                    "input": ["embedding provider readiness check"],
                    "dimensions": dimensions,
                }
            ).encode(),
            headers={
                "Content-Type": "application/json",
                **({"Authorization": f"Bearer {key}"} if key else {}),
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                payload = json.loads(response.read(1024 * 1024))
            vector = payload["data"][0]["embedding"]
            if (
                len(vector) == dimensions
                and vector
                and all(
                    isinstance(item, (int, float)) and math.isfinite(item)
                    for item in vector
                )
            ):
                return provider
        except (
            OSError,
            ValueError,
            KeyError,
            IndexError,
            TypeError,
            urllib.error.URLError,
        ):
            continue
    return None


def _cache_directory(
    repository: Path, provider: tuple[str, str, int, str | None] | None = None
) -> Path:
    """Return a stable cache isolated to this repository worktree."""
    identity = f"{repository}|{provider}"
    digest = hashlib.sha256(identity.encode()).hexdigest()[:12]
    local = repository / ".slopo"
    return (
        repository / f".slopo-check-{digest}"
        if local.is_symlink()
        else local / f"check-{digest}"
    )


def _run_stage(stage: str, config: Path, repository: Path) -> str | None:
    """Run a sibling Slopo executable and return combined diagnostics."""
    executable = Path(sys.executable).with_name(
        "slopo.exe" if os.name == "nt" else "slopo"
    )
    try:
        result = subprocess.run(
            [str(executable), "--config", str(config), stage],
            cwd=repository,
            env=os.environ.copy(),
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as error:
        print(f"Slopo {stage} failed to start: {error}", file=sys.stderr)
        return None
    output = result.stdout + result.stderr
    if output:
        print(output, end="" if output.endswith("\n") else "\n")
    if result.returncode:
        print(
            f"Slopo {stage} failed with exit status {result.returncode}.",
            file=sys.stderr,
        )
        return None
    return output


def _check_analysis(output: str) -> int:
    """Fail closed unless Slopo proves a valid duplicate-free analysis."""
    matches = _SUMMARY.findall(output)
    if not matches:
        if any(line.strip() in _CLEAN_OUTCOMES for line in output.splitlines()):
            print("Slopo passed: no unignored similar code units detected.")
            return 0
        print("Slopo analyze failed: missing or malformed summary", file=sys.stderr)
        return 1
    if len(matches) != 1:
        print("Slopo analyze failed: ambiguous summary", file=sys.stderr)
        return 1
    ratio, duplicate_count, total_count = matches[0]
    duplicates, total = int(duplicate_count), int(total_count)
    if duplicates > total:
        print("Slopo analyze failed: invalid duplicate count", file=sys.stderr)
        return 1
    if duplicates:
        print("Slopo failed: unignored duplicate code detected", file=sys.stderr)
        print(f"Duplicate units: {duplicates}/{total} ({ratio})")
        print("Review the Slopo ignore_file for reviewed exceptions.")
        return 1
    print(f"Slopo passed: {duplicates}/{total} duplicate units ({ratio}).")
    return 0
