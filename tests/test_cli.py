"""Observable contracts for the public Slopo runner."""

import subprocess
import sys
from pathlib import Path

import pytest

from slopo_pre_commit.cli import run_check


@pytest.mark.parametrize(
    ("stage", "status"), [("index", 2), ("embed", 3), ("analyze", 4)]
)
def test_failed_stage_fails_and_reports_location(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    stage: str,
    status: int,
) -> None:
    config = _config(tmp_path)
    calls: list[str] = []

    def run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        invoked = command[-1]
        calls.append(invoked)
        return subprocess.CompletedProcess(
            command, status if invoked == stage else 0, "", ""
        )

    monkeypatch.setattr(subprocess, "run", run)
    assert run_check(tmp_path, config) == 1
    assert calls == ["index", "embed", "analyze"][: calls.index(stage) + 1]
    assert ".slopo" in capsys.readouterr().out


@pytest.mark.parametrize(
    "output",
    [
        "Similarity ratio (including exact copies): 10.00% (1/10 units flagged as similar)",
        "Analysis finished without a summary.",
        (
            "Similarity ratio (including exact copies): 0.00% "
            "(0/10 units flagged as similar)\n"
            "Similarity ratio (including exact copies): 0.00% "
            "(0/10 units flagged as similar)"
        ),
    ],
)
def test_unproven_analysis_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, output: str
) -> None:
    config = _config(tmp_path)
    monkeypatch.setattr(subprocess, "run", _successful_stages(output))
    assert run_check(tmp_path, config) == 1


def test_supplied_config_credentials_and_cache_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = tmp_path / "project.yaml"
    config.write_text(
        "source_dir: source\nembedding_model: ollama/model\n"
        "embedding_dimensions: 768\nembedding_api_key: supplied-secret\n",
        encoding="utf-8",
    )
    source = tmp_path / "source"
    source.mkdir()
    inherited = tmp_path / "shared.db"
    config.write_text(config.read_text() + f"db_file: {inherited}\n", encoding="utf-8")
    captured: list[tuple[list[str], dict[str, object]]] = []

    def run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        isolated = Path(command[command.index("--config") + 1])
        captured.append((command, kwargs))
        assert "source_dir: " + str(source.resolve()) in isolated.read_text()
        assert "supplied-secret" in isolated.read_text()
        assert str(inherited) not in isolated.read_text()
        return subprocess.CompletedProcess(command, 0, "No similar pairs found.\n", "")

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(sys, "executable", "/hook-env/bin/python")
    monkeypatch.setenv("OPENAI_API_KEY", "consumer-key")
    assert run_check(tmp_path, config) == 0
    assert len(captured) == 3
    assert all(call[0][0] == "/hook-env/bin/slopo" for call in captured)
    assert all(call[1]["env"]["OPENAI_API_KEY"] == "consumer-key" for call in captured)


def _config(root: Path) -> Path:
    source = root / "source"
    source.mkdir(exist_ok=True)
    config = root / "slopo.conf.yaml"
    config.write_text(
        "source_dir: source\nembedding_model: ollama/model\nembedding_dimensions: 768\n",
        encoding="utf-8",
    )
    return config


def _successful_stages(output: str):
    def run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(command, 0, output, "")

    return run
