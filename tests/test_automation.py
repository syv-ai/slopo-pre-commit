"""Exercise metadata and unattended release outcomes without remote writes."""

import base64
import collections.abc as c
import copy
import importlib.util
import io
import json
import subprocess
import sys
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location(
    "slopo_automation",
    Path(__file__).resolve().parents[1] / "scripts/slopo_automation.py",
)
assert SPEC is not None and SPEC.loader is not None
automation = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(automation)

REPOSITORY = "owner/slopo-pre-commit"
BASE = "a" * 40
CANDIDATE = "b" * 40
MERGED = "c" * 40
BOT = "github-actions[bot]"


def files(release: str = "0.2.0", pin: str = "0.5.1") -> dict[str, str]:
    """Provide independent, small examples of uv's public lock format."""
    return {
        "pyproject.toml": (
            f'[project]\nname = "slopo-pre-commit"\nversion = "{release}"\n'
            f'dependencies = ["slopo=={pin}"]\n'
        ),
        "README.md": f"Example one\n  rev: v{release}\nExample two\n  rev: v{release}\n",
        "uv.lock": (
            'version = 1\n[[package]]\nname = "slopo-pre-commit"\n'
            f'version = "{release}"\nsource = {{ editable = "." }}\n'
            'dependencies = [{ name = "slopo" }]\n'
            "[package.metadata]\n"
            f'requires-dist = [{{ name = "slopo", specifier = "=={pin}" }}]\n'
            f'[[package]]\nname = "slopo"\nversion = "{pin}"\n'
            'source = { registry = "https://pypi.org/simple" }\n'
        ),
    }


