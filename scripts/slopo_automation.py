"""Prepare, verify and publish Slopo-aligned metadata using trusted code only."""

import argparse
import base64
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib
import urllib.error
import urllib.request
from pathlib import Path

FILES = ("pyproject.toml", "README.md", "uv.lock")
BRANCH = "automation/slopo"
BOT = "github-actions[bot]"


def main() -> None:
    """Default to enabled automation, with writes requiring dry-run false."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("inspect", "prepare", "propose", "finish"))
    parser.add_argument("--dry-run", choices=("true", "false"), default="true")
    parser.add_argument("--target", default="")
    parser.add_argument("--base", default="")
    parser.add_argument("--directory", type=Path, default=Path("metadata"))
    parser.add_argument("--reconcile-only", action="store_true")
    parser.add_argument("--run-id", type=int)
    parser.add_argument("--wait", action="store_true")
    args = parser.parse_args()
    enabled = os.environ.get("SLOPO_AUTOMATION_ENABLED", "") in ("", "true")
    github = GitHub(os.environ["GITHUB_REPOSITORY"])
    if args.command == "inspect":
        if not enabled:
            print("Slopo automation is disabled; inspection only.")
        base = github.head("main")
        current = metadata(github.files(base))[1]
        target = discover(github, current)
        print(json.dumps({"base": base, "target": target}))
        if output := os.environ.get("GITHUB_OUTPUT"):
            with Path(output).open("a") as stream:
                stream.write(f"base={base}\ntarget={target}\n")
        return
    if args.command == "finish" and enabled:
        if args.wait:
            wait_for_ci(github, args.run_id)
        finish(github, args.run_id, write=args.dry_run == "false")
        return
    if not enabled or args.dry_run != "false":
        print("Slopo automation is disabled or dry-run; no mutations.")
        return
    if args.command == "prepare":
        prepare(Path.cwd(), args.directory, args.target)
    elif args.command == "propose":
        propose(github, None if args.reconcile_only else args.directory, args.base)


def version(value: str) -> tuple[int, int, int]:
    """Accept only canonical, stable three-part numeric versions.

    Raises:
        ValueError:
            The value is not a stable version, including pre/post releases.
    """
    if not re.fullmatch(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)", value):
        raise ValueError(f"Not a stable version: {value!r}")
    major, minor, patch = value.split(".")
    return int(major), int(minor), int(patch)


def metadata(files: dict[str, str], *, aligned: bool = False) -> tuple[str, str]:
    """Validate complete project/pin/README/lock agreement before any mutation.

    Args:
        files:
            Complete UTF-8 metadata keyed by the fixed allowlisted paths.
        aligned:
            Also require a publishable 1:1 upstream version, never 0.5.1.
    """
    if set(files) != set(FILES):
        raise ValueError("Unexpected or missing metadata files")
    project = tomllib.loads(files["pyproject.toml"])["project"]
    release = project["version"]
    version(release)
    pins = [item for item in project["dependencies"] if item.startswith("slopo==")]
    if len(pins) != 1:
        raise ValueError("Expected one exact Slopo pin")
    pin = pins[0].removeprefix("slopo==")
    version(pin)
    revisions = re.findall(r"(?m)^\s+rev: (\S+)\s*$", files["README.md"])
    if revisions != [f"v{release}", f"v{release}"]:
        raise ValueError("Both README revisions must match the package")
    packages = tomllib.loads(files["uv.lock"])["package"]
    roots = [p for p in packages if p["name"] == "slopo-pre-commit"]
    slopo = [p for p in packages if p["name"] == "slopo"]
    if len(roots) != 1 or len(slopo) != 1:
        raise ValueError("Ambiguous or missing lock packages")
    requirements = [
        p for p in roots[0]["metadata"]["requires-dist"] if p["name"] == "slopo"
    ]
    if (
        roots[0]["version"] != release
        or slopo[0]["version"] != pin
        or requirements != [{"name": "slopo", "specifier": f"=={pin}"}]
        or slopo[0]["source"] != {"registry": "https://pypi.org/simple"}
        or {"name": "slopo"} not in roots[0]["dependencies"]
    ):
        raise ValueError("Lock does not match project metadata")
    if aligned and (release != pin or version(pin) <= version("0.5.1")):
        raise ValueError("Only aligned versions newer than 0.5.1 may publish")
    return release, pin


def updated(files: dict[str, str], target: str) -> dict[str, str]:
    """Return narrowly edited metadata, refusing older or equal upstream pins."""
    release, pin = metadata(files)
    if version(target) <= max(version(pin), version(release), version("0.5.1")):
        raise ValueError("Target must advance the current versions")
    result = dict(files)
    text, count = re.subn(
        rf'(?m)^version = "{re.escape(release)}"$',
        f'version = "{target}"',
        result["pyproject.toml"],
    )
    if count != 1 or text.count(f'"slopo=={pin}"') != 1:
        raise ValueError("Cannot safely edit project metadata")
    result["pyproject.toml"] = text.replace(f'"slopo=={pin}"', f'"slopo=={target}"')
    result["README.md"] = re.sub(
        rf"(?m)^([ \t]+rev: )v{re.escape(release)}([ \t]*)$",
        rf"\g<1>v{target}\g<2>",
        result["README.md"],
    )
    return result


def validate_update(base: dict[str, str], candidate: dict[str, str]) -> str:
    """Reject non-version project/README edits and inconsistent resolved metadata."""
    target, _ = metadata(candidate, aligned=True)
    expected = updated(base, target)
    if any(candidate[path] != expected[path] for path in FILES if path != "uv.lock"):
        raise ValueError("Unexpected project or README changes")
    return target


def prepare(root: Path, destination: Path, target: str) -> None:
    """Resolve in isolation and export only validated metadata, never partial edits.

    A failed resolver or validation leaves the source and destination untouched.
    """
    files = {path: (root / path).read_text() for path in FILES}
    candidate = updated(files, target)
    if destination.exists():
        raise ValueError("Metadata destination already exists")
    with tempfile.TemporaryDirectory() as temporary:
        staging = Path(temporary)
        for path, content in candidate.items():
            (staging / path).write_text(content)
        env = {
            k: v for k, v in os.environ.items() if k not in ("GH_TOKEN", "GITHUB_TOKEN")
        }
        subprocess.run(["uv", "lock", "--project", str(staging)], env=env, check=True)
        resolved = {path: (staging / path).read_text() for path in FILES}
        validate_update(files, resolved)
        shutil.copytree(
            staging,
            destination,
            ignore=lambda _, names: [n for n in names if n not in FILES],
        )


def pypi_usable(target: str) -> bool:
    """Require at least one published, non-yanked source or wheel distribution."""
    version(target)
    try:
        with urllib.request.urlopen(
            f"https://pypi.org/pypi/slopo/{target}/json", timeout=30
        ) as response:
            data = json.load(response)
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return False
        raise
    return data["info"]["version"] == target and any(
        not file["yanked"] and file["packagetype"] in ("sdist", "bdist_wheel")
        for file in data["urls"]
    )


def discover(github: "GitHub", current: str) -> str:
    """Select the numeric newest stable GitHub release, only when on PyPI."""
    candidates = []
    for release in github.pages("/repos/rafal-qa/slopo/releases"):
        tag = release["tag_name"]
        value = tag.removeprefix("v")
        try:
            numeric = version(value)
        except ValueError:
            continue
        if not release["draft"] and not release["prerelease"]:
            candidates.append((numeric, value))
    if not candidates:
        return ""
    numeric, target = max(candidates)
    if numeric <= max(version(current), version("0.5.1")) or not pypi_usable(target):
        return ""
    return target


class GitHub:
    """Small gh adapter with fixed repository scope and explicit JSON writes."""

    def __init__(self, repository: str) -> None:
        if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository):
            raise ValueError("Invalid repository")
        self.repository = repository
        self.prefix = f"/repos/{repository}"

    def api(self, path: str, method: str = "GET", body: dict | None = None):
        """Fail visibly on policy denials; never bypass branch protections."""
        if method != "GET" and os.environ.get("SLOPO_AUTOMATION_ENABLED", "") not in (
            "",
            "true",
        ):
            raise ValueError("Automation is disabled")
        command = ["gh", "api", "--method", method, self.prefix + path]
        if path.startswith("/repos/"):
            command[-1] = path
        if body is not None:
            command += ["--input", "-"]
        result = subprocess.run(
            command,
            input=json.dumps(body) if body is not None else None,
            text=True,
            capture_output=True,
            check=True,
        )
        return json.loads(result.stdout) if result.stdout.strip() else None

    def optional(self, path: str):
        """Treat only a missing resource as absent, not authentication failures."""
        try:
            return self.api(path)
        except subprocess.CalledProcessError as error:
            if "(HTTP 404)" in error.stderr:
                return None
            raise

    def pages(self, path: str) -> list[dict]:
        result = []
        page = 1
        separator = "&" if "?" in path else "?"
        while True:
            batch = self.api(f"{path}{separator}per_page=100&page={page}")
            result.extend(batch)
            if len(batch) < 100:
                return result
            page += 1

    def head(self, branch: str) -> str:
        return self.api(f"/git/ref/heads/{branch}")["object"]["sha"]

    def files(self, sha: str) -> dict[str, str]:
        if not re.fullmatch(r"[0-9a-f]{40}", sha):
            raise ValueError("Expected immutable commit SHA")
        result = {}
        for path in FILES:
            data = self.api(f"/contents/{path}?ref={sha}")
            if data["type"] != "file" or data["encoding"] != "base64":
                raise ValueError("Expected ordinary metadata file")
            result[path] = base64.b64decode(data["content"], validate=False).decode()
        return result

    def dispatch(self, branch: str) -> None:
        """Dispatch CI and hand its exact run ID to the trusted-main coordinator.

        Raises:
            ValueError:
                GitHub did not return a positive integer workflow run ID.
            subprocess.CalledProcessError:
                Either dispatch failed; reconciliation can retry without edits.
        """
        result = self.api(
            "/actions/workflows/ci.yml/dispatches",
            "POST",
            {"ref": branch, "return_run_details": True},
        )
        run_id = positive_run_id(
            result.get("workflow_run_id") if isinstance(result, dict) else None
        )
        self.api(
            "/actions/workflows/slopo-release.yml/dispatches",
            "POST",
            {"ref": "main", "inputs": {"run_id": str(run_id)}},
        )

    def pull(self):
        pulls = self.api(
            f"/pulls?state=open&base=main&head={self.repository.split('/')[0]}:{BRANCH}"
        )
        if len(pulls) > 1:
            raise ValueError("Ambiguous automation PR")
        if not pulls:
            return None
        pull = self.api(f"/pulls/{pulls[0]['number']}")
        if (
            pull["user"]["login"] != BOT
            or pull["head"]["repo"]["full_name"] != self.repository
            or pull["head"]["ref"] != BRANCH
            or pull["base"]["ref"] != "main"
            or pull["base"]["repo"]["full_name"] != self.repository
            or pull["draft"]
        ):
            raise ValueError("Not an owned bot automation PR")
        return pull


def propose(github: GitHub, directory: Path | None, base: str) -> None:
    """Reconcile CI; only a supplied validated artifact may create a proposal."""
    pull = github.pull()
    main_sha = github.head("main")
    comparison = None
    if pull:
        comparison = github.api(f"/compare/{main_sha}...{pull['head']['sha']}")
        if comparison["behind_by"] == 0 and (
            directory is None or not directory.exists()
        ):
            github.dispatch(BRANCH)
            print(f"Re-dispatched CI for pending PR #{pull['number']}")
            return
    current = github.files(main_sha)
    try:
        target, _ = metadata(current, aligned=True)
    except ValueError:
        target = ""
    if target and (
        github.optional(f"/git/ref/tags/v{target}") is None
        or github.optional(f"/releases/tags/v{target}") is None
    ):
        github.dispatch("main")
        print("Re-dispatched main CI to recover publication")
        return
    if directory is None or not directory.exists():
        print("No newer usable upstream release")
        return
    if main_sha != base:
        raise ValueError("Main advanced during preparation; retry next run")
    if {p.name for p in directory.iterdir()} != set(FILES):
        raise ValueError("Unexpected artifact files")
    candidate = {path: (directory / path).read_text() for path in FILES}
    target = validate_update(current, candidate)
    if not pypi_usable(target):
        raise ValueError("Target no longer usable on PyPI")
    if pull and comparison is not None and comparison["behind_by"] == 0:
        pending, _ = metadata(github.files(pull["head"]["sha"]), aligned=True)
        if version(target) <= version(pending):
            github.dispatch(BRANCH)
            print(f"Re-dispatched CI for pending PR #{pull['number']}")
            return
    existing = github.optional(f"/git/ref/heads/{BRANCH}")
    if existing:
        commit = github.api(f"/commits/{existing['object']['sha']}")
        if not commit["author"] or commit["author"]["login"] != BOT:
            raise ValueError("Refusing to overwrite a non-bot branch")
        if pull and existing["object"]["sha"] != pull["head"]["sha"]:
            raise ValueError("Automation branch does not match the pending PR")
        if comparison is None:
            comparison = github.api(
                f"/compare/{main_sha}...{existing['object']['sha']}"
            )
        changed = comparison.get("files", [])
        if not {item["filename"] for item in changed}.issubset(FILES) or any(
            item["status"] != "modified" for item in changed
        ):
            raise ValueError("Refusing to overwrite non-metadata branch changes")
    tree = github.api(f"/git/commits/{main_sha}")["tree"]["sha"]
    entries = [
        {"path": path, "mode": "100644", "type": "blob", "content": candidate[path]}
        for path in FILES
    ]
    tree_sha = github.api("/git/trees", "POST", {"base_tree": tree, "tree": entries})[
        "sha"
    ]
    sha = github.api(
        "/git/commits",
        "POST",
        {
            "message": f"chore: align with Slopo {target}",
            "tree": tree_sha,
            "parents": [main_sha],
        },
    )["sha"]
    if github.head("main") != main_sha:
        raise ValueError("Main advanced during validation")
    if existing:
        if github.head(BRANCH) != existing["object"]["sha"]:
            raise ValueError("Automation branch advanced during validation")
        github.api(f"/git/refs/heads/{BRANCH}", "PATCH", {"sha": sha, "force": True})
    else:
        github.api("/git/refs", "POST", {"ref": f"refs/heads/{BRANCH}", "sha": sha})
    if not pull:
        pull = github.api(
            "/pulls",
            "POST",
            {
                "head": BRANCH,
                "base": "main",
                "title": f"chore: align with Slopo {target}",
                "body": "Align the hook package, exact Slopo dependency, lock and both README examples with the upstream release. CI must pass before automatic merge and publication.",
            },
        )
    github.api(
        f"/issues/{pull['number']}/assignees", "POST", {"assignees": ["saattrupdan"]}
    )
    github.dispatch(BRANCH)


def positive_run_id(value: object) -> int:
    """Validate an actual positive integer before using it in a run URL.

    Args:
        value:
            A parsed CLI integer or GitHub's JSON workflow_run_id, never a string.

    Returns:
        The validated run ID.

    Raises:
        ValueError:
            The value is missing, boolean, non-integer or non-positive.
    """
    if type(value) is not int or value <= 0:
        raise ValueError("Expected a positive integer CI run ID")
    return value


def wait_for_ci(github: GitHub, run_id: int) -> None:
    """Wait read-only for terminal CI, polling every two minutes for 12 minutes.

    Completion is not approval: callers must still use finish to validate success,
    repository, workflow, branch, SHA and metadata before any privileged action.

    Args:
        github:
            Repository-scoped GitHub adapter used only for reads.
        run_id:
            Positive integer identifying the exact dispatched CI run.

    Raises:
        ValueError:
            The run ID is invalid.
        TimeoutError:
            CI is still non-terminal after the bounded wait; no writes occur.
    """
    run_id = positive_run_id(run_id)
    for attempt in range(7):
        run = github.api(f"/actions/runs/{run_id}")
        if run["status"] == "completed":
            return
        if attempt < 6:
            time.sleep(120)
    raise TimeoutError("CI did not complete within 12 minutes")


def finish(github: GitHub, run_id: int, *, write: bool = False) -> None:
    """Merge or release only the current immutable SHA of verified own-repo CI.

    This function reads candidate metadata as data and never executes its code.
    All checks are repeated in the fresh privileged job to reject stale evidence.
    """
    run_id = positive_run_id(run_id)
    run = github.api(f"/actions/runs/{run_id}")
    workflow = github.api("/actions/workflows/ci.yml")
    if (
        run["conclusion"] != "success"
        or run["status"] != "completed"
        or run["workflow_id"] != workflow["id"]
        or run["path"] != ".github/workflows/ci.yml"
        or run["repository"]["full_name"] != github.repository
        or run["head_repository"]["full_name"] != github.repository
    ):
        raise ValueError("Untrusted CI evidence")
    sha = run["head_sha"]
    branch = run["head_branch"]
    if branch == BRANCH and run["event"] == "workflow_dispatch":
        commit = github.api(f"/commits/{sha}")
        if (
            run["actor"]["login"] != BOT
            or not commit["author"]
            or commit["author"]["login"] != BOT
        ):
            raise ValueError("Automation CI and commit must belong to the bot")
        pull = github.pull()
        if not pull or pull["head"]["sha"] != sha or github.head(BRANCH) != sha:
            raise ValueError("CI is not for the current automation PR head")
        base = github.head("main")
        comparison = github.api(f"/compare/{base}...{sha}")
        changed = comparison.get("files", [])
        if (
            comparison["status"] != "ahead"
            or comparison["behind_by"] != 0
            or len(changed) != len(FILES)
            or {item["filename"] for item in changed} != set(FILES)
            or any(item["status"] != "modified" for item in changed)
        ):
            raise ValueError("PR must be current-main plus metadata-only changes")
        target = validate_update(github.files(base), github.files(sha))
        if not pypi_usable(target):
            raise ValueError("Target no longer usable on PyPI")
        if github.head("main") != base:
            raise ValueError("Main advanced during validation")
        if not write:
            print("Verified current automation PR CI; merge eligible")
            return
        result = github.api(
            f"/pulls/{pull['number']}/merge",
            "PUT",
            {"sha": sha, "merge_method": "squash"},
        )
        if not result["merged"]:
            raise ValueError(f"Merge denied: {result}")
        github.dispatch("main")
    elif branch == "main" and run["event"] in ("push", "workflow_dispatch"):
        if github.head("main") != sha:
            raise ValueError("Stale main CI")
        target, _ = metadata(github.files(sha), aligned=True)
        if not pypi_usable(target):
            raise ValueError("Target no longer usable on PyPI")
        publish(github, sha, target, write=write)
    else:
        raise ValueError("CI event or branch is ineligible")


def publish(github: GitHub, sha: str, target: str, *, write: bool = False) -> None:
    """Create an immutable lightweight tag and release, failing on collisions."""
    tag = f"v{target}"
    existing = github.optional(f"/git/ref/tags/{tag}")
    if existing:
        reference = existing["object"]
        while reference["type"] == "tag":
            reference = github.api(f"/git/tags/{reference['sha']}")["object"]
        if reference["type"] != "commit" or reference["sha"] != sha:
            raise ValueError("Tag collision; tags are never rewritten")
    release = github.optional(f"/releases/tags/{tag}")
    if release and (
        not existing
        or release["draft"]
        or release["prerelease"]
        or release["tag_name"] != tag
    ):
        raise ValueError("Release collision")
    if github.head("main") != sha:
        raise ValueError("Main advanced before publication")
    if not write:
        print(f"Verified current main CI; {tag} publication eligible")
        return
    if not existing:
        github.api("/git/refs", "POST", {"ref": f"refs/tags/{tag}", "sha": sha})
    if not release:
        github.api(
            "/releases",
            "POST",
            {
                "tag_name": tag,
                "target_commitish": sha,
                "name": tag,
                "body": f"Aligned with upstream Slopo {target}.",
                "draft": False,
                "prerelease": False,
            },
        )


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as error:
        print(error.stderr or str(error), file=sys.stderr)
        raise SystemExit(1) from error
