"""Observable contracts for the public Slopo runner."""

import json
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
import yaml

from slopo_pre_commit.cli import main, run_check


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
            command, status if invoked == stage else 0, "No similar code found.\n", ""
        )

    monkeypatch.setattr(subprocess, "run", run)
    assert run_check(tmp_path, config) == 1
    assert calls == ["index", "embed", "analyze"][: calls.index(stage) + 1]
    assert ".slopo" in capsys.readouterr().out


@pytest.mark.parametrize(
    "output",
    [
        "No similar pairs found.",
        "Similarity ratio (including exact copies): 0.00% (0/10 units flagged as similar)",
        "No similar code units found for configured similarity and rerank thresholds.",
        "All similar code clusters are in the ignore list.",
        "Calculating similarity...\nNo similar code found.\n",
    ],
)
def test_clean_analysis_passes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, output: str
) -> None:
    """Accept proven clean analyses across supported Slopo output versions."""
    config = _config(tmp_path)
    monkeypatch.setattr(subprocess, "run", _successful_stages(output))
    assert run_check(tmp_path, config) == 0


@pytest.mark.parametrize(
    "output",
    [
        "Similarity ratio (including exact copies): 10.00% (1/10 units flagged as similar)",
        "Analysis finished without a summary.",
        "0 clusters with 0 units including 0 exact copies.",
        "1 clusters with 1 units including 0 exact copies.",
        "1 clusters with 2 units including 3 exact copies.",
        "1 clusters with 2 units including two exact copies.",
        "No similar code found.\n0 clusters with 0 units including 0 exact copies.",
        "No similar code found.\n1 clusters with 2 units including two exact copies.",
        (
            "1 clusters with 2 units including 2 exact copies.\n"
            "1 clusters with 2 units including 2 exact copies."
        ),
        (
            "1 clusters with 2 units including 2 exact copies.\n"
            "Similarity ratio (including exact copies): 0.00% "
            "(0/10 units flagged as similar)"
        ),
        "No similar code found",
        "Warning: No similar code found.",
        (
            "No similar code found.\n"
            "Similarity ratio (including exact copies): 10.00% "
            "(1/10 units flagged as similar)"
        ),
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


@pytest.mark.parametrize(
    "output",
    [
        "1 clusters with 2 units including 2 exact copies.",
        "2 clusters with 5 units including 0 exact copies.",
        (
            "Similarity ratio (excluding exact copies): 0.00% "
            "(0/0 units flagged as similar)\n"
            "Similarity ratio (including exact copies): 100.00% "
            "(2/2 units flagged as similar)"
        ),
    ],
)
def test_duplicate_analysis_reports_unignored_duplicates(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    output: str,
) -> None:
    """Report actionable duplicate failures for both supported summary formats."""
    config = _config(tmp_path)
    monkeypatch.setattr(subprocess, "run", _successful_stages(output))
    assert run_check(tmp_path, config) == 1
    assert "unignored duplicate" in capsys.readouterr().err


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
    captured: list[dict[str, str]] = []

    def run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        isolated = Path(command[command.index("--config") + 1])
        env = kwargs["env"]
        assert isinstance(env, dict)
        captured.append(env)
        assert "source_dir: " + str(source.resolve()) in isolated.read_text()
        assert "supplied-secret" in isolated.read_text()
        assert str(inherited) not in isolated.read_text()
        return subprocess.CompletedProcess(command, 0, "No similar pairs found.\n", "")

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setenv("OPENAI_API_KEY", "consumer-key")
    assert run_check(tmp_path, config) == 0
    assert len(captured) == 3
    assert all(env["OPENAI_API_KEY"] == "consumer-key" for env in captured)


def test_provider_order_key_isolation_and_cache_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    requests: list[dict[str, object]] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            requests.append(
                {
                    "auth": self.headers.get("Authorization"),
                    "body": json.loads(
                        self.rfile.read(int(self.headers["Content-Length"]))
                    ),
                }
            )
            body = json.dumps({"data": [{"embedding": [0.0, 0.0]}]}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:
            return

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    try:
        endpoint = f"http://127.0.0.1:{server.server_port}/v1"
        config = _config(tmp_path)
        captured: list[dict[str, str]] = []

        def run(
            command: list[str], **kwargs: object
        ) -> subprocess.CompletedProcess[str]:
            env = kwargs["env"]
            assert isinstance(env, dict)
            captured.append(env)
            return subprocess.CompletedProcess(
                command, 0, "No similar pairs found.\n", ""
            )

        monkeypatch.setattr(subprocess, "run", run)
        monkeypatch.setenv("NAMED_KEY", "named-secret")
        monkeypatch.setenv("OPENAI_API_KEY", "ambient-secret")
        monkeypatch.setenv("SLOPO_EMBEDDING_API_KEY", "prior-secret")
        original = dict(__import__("os").environ)
        providers: list[tuple[str, str, int, str | None]] = [
            (endpoint, "first", 2, "NAMED_KEY"),
            (endpoint, "later", 2, None),
        ]
        assert run_check(tmp_path, config, providers) == 0
        assert len(requests) == 1
        assert requests[0]["auth"] == "Bearer named-secret"
        assert all(env["SLOPO_EMBEDDING_API_KEY"] == "named-secret" for env in captured)
        assert "ambient-secret" not in captured[0].values()
        assert dict(__import__("os").environ) == original
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


def test_unavailable_providers_fail_before_analysis(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = _config(tmp_path)
    monkeypatch.setattr(
        subprocess, "run", _successful_stages("No similar pairs found.")
    )
    assert (
        run_check(tmp_path, config, [("http://127.0.0.1:1/v1", "model", 2, None)]) == 1
    )


def test_invalid_cli_provider_is_clean_error(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "argv", ["slopo-pre-commit", "--embedding", "bad"])
    with pytest.raises(SystemExit) as error:
        main()
    assert error.value.code == 2
    assert "Traceback" not in capsys.readouterr().err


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


@pytest.mark.parametrize(
    "change",
    [
        {"embedding_model": "openai/changed-model"},
        {"body_node_count_threshold": 20},
        {"embedding_dimensions": 3},
        {"embedding_params": {"api_base": "http://127.0.0.1:9001/v1"}},
    ],
)
def test_config_only_embedding_changes_isolate_cache(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    change: dict[str, object],
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Changed embedding settings never reuse an incompatible database or report."""
    config = _config(tmp_path)
    settings = yaml.safe_load(config.read_text())
    settings.update(
        embedding_model="openai/local-code",
        embedding_dimensions=2,
        embedding_params={"api_base": "http://127.0.0.1:9000/v1"},
    )
    config.write_text(yaml.safe_dump(settings), encoding="utf-8")
    generated: list[Path] = []

    def run(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        isolated = Path(command[command.index("--config") + 1])
        generated.append(isolated)
        effective = yaml.safe_load(isolated.read_text())
        database = Path(effective["db_file"])
        report = Path(effective["report_dir"])
        database.write_text("cached embedding", encoding="utf-8")
        report.mkdir(exist_ok=True)
        (report / "result.html").write_text("cached report", encoding="utf-8")
        return subprocess.CompletedProcess(command, 0, "No similar pairs found.\n", "")

    monkeypatch.setattr(subprocess, "run", run)
    assert run_check(tmp_path, config) == 0
    original = generated[-1]
    assert str(original.parent / "report") in capsys.readouterr().out
    assert run_check(tmp_path, config) == 0
    assert generated[-1] == original
    settings.update(change)
    config.write_text(yaml.safe_dump(settings), encoding="utf-8")
    assert run_check(tmp_path, config) == 0
    changed = generated[-1]
    assert changed != original
    assert str(changed.parent / "report") in capsys.readouterr().out
    effective = yaml.safe_load(changed.read_text())
    assert all(effective[key] == value for key, value in change.items())
    for path in (original, changed):
        assert (path.parent / "slopo.db").read_text() == "cached embedding"
        assert (path.parent / "report" / "result.html").is_file()


@pytest.mark.parametrize(
    ("config_text", "args", "diagnostic"),
    [
        (None, [], "--embedding"),
        (None, ["--config", "missing.yaml"], "missing.yaml"),
        ("source_dir: .\n", ["--config", "missing.yaml"], "missing.yaml"),
        ("[invalid", [], "Slopo setup failed"),
        ("[]", ["--config", "slopo.conf.yaml"], "mapping"),
        (None, ["--source-dir", "missing"], "source_dir"),
    ],
)
def test_setup_errors_do_not_start_pipeline_or_create_config(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    config_text: str | None,
    args: list[str],
    diagnostic: str,
) -> None:
    config = tmp_path / "slopo.conf.yaml"
    if config_text is not None:
        config.write_text(config_text)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["slopo-pre-commit", *args])

    def unexpected_pipeline(*args: object, **kwargs: object) -> None:
        pytest.fail("Setup errors must not run Slopo")

    monkeypatch.setattr(subprocess, "run", unexpected_pipeline)
    assert main() == 1
    assert diagnostic in capsys.readouterr().err
    assert config.exists() == (config_text is not None)
    assert not (tmp_path / ".slopo").exists()