class Repository(automation.GitHub):
    """Model the exercised GitHub REST contract, including guarded merges."""

    def __init__(self) -> None:
        super().__init__(REPOSITORY)
        self.snapshots = {BASE: files(), CANDIDATE: files("0.9.1", "0.9.1")}
        self.refs = {"main": BASE}
        self.pr = None
        self.run = None
        self.runs = {}
        self.tags = {}
        self.releases = {}
        self.writes = []
        self.entries = {}
        self.changed = [{"filename": path, "status": "modified"} for path in files()]
        self.behind = 0
        self.merge_allowed = True
        self.fail_dispatch = False
        self.fail_coordinator = False
        self.commit_author = BOT
        self.created_commits = 0

    def api(self, path: str, method: str = "GET", body: dict | None = None):
        if method != "GET":
            assert body is not None
            self.writes.append((path, method, body))
        body = body or {}
        if path.startswith("/git/ref/heads/"):
            return {"object": {"sha": self.refs[path.removeprefix("/git/ref/heads/")]}}
        if path.startswith("/git/ref/tags/"):
            return self.tags.get(path.removeprefix("/git/ref/tags/"))
        if path.startswith("/releases/tags/"):
            return self.releases.get(path.removeprefix("/releases/tags/"))
        if path.startswith("/contents/"):
            name, sha = path.removeprefix("/contents/").split("?ref=")
            return {
                "type": "file",
                "encoding": "base64",
                "content": base64.b64encode(
                    self.snapshots[sha][name].encode()
                ).decode(),
            }
        if path.startswith("/pulls?"):
            return [self.pr] if self.pr else []
        if path == "/pulls/1":
            return self.pr
        if path == "/actions/workflows/ci.yml":
            return {"id": 123}
        if path.startswith("/actions/runs/"):
            return copy.deepcopy(self.runs[int(path.removeprefix("/actions/runs/"))])
        if path.startswith("/compare/"):
            return {
                "status": "ahead" if not self.behind else "diverged",
                "behind_by": self.behind,
                "files": self.changed,
            }
        if path.startswith("/commits/"):
            return {"author": {"login": self.commit_author}}
        if path.startswith("/git/commits/"):
            return {"tree": {"sha": "d" * 40}}
        if path == "/git/trees" and method == "POST":
            self.entries = {item["path"]: item["content"] for item in body["tree"]}
            return {"sha": "e" * 40}
        if path == "/git/commits" and method == "POST":
            sha = f"{int(CANDIDATE, 16) + self.created_commits:040x}"
            self.created_commits += 1
            self.snapshots[sha] = self.entries
            return {"sha": sha}
        if path == "/git/refs" and method == "POST":
            ref = body["ref"]
            if ref.startswith("refs/heads/"):
                self.refs[ref.removeprefix("refs/heads/")] = body["sha"]
            else:
                tag = ref.removeprefix("refs/tags/")
                if tag in self.tags:
                    raise ValueError("Reference already exists")
                self.tags[tag] = {"object": {"type": "commit", "sha": body["sha"]}}
            return {}
        if path == "/git/refs/heads/automation/slopo" and method == "PATCH":
            self.refs["automation/slopo"] = body["sha"]
            if self.pr:
                self.pr["head"]["sha"] = body["sha"]
            return {}
        if path == "/pulls" and method == "POST":
            self.pr = {
                "number": 1,
                "user": {"login": BOT},
                "draft": False,
                "head": {
                    "repo": {"full_name": REPOSITORY},
                    "ref": body["head"],
                    "sha": self.refs[body["head"]],
                },
                "base": {"repo": {"full_name": REPOSITORY}, "ref": body["base"]},
            }
            return self.pr
        if path == "/issues/1/assignees" and method == "POST":
            return {}
        if path == "/actions/workflows/ci.yml/dispatches" and method == "POST":
            if self.fail_dispatch:
                raise ValueError("Dispatch unavailable")
            assert body["return_run_details"] is True
            self.set_run(body["ref"])
            return {
                "workflow_run_id": self.run["id"],
                "run_url": f"https://api.github.com/repos/{REPOSITORY}/actions/runs/{self.run['id']}",
                "html_url": f"https://github.com/{REPOSITORY}/actions/runs/{self.run['id']}",
            }
        if (
            path == "/actions/workflows/slopo-release.yml/dispatches"
            and method == "POST"
        ):
            if self.fail_coordinator:
                raise ValueError("Coordinator unavailable")
            assert body["ref"] == "main"
            assert type(body["inputs"]["run_id"]) is str
            assert int(body["inputs"]["run_id"]) in self.runs
            return None
        if path == "/pulls/1/merge" and method == "PUT":
            if not self.merge_allowed or body["sha"] != self.pr["head"]["sha"]:
                return {"merged": False, "message": "Policy denied or head changed"}
            self.snapshots[MERGED] = self.snapshots[body["sha"]]
            self.refs["main"] = MERGED
            self.pr = None
            return {"merged": True, "sha": MERGED}
        if path == "/releases" and method == "POST":
            self.releases[body["tag_name"]] = body
            return body
        raise AssertionError(f"Unexpected REST request: {method} {path}")

    def optional(self, path: str):
        if (
            path.startswith("/git/ref/heads/")
            and path.removeprefix("/git/ref/heads/") not in self.refs
        ):
            return None
        return self.api(path)

    def set_run(self, branch: str) -> None:
        """Record a completed dispatch for the branch's immutable current SHA."""
        self.run = {
            "id": len(self.runs) + 1,
            "workflow_id": 123,
            "path": ".github/workflows/ci.yml",
            "status": "completed",
            "conclusion": "success",
            "repository": {"full_name": REPOSITORY},
            "head_repository": {"full_name": REPOSITORY},
            "head_sha": self.refs[branch],
            "head_branch": branch,
            "event": "workflow_dispatch",
            "actor": {"login": BOT},
        }
        self.runs[self.run["id"]] = self.run


@pytest.fixture
def repository(monkeypatch: pytest.MonkeyPatch) -> Repository:
    monkeypatch.setattr(automation, "pypi_usable", lambda target: True)
    return Repository()


