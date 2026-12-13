"""Run Slopo's full analysis pipeline from a pre-commit environment."""

import argparse
import hashlib
import os
import re
import subprocess
import sys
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
    args = parser.parse_args()
    return run_check(Path.cwd(), Path(args.config))


def run_check(repository: Path, config_path: Path) -> int:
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
        work_dir = _cache_directory(repository)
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


def _cache_directory(repository: Path) -> Path:
    """Return a stable cache isolated to this repository worktree."""
    digest = hashlib.sha256(str(repository).encode()).hexdigest()[:12]
    local = repository / ".slopo"
    return (
        repository / f".slopo-check-{digest}"
        if local.is_symlink()
        else local / f"check-{digest}"
    )


def _run_stage(stage: str, config: Path, repository: Path) -> str | None:
    """Run a sibling Slopo executable and return combined diagnostics."""
    executable = Path(sys.executable).with_name("slopo")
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
