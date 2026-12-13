"""Exercise real embeddings and isolated hook installation over loopback HTTP."""

import collections.abc as c
import contextlib
import json
import os
import shutil
import subprocess
import sys
import threading
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
import yaml


@dataclass
class Endpoint:
    """Record public HTTP requests and optionally redirect after readiness."""

    url: str = ""
    requests: list[tuple[str | None, dict[str, object]]] = field(default_factory=list)
    redirect: str | None = None
    unavailable: bool = False


@contextlib.contextmanager
def endpoint() -> c.Iterator[Endpoint]:
    """Serve the standard OpenAI embedding response on a loopback socket."""
    state = Endpoint()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            state.requests.append((self.headers.get("Authorization"), body))
            if state.unavailable:
                self.send_response(503)
                self.end_headers()
                return
            if state.redirect and len(state.requests) > 1:
                self.send_response(307)
                self.send_header("Location", state.redirect + "/embeddings")
                self.end_headers()
                return
            inputs = body["input"]
            if isinstance(inputs, str):
                inputs = [inputs]
            response = json.dumps(
                {
                    "object": "list",
                    "model": body["model"],
                    "data": [
                        {"object": "embedding", "index": index, "embedding": [1.0, 0.0]}
                        for index in range(len(inputs))
                    ],
                    "usage": {"prompt_tokens": 10, "total_tokens": 10},
                }
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(response)))
            self.end_headers()
            self.wfile.write(response)

        def log_message(self, format: str, *args: object) -> None:
            return

    server = HTTPServer(("127.0.0.1", 0), Handler)
    state.url = f"http://127.0.0.1:{server.server_port}/v1"
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    try:
        yield state
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


def project(root: Path) -> None:
    """Write a function large enough for Slopo's default body threshold."""
    source = root / "source"
    source.mkdir()
    (source / "example.py").write_text(
        "def calculate_total(values):\n"
        "    total = 0\n"
        "    for value in values:\n"
        "        if value > 0:\n"
        "            total += value * 2\n"
        "        else:\n"
        "            total -= value\n"
        "    return total\n",
        encoding="utf-8",
    )
    (root / "slopo.conf.yaml").write_text(
        "source_dir: source\nembedding_model: openai/unused\nembedding_dimensions: 2\n",
        encoding="utf-8",
    )


def cli_environment(root: Path) -> dict[str, str]:
    """Keep consumer executables and ambient keys out of the hook runtime."""
    trap = root / "consumer-bin"
    trap.mkdir()
    for name in ("slopo", "slopo-pre-commit"):
        executable = trap / name
        executable.write_text("#!/bin/sh\nexit 99\n", encoding="utf-8")
        executable.chmod(0o755)
    env = dict(os.environ)
    env.update(
        PATH=str(trap),
        NAMED_KEY="loopback-secret",
        OPENAI_API_KEY="ambient-secret",
        SLOPO_EMBEDDING_API_KEY="unselected-secret",
        LITELLM_LOCAL_MODEL_COST_MAP="True",
    )
    return env


def run_cli(root: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
    """Invoke the installed public CLI with a hostile consumer PATH."""
    return subprocess.run(
        [
            sys.executable,
            str(Path(sys.executable).with_name("slopo-pre-commit")),
            *args,
        ],
        cwd=root,
        env=cli_environment(root),
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


@pytest.mark.parametrize("model", ["local-code", "text-embedding-3-small"])
def test_cli_real_embedding_auth_and_unavailable_fallback(
    tmp_path: Path, model: str
) -> None:
    project(tmp_path)
    with endpoint() as unavailable, endpoint() as selected, endpoint() as later:
        unavailable.unavailable = True
        result = run_cli(
            tmp_path,
            [
                "--embedding",
                unavailable.url,
                model,
                "2",
                "--embedding",
                selected.url,
                model,
                "2",
                "NAMED_KEY",
                "--embedding",
                later.url,
                model,
                "2",
            ],
        )
        assert result.returncode == 0, result.stdout + result.stderr
        assert "Slopo passed" in result.stdout
        assert len(unavailable.requests) == 1
        assert later.requests == []
        assert len(selected.requests) >= 2
        for auth, body in selected.requests:
            assert auth == "Bearer loopback-secret"
            assert body["model"] == model
            if model.startswith("text-embedding-3"):
                assert body["dimensions"] == 2
            else:
                assert "dimensions" not in body
        assert any(
            "calculate_total" in json.dumps(body["input"])
            for _, body in selected.requests[1:]
        )
        assert list((tmp_path / ".slopo").glob("*/slopo.db"))


def test_cli_embedding_redirect_after_healthy_probe_fails_closed(
    tmp_path: Path,
) -> None:
    project(tmp_path)
    with endpoint() as selected, endpoint() as destination, endpoint() as later:
        selected.redirect = destination.url
        result = run_cli(
            tmp_path,
            [
                "--embedding",
                selected.url,
                "local-code",
                "2",
                "NAMED_KEY",
                "--embedding",
                later.url,
                "local-code",
                "2",
            ],
        )
        assert result.returncode == 1, result.stdout + result.stderr
        assert len(selected.requests) >= 2
        assert destination.requests == []
        assert later.requests == []
        assert "Slopo passed" not in result.stdout
        assert "Slopo embed failed" in result.stderr


def test_installed_remote_style_pre_commit_runs_full_pipeline(tmp_path: Path) -> None:
    """Install the real manifest from a committed checkout, not a local hook."""
    root = Path(__file__).resolve().parents[1]
    revision = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=root,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    project(tmp_path)
    with endpoint() as selected:
        config = {
            "default_language_version": {"python": sys.executable},
            "repos": [
                {
                    "repo": root.as_uri(),
                    "rev": revision,
                    "hooks": [
                        {
                            "id": "slopo",
                            "args": [
                                "--embedding",
                                selected.url,
                                "local-code",
                                "2",
                                "NAMED_KEY",
                            ],
                        }
                    ],
                }
            ],
        }
        (tmp_path / ".pre-commit-config.yaml").write_text(
            yaml.safe_dump(config), encoding="utf-8"
        )
        git = shutil.which("git")
        assert git is not None
        subprocess.run([git, "init", "-q"], cwd=tmp_path, check=True)
        subprocess.run([git, "add", "."], cwd=tmp_path, check=True)
        env = cli_environment(tmp_path)
        tools = tmp_path / "system-bin"
        tools.mkdir()
        (tools / "git").symlink_to(git)
        env["PATH"] += os.pathsep + str(tools) + os.pathsep + os.defpath
        env["PRE_COMMIT_HOME"] = str(tmp_path / "hook-cache")
        result = subprocess.run(
            [sys.executable, "-m", "pre_commit", "run", "--all-files", "--verbose"],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
            timeout=300,
            check=False,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        assert "Slopo passed" in result.stdout
        assert len(selected.requests) >= 2
        assert all(auth == "Bearer loopback-secret" for auth, _ in selected.requests)
        assert any(
            "calculate_total" in json.dumps(body["input"])
            for _, body in selected.requests[1:]
        )
        assert list((tmp_path / ".slopo").glob("*/slopo.db"))