def artifact(directory: Path) -> Path:
    directory.mkdir()
    for path, content in files("0.9.1", "0.9.1").items():
        (directory / path).write_text(content)
    return directory


@pytest.fixture
def cli(
    repository: Repository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> c.Callable[..., None]:
    """Run the public CLI against isolated local metadata and GitHub fixtures."""
    monkeypatch.setenv("GITHUB_REPOSITORY", REPOSITORY)
    monkeypatch.delenv("SLOPO_AUTOMATION_ENABLED", raising=False)
    monkeypatch.setattr(automation, "GitHub", lambda repo: repository)
    monkeypatch.chdir(tmp_path)

    def run(command: str, *args: str) -> None:
        monkeypatch.setattr(sys, "argv", ["slopo_automation.py", command, *args])
        automation.main()

    return run


@pytest.mark.parametrize(
    "enabled,dry_run",
    [
        ("false", "false"),
        ("TRUE", "false"),
        ("True", "false"),
        (" true", "false"),
        ("true ", "false"),
        ("yes", "false"),
        ("1", "false"),
        (None, "true"),
        ("", "true"),
        ("true", "true"),
        (None, None),
        ("", None),
        ("true", None),
    ],
)
@pytest.mark.parametrize("command", ["prepare", "propose", "merge", "publish"])
def test_cli_disabled_or_dry_run_never_mutates(
    repository: Repository,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    cli: c.Callable[..., None],
    enabled: str | None,
    dry_run: str | None,
    command: str,
) -> None:
    directory = artifact(tmp_path / "metadata")
    for path, content in files().items():
        (tmp_path / path).write_text(content)
    if command == "merge":
        automation.propose(repository, directory, BASE)
    elif command == "publish":
        repository.snapshots[BASE] = files("0.9.1", "0.9.1")
        repository.set_run("main")
    repository.writes.clear()
    before = {
        path.relative_to(tmp_path): path.read_bytes()
        for path in tmp_path.rglob("*")
        if path.is_file()
    }
    if enabled is not None:
        monkeypatch.setenv("SLOPO_AUTOMATION_ENABLED", enabled)
    args = [] if dry_run is None else ["--dry-run", dry_run]
    if command == "prepare":
        cli(command, *args, "--target", "0.9.1", "--directory", "prepared")
    elif command == "propose":
        cli(command, *args, "--base", BASE)
    else:
        cli("finish", *args, "--run-id", "1")
    assert repository.writes == []
    assert {
        path.relative_to(tmp_path): path.read_bytes()
        for path in tmp_path.rglob("*")
        if path.is_file()
    } == before


@pytest.mark.parametrize(
    "enabled", [None, "", "true", "false", "TRUE", "True", " true", "true ", "yes", "1"]
)
def test_github_write_guard(
    monkeypatch: pytest.MonkeyPatch, enabled: str | None
) -> None:
    if enabled is None:
        monkeypatch.delenv("SLOPO_AUTOMATION_ENABLED", raising=False)
    else:
        monkeypatch.setenv("SLOPO_AUTOMATION_ENABLED", enabled)
    requests = []

    def gh(command, *, input, text, capture_output, check):
        requests.append((command, json.loads(input)))
        return subprocess.CompletedProcess(command, 0, stdout='{"number": 1}')

    monkeypatch.setattr(subprocess, "run", gh)
    github = automation.GitHub(REPOSITORY)
    body = {"title": "Update Slopo", "head": "automation/slopo", "base": "main"}
    if enabled in (None, "", "true"):
        assert github.api("/pulls", "POST", body) == {"number": 1}
        assert requests == [
            (
                [
                    "gh",
                    "api",
                    "--method",
                    "POST",
                    f"/repos/{REPOSITORY}/pulls",
                    "--input",
                    "-",
                ],
                body,
            )
        ]
    else:
        with pytest.raises(ValueError):
            github.api("/pulls", "POST", body)
        assert requests == []


@pytest.mark.parametrize(
    "damage", ["readme", "lock-pin", "lock-root", "project", "extra-file"]
)
def test_inconsistent_metadata_is_rejected(damage: str) -> None:
    candidate = files("0.9.1", "0.9.1")
    if damage == "readme":
        candidate["README.md"] = candidate["README.md"].replace("v0.9.1", "v0.2.0", 1)
    elif damage == "lock-pin":
        candidate["uv.lock"] = candidate["uv.lock"].replace("==0.9.1", "==0.5.1")
    elif damage == "lock-root":
        candidate["uv.lock"] = candidate["uv.lock"].replace(
            'version = "0.9.1"', 'version = "0.2.0"', 1
        )
    elif damage == "project":
        candidate["pyproject.toml"] += 'description = "Unrelated change"\n'
    else:
        candidate["unexpected.py"] = "print('unsafe')"
    with pytest.raises(ValueError):
        automation.validate_update(files(), candidate)


@pytest.mark.parametrize("target", ["0.5.1", "0.4.0", "0.9.1rc1"])
def test_equal_older_or_unstable_target_cannot_update(target: str) -> None:
    with pytest.raises(ValueError):
        automation.validate_update(files(), files(target, target))


def test_failed_resolution_never_partially_rewrites(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = files()
    for path, content in original.items():
        (tmp_path / path).write_text(content)

    def fail(*args, **kwargs):
        raise subprocess.CalledProcessError(1, ["uv", "lock"])

    monkeypatch.setattr(subprocess, "run", fail)
    with pytest.raises(subprocess.CalledProcessError):
        automation.prepare(tmp_path, tmp_path / "metadata", "0.9.1")
    assert {path: (tmp_path / path).read_text() for path in original} == original
    assert not (tmp_path / "metadata").exists()


def test_discovery_uses_numeric_stable_latest_and_requires_pypi(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    github = automation.GitHub(REPOSITORY)
    releases = [
        {"tag_name": tag, "draft": draft, "prerelease": pre}
        for tag, draft, pre in [
            ("v0.9.1", False, False),
            ("v0.10.0", False, False),
            ("v1.0.0rc1", False, True),
            ("v2.0.0", True, False),
            ("v3.0.0", False, True),
        ]
    ]
    monkeypatch.setattr(github, "pages", lambda path: releases)
    monkeypatch.setattr(automation, "pypi_usable", lambda target: target == "0.10.0")
    assert automation.discover(github, "0.5.1") == "0.10.0"
    assert automation.discover(github, "0.10.0") == ""
    assert automation.discover(github, "0.11.0") == ""
    monkeypatch.setattr(automation, "pypi_usable", lambda target: False)
    assert automation.discover(github, "0.5.1") == ""


@pytest.mark.parametrize("enabled", [None, "", "true"])
def test_full_unattended_path_and_idempotent_publication(
    repository: Repository,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    cli: c.Callable[..., None],
    enabled: str | None,
) -> None:
    if enabled is not None:
        monkeypatch.setenv("SLOPO_AUTOMATION_ENABLED", enabled)
    original = files()
    for path, content in original.items():
        (tmp_path / path).write_text(content)

    def resolve(command, *, env, check):
        assert command[:3] == ["uv", "lock", "--project"]
        staging = Path(command[3])
        (staging / "uv.lock").write_text(files("0.9.1", "0.9.1")["uv.lock"])
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(subprocess, "run", resolve)
    cli("prepare", "--dry-run", "false", "--target", "0.9.1")
    assert {path: (tmp_path / path).read_text() for path in original} == original
    assert automation.metadata(
        {path: (tmp_path / "metadata" / path).read_text() for path in original},
        aligned=True,
    ) == ("0.9.1", "0.9.1")
    cli("propose", "--dry-run", "false", "--base", BASE)
    assert repository.pr["head"]["sha"] == CANDIDATE
    assert repository.run["head_branch"] == "automation/slopo"
    before = len(repository.writes)
    cli("finish", "--run-id", "1")
    assert len(repository.writes) == before
    cli("finish", "--dry-run", "false", "--run-id", "1")
    assert repository.refs["main"] == MERGED
    assert repository.run["head_sha"] == MERGED
    assert repository.run["head_branch"] == "main"
    cli("finish", "--dry-run", "false", "--run-id", "2")
    assert repository.tags["v0.9.1"]["object"]["sha"] == MERGED
    assert repository.releases["v0.9.1"]["target_commitish"] == MERGED
    before = len(repository.writes)
    cli("finish", "--dry-run", "false", "--run-id", "2")
    assert len(repository.writes) == before


@pytest.mark.parametrize(
    "damage",
    [
        "fork",
        "workflow",
        "event",
        "stale",
        "tag-collision",
        "old-metadata",
        "forbidden-backfill",
    ],
)
def test_untrusted_or_stale_main_evidence_cannot_release(
    repository: Repository, damage: str
) -> None:
    repository.snapshots[BASE] = files("0.9.1", "0.9.1")
    repository.set_run("main")
    if damage == "fork":
        repository.run["head_repository"]["full_name"] = "attacker/fork"
    elif damage == "workflow":
        repository.run["workflow_id"] = 999
    elif damage == "event":
        repository.run["event"] = "pull_request"
    elif damage == "stale":
        repository.refs["main"] = MERGED
    elif damage == "tag-collision":
        repository.tags["v0.9.1"] = {"object": {"type": "commit", "sha": CANDIDATE}}
    elif damage == "forbidden-backfill":
        repository.snapshots[BASE] = files("0.5.1", "0.5.1")
    else:
        repository.snapshots[BASE] = files()
    with pytest.raises(ValueError):
        automation.finish(repository, 1, write=True)
    assert repository.writes == []
    assert repository.releases == {}


@pytest.mark.parametrize(
    "damage", ["head", "file", "author", "actor", "behind", "policy"]
)
def test_bad_pr_evidence_never_merges(
    repository: Repository, tmp_path: Path, damage: str
) -> None:
    automation.propose(repository, artifact(tmp_path / "metadata"), BASE)
    repository.writes.clear()
    if damage == "head":
        repository.pr["head"]["sha"] = MERGED
    elif damage == "file":
        repository.changed.append({"filename": "src/unsafe.py", "status": "modified"})
    elif damage == "author":
        repository.pr["user"]["login"] = "someone"
    elif damage == "actor":
        repository.run["actor"]["login"] = "someone"
    elif damage == "behind":
        repository.behind = 1
    else:
        repository.merge_allowed = False
    with pytest.raises(ValueError):
        automation.finish(repository, 1, write=True)
    assert repository.refs["main"] == BASE
    assert not repository.tags
    assert all(path.endswith("/merge") for path, _, _ in repository.writes)


def test_recovery_dispatches_pending_pr_and_merged_main(
    repository: Repository, tmp_path: Path
) -> None:
    directory = artifact(tmp_path / "metadata")
    automation.propose(repository, directory, BASE)
    repository.run = None
    automation.propose(repository, directory, BASE)
    assert repository.run is not None
    assert repository.run["head_sha"] == CANDIDATE
    repository.fail_dispatch = True
    with pytest.raises(ValueError, match="Dispatch unavailable"):
        automation.finish(repository, 1, write=True)
    assert repository.refs["main"] == MERGED
    repository.fail_dispatch = False
    automation.propose(repository, tmp_path / "absent", BASE)
    assert repository.run is not None
    assert repository.run["head_sha"] == MERGED
    automation.finish(repository, repository.run["id"], write=True)
    del repository.releases["v0.9.1"]
    automation.propose(repository, tmp_path / "absent", BASE)
    automation.finish(repository, repository.run["id"], write=True)
    assert repository.releases["v0.9.1"]["target_commitish"] == MERGED


def test_newer_prepared_target_replaces_pending_target_on_unchanged_main(
    repository: Repository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    directory = artifact(tmp_path / "metadata")
    automation.propose(repository, directory, BASE)
    old_head = repository.pr["head"]["sha"]
    for path, content in files("0.10.0", "0.10.0").items():
        (directory / path).write_text(content)
    monkeypatch.setattr(automation, "pypi_usable", lambda target: target == "0.10.0")

    automation.propose(repository, directory, BASE)

    assert repository.refs["main"] == BASE
    assert repository.pr["number"] == 1
    assert repository.pr["head"]["sha"] != old_head
    assert repository.snapshots[repository.pr["head"]["sha"]] == files(
        "0.10.0", "0.10.0"
    )
    assert repository.run["head_sha"] == repository.pr["head"]["sha"]


@pytest.mark.parametrize("damage", ["code", "author", "head", "base", "artifact"])
def test_pending_refresh_never_overwrites_divergent_or_unvalidated_work(
    repository: Repository, tmp_path: Path, damage: str
) -> None:
    directory = artifact(tmp_path / "metadata")
    automation.propose(repository, directory, BASE)
    old_head = repository.refs["automation/slopo"]
    for path, content in files("0.10.0", "0.10.0").items():
        (directory / path).write_text(content)
    if damage == "code":
        repository.changed.append({"filename": "manual.py", "status": "added"})
    elif damage == "author":
        repository.commit_author = "someone"
    elif damage == "head":
        repository.refs["automation/slopo"] = MERGED
    elif damage == "base":
        repository.refs["main"] = MERGED
        repository.snapshots[MERGED] = files()
    else:
        (directory / "README.md").write_text("Invalid metadata")
    before = dict(repository.refs)
    repository.writes.clear()

    with pytest.raises(ValueError):
        automation.propose(repository, directory, BASE)

    assert repository.refs == before
    assert repository.pr["head"]["sha"] == old_head
    assert repository.writes == []


@pytest.mark.parametrize("pending", ["pr", "main", "none"])
def test_failed_preparation_recovers_ci_without_consuming_stale_artifact(
    repository: Repository,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    pending: str,
) -> None:
    directory = artifact(tmp_path / "metadata")
    if pending == "pr":
        automation.propose(repository, directory, BASE)
    elif pending == "main":
        repository.snapshots[BASE] = files("0.9.1", "0.9.1")
    repository.run = None
    repository.writes.clear()
    for path, content in repository.snapshots[BASE].items():
        (tmp_path / path).write_text(content)

    def fail(*args, **kwargs):
        raise subprocess.CalledProcessError(1, ["uv", "lock"])

    monkeypatch.setattr(subprocess, "run", fail)
    with pytest.raises(subprocess.CalledProcessError):
        automation.prepare(tmp_path, tmp_path / "failed", "0.10.0")
    for path, content in files("0.10.0", "0.10.0").items():
        (directory / path).write_text(content)
    monkeypatch.setattr(automation, "GitHub", lambda repository_name: repository)
    monkeypatch.setenv("GITHUB_REPOSITORY", REPOSITORY)
    monkeypatch.setenv("SLOPO_AUTOMATION_ENABLED", "true")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        sys,
        "argv",
        ["slopo_automation.py", "propose", "--dry-run", "false", "--reconcile-only"],
    )

    automation.main()

    if pending == "none":
        assert repository.run is None
        assert repository.writes == []
    else:
        branch = "automation/slopo" if pending == "pr" else "main"
        assert repository.run is not None
        assert repository.run["head_branch"] == branch
        assert repository.run["head_sha"] == repository.refs[branch]
        assert repository.writes == [
            (
                "/actions/workflows/ci.yml/dispatches",
                "POST",
                {"ref": branch, "return_run_details": True},
            ),
            (
                "/actions/workflows/slopo-release.yml/dispatches",
                "POST",
                {"ref": "main", "inputs": {"run_id": str(repository.run["id"])}},
            ),
        ]
        assert repository.snapshots[repository.refs[branch]] == files("0.9.1", "0.9.1")
    assert repository.tags == {}
    assert repository.releases == {}


def test_main_advancement_refreshes_pending_metadata(
    repository: Repository, tmp_path: Path
) -> None:
    directory = artifact(tmp_path / "metadata")
    automation.propose(repository, directory, BASE)
    repository.snapshots[MERGED] = files()
    repository.refs["main"] = MERGED
    repository.behind = 1
    automation.propose(repository, directory, MERGED)
    assert repository.pr["number"] == 1
    assert repository.run["head_sha"] == repository.pr["head"]["sha"]
    assert any(method == "PATCH" for _, method, _ in repository.writes)


@pytest.mark.parametrize(
    "distributions,usable",
    [
        ([{"yanked": True, "packagetype": "bdist_wheel"}], False),
        ([{"yanked": False, "packagetype": "bdist_egg"}], False),
        ([], False),
        (
            [
                {"yanked": True, "packagetype": "bdist_wheel"},
                {"yanked": False, "packagetype": "sdist"},
            ],
            True,
        ),
    ],
)
def test_pypi_requires_non_yanked_usable_distribution(
    monkeypatch: pytest.MonkeyPatch, distributions: list[dict], usable: bool
) -> None:
    payload = {"info": {"version": "0.9.1"}, "urls": distributions}
    monkeypatch.setattr(
        automation.urllib.request,
        "urlopen",
        lambda *args, **kwargs: io.StringIO(json.dumps(payload)),
    )
    assert automation.pypi_usable("0.9.1") is usable


def test_unpublished_pypi_release_is_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def missing(url: str, **kwargs):
        raise automation.urllib.error.HTTPError(url, 404, "Not found", {}, None)

    monkeypatch.setattr(automation.urllib.request, "urlopen", missing)
    assert not automation.pypi_usable("0.9.1")


def test_dispatch_hands_returned_ci_run_to_trusted_main(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requests = []

    def gh(command, *, input, text, capture_output, check):
        requests.append((command[-3], json.loads(input)))
        response = '{"workflow_run_id": 987654321}' if len(requests) == 1 else ""
        return subprocess.CompletedProcess(command, 0, stdout=response)

    monkeypatch.delenv("SLOPO_AUTOMATION_ENABLED", raising=False)
    monkeypatch.setattr(subprocess, "run", gh)
    automation.GitHub(REPOSITORY).dispatch("automation/slopo")

    assert requests == [
        (
            f"/repos/{REPOSITORY}/actions/workflows/ci.yml/dispatches",
            {"ref": "automation/slopo", "return_run_details": True},
        ),
        (
            f"/repos/{REPOSITORY}/actions/workflows/slopo-release.yml/dispatches",
            {"ref": "main", "inputs": {"run_id": "987654321"}},
        ),
    ]


@pytest.mark.parametrize("run_id", [None, 0, -1, True, 1.5, "123", "1;echo unsafe"])
def test_invalid_dispatch_run_id_never_starts_coordinator(
    monkeypatch: pytest.MonkeyPatch, run_id: object
) -> None:
    requests = []

    def gh(command, *, input, text, capture_output, check):
        requests.append(command)
        return subprocess.CompletedProcess(
            command, 0, stdout=json.dumps({"workflow_run_id": run_id})
        )

    monkeypatch.delenv("SLOPO_AUTOMATION_ENABLED", raising=False)
    monkeypatch.setattr(subprocess, "run", gh)
    with pytest.raises(ValueError):
        automation.GitHub(REPOSITORY).dispatch("main")
    assert len(requests) == 1


@pytest.mark.parametrize("run_id", ["0", "-1", "1.5", "not-an-int", "1;echo unsafe"])
def test_cli_rejects_invalid_run_id_without_writes(
    repository: Repository, cli: c.Callable[..., None], run_id: str
) -> None:
    with pytest.raises((ValueError, SystemExit)):
        cli("finish", "--wait", "--dry-run", "false", "--run-id", run_id)
    assert repository.writes == []


def test_queued_ci_is_verified_read_only_then_revalidated_before_publication(
    repository: Repository,
    cli: c.Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repository.snapshots[BASE] = files("0.9.1", "0.9.1")
    repository.set_run("main")
    repository.run.update(status="queued", conclusion=None)
    states = iter(["in_progress", "completed"])

    def progress(seconds: float) -> None:
        repository.run["status"] = next(states)
        if repository.run["status"] == "completed":
            repository.run["conclusion"] = "success"

    monkeypatch.setattr(automation.time, "sleep", progress)
    cli("finish", "--wait", "--run-id", "1")
    assert repository.writes == []
    repository.run["path"] = ".github/workflows/other.yml"
    with pytest.raises(ValueError):
        cli("finish", "--dry-run", "false", "--run-id", "1")
    assert repository.writes == []
    repository.run["path"] = ".github/workflows/ci.yml"
    cli("finish", "--dry-run", "false", "--run-id", "1")
    assert repository.releases["v0.9.1"]["target_commitish"] == BASE


@pytest.mark.parametrize("outcome", ["failure", "timed_out", "fork", "path"])
def test_terminal_failed_or_untrusted_ci_cannot_publish_after_wait(
    repository: Repository,
    cli: c.Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
    outcome: str,
) -> None:
    repository.snapshots[BASE] = files("0.9.1", "0.9.1")
    repository.set_run("main")
    repository.run.update(status="queued", conclusion=None)

    def complete(seconds: float) -> None:
        repository.run.update(status="completed", conclusion="success")
        if outcome == "fork":
            repository.run["head_repository"]["full_name"] = "attacker/fork"
        elif outcome == "path":
            repository.run["path"] = ".github/workflows/other.yml"
        else:
            repository.run["conclusion"] = outcome

    monkeypatch.setattr(automation.time, "sleep", complete)
    with pytest.raises(ValueError):
        cli("finish", "--wait", "--dry-run", "false", "--run-id", "1")
    assert repository.writes == []
    assert repository.releases == {}


def test_ci_wait_times_out_without_publication(
    repository: Repository,
    cli: c.Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repository.set_run("main")
    repository.run.update(status="in_progress", conclusion=None)
    sleeps = []
    monkeypatch.setattr(automation.time, "sleep", sleeps.append)
    with pytest.raises(TimeoutError):
        cli("finish", "--wait", "--dry-run", "false", "--run-id", "1")
    assert 0 < sum(sleeps) <= 15 * 60
    assert repository.writes == []
    assert repository.releases == {}


@pytest.mark.parametrize("stage", ["pr", "main"])
def test_coordinator_dispatch_failure_retries_without_losing_metadata(
    repository: Repository, tmp_path: Path, stage: str
) -> None:
    directory = artifact(tmp_path / "metadata")
    automation.propose(repository, directory, BASE)
    repository.fail_coordinator = True
    with pytest.raises(ValueError, match="Coordinator unavailable"):
        if stage == "main":
            automation.finish(repository, repository.run["id"], write=True)
        else:
            for path, content in files("0.10.0", "0.10.0").items():
                (directory / path).write_text(content)
            automation.propose(repository, directory, BASE)
    branch = "automation/slopo" if stage == "pr" else "main"
    head = repository.refs[branch]
    expected = files("0.10.0", "0.10.0") if stage == "pr" else files("0.9.1", "0.9.1")
    assert repository.snapshots[head] == expected
    repository.fail_coordinator = False
    repository.writes.clear()
    automation.propose(repository, None, BASE)
    assert repository.refs[branch] == head
    assert repository.snapshots[head] == expected
    assert repository.writes[-1] == (
        "/actions/workflows/slopo-release.yml/dispatches",
        "POST",
        {"ref": "main", "inputs": {"run_id": str(repository.run["id"])}},
    )
    assert repository.tags == {}
    assert repository.releases == {}
