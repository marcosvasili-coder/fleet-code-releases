"""Daily T3 release check. Keep subprocess diagnostics off public runners' logs."""

import base64
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tarfile


UPSTREAM = "pingdotgg/t3code"
BASE = "refs/heads/trial-base"
TARGET = "refs/heads/trial-target"
FAILURE_MARKER = "<!-- upstream-release-check: failure -->"


def checked_tag(value):
    if not isinstance(value, str) or not re.fullmatch(r"v[0-9]{1,9}(\.[0-9]{1,9}){2}", value):
        raise ValueError("Unexpected release tag")
    return value


def run(args, *, cwd=None, env=None, allowed=(0,)):
    result = subprocess.run(args, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    if result.returncode not in allowed:
        raise RuntimeError("Command failed")
    return result


def report_issue(tag):
    titles = {
        f"T3 Code release {tag} is ready for review",
        f"T3 Code release {tag} check failed",
        f"T3 Code release {tag} is already integrated",
    }
    repo = os.environ["GITHUB_REPOSITORY"]
    pages = json.loads(run([
        "gh", "api", "--paginate", "--slurp", f"repos/{repo}/issues?state=all&per_page=100",
    ]).stdout)
    return next((
        issue
        for page in pages
        for issue in page
        if issue["title"] in titles
        and issue["user"]["login"] == "github-actions[bot]"
        and "pull_request" not in issue
    ), None)


def is_failure(issue):
    body = (issue.get("body") or "").rstrip()
    return body.endswith(FAILURE_MARKER)


def output(key, value):
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as file:
        file.write(f"{key}={value}\n")


def summary(message):
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as file:
        file.write(message + "\n")


def select():
    release = json.loads(run(["gh", "api", f"repos/{UPSTREAM}/releases/latest"]).stdout)
    if release["draft"] or release["prerelease"]:
        raise ValueError("Expected a published stable release")
    tag = checked_tag(release["tag_name"])
    issue = report_issue(tag)
    if issue and not is_failure(issue):
        summary(f"T3 Code {tag} was already reported.")
    else:
        output("tag", tag)


def git_env(scratch):
    return {
        "PATH": os.environ["PATH"],
        "HOME": str(scratch),
        "TMPDIR": str(scratch),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_ATTR_NOSYSTEM": "1",
        "GIT_TERMINAL_PROMPT": "0",
    }


def fetch(scratch):
    token = os.environ.pop("SOURCE_TOKEN")
    if not token:
        raise ValueError("Missing read token")
    scratch.mkdir(mode=0o700)
    repo = scratch / "source"
    env = git_env(scratch)
    run(["git", "init", "-q", "--template=", str(repo)], env=env)
    auth = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    env.update({
        "GIT_CONFIG_COUNT": "2",
        "GIT_CONFIG_KEY_0": "http.https://github.com/.extraheader",
        "GIT_CONFIG_VALUE_0": f"Authorization: basic {auth}",
        "GIT_CONFIG_KEY_1": "http.followRedirects",
        "GIT_CONFIG_VALUE_1": "false",
    })
    owner = os.environ["GITHUB_REPOSITORY_OWNER"]
    run([
        "git", "fetch", "--no-tags", "--no-recurse-submodules",
        f"https://github.com/{owner}/m3code.git", f"refs/heads/main:{BASE}",
    ], cwd=repo, env=env)


def trial(scratch, tag):
    run([
        "git", "fetch", "--no-tags", "--no-recurse-submodules",
        f"https://github.com/{UPSTREAM}.git", f"refs/tags/{tag}:refs/tags/{tag}",
    ], cwd=scratch / "source", env=git_env(scratch))
    merge_release(scratch, tag)


def merge_release(scratch, tag):
    repo = scratch / "source"
    env = git_env(scratch)

    def git(*args, allowed=(0,)):
        return run(["git", *args], cwd=repo, env=env, allowed=allowed)

    def conflicts():
        return git("diff", "--no-ext-diff", "--name-only", "--diff-filter=U", "-z").stdout.count(b"\0")

    target = git("rev-parse", "--verify", f"refs/tags/{tag}^{{commit}}").stdout.decode().strip()
    git("update-ref", TARGET, target)
    if git("merge-base", "--is-ancestor", TARGET, BASE, allowed=(0, 1)).returncode == 0:
        summary(f"T3 Code {tag} is already integrated.")
        output("integrated", "true")
        return

    # Extract executable rules from the trusted commit before materializing the merge.
    trusted = scratch / "rules"
    archive = git("archive", BASE, "scripts/fork-merge", "scripts/fork-checks").stdout
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:") as files:
        files.extractall(trusted, filter="data")

    git("sparse-checkout", "set", "--no-cone", "/*", "!/.repos/")
    git("checkout", "-q", "--detach", BASE)
    merge = git(
        "-c", "user.name=Release check", "-c", "user.email=release-check@users.noreply.github.com",
        "-c", "merge.conflictStyle=diff3", "merge", "--no-commit", "--no-ff", TARGET,
        allowed=(0, 1),
    )
    if git("rev-parse", "--verify", "MERGE_HEAD").stdout.decode().strip() != target:
        raise RuntimeError("Trial merge did not start")
    raw = conflicts()
    if merge.returncode == 1 and raw == 0:
        raise RuntimeError("Merge failed without conflicts")

    remaining = ""
    if raw:
        try:
            run([
                "node", "--max-old-space-size=3072", str(trusted / "scripts/fork-merge/apply-decisions.ts"),
                "--apply",
            ], cwd=repo, env=env)
        except RuntimeError:
            # A partially applied rule pass cannot supply a reliable count.
            pass
        else:
            remaining = str(conflicts())
    else:
        remaining = "0"
    output("raw", raw)
    output("remaining", remaining)


def notify(tag):
    result = os.environ["TRIAL_RESULT"]
    integrated = result == "success" and os.environ["INTEGRATED"] == "true"
    existing = report_issue(tag)
    if existing and (not is_failure(existing) or result == "failure"):
        return
    if integrated and not existing:
        return

    repo = os.environ["GITHUB_REPOSITORY"]
    run_id = os.environ["GITHUB_RUN_ID"]
    if not re.fullmatch(r"[0-9]+", run_id):
        raise ValueError("Unexpected workflow run ID")

    body = f"[T3 Code {tag}](https://github.com/{UPSTREAM}/releases/tag/{tag})\n\n"
    if result == "failure":
        title = f"T3 Code release {tag} check failed"
        body += "The release check failed. See the failed step in the workflow run."
    elif integrated:
        title = f"T3 Code release {tag} is already integrated"
        body += f"T3 Code {tag} is already integrated. The release check is complete."
    elif result == "success":
        title = f"T3 Code release {tag} is ready for review"
        raw = os.environ["RAW_COUNT"]
        remaining = os.environ["REMAINING_COUNT"]
        if not re.fullmatch(r"[0-9]+", raw) or (remaining and not re.fullmatch(r"[0-9]+", remaining)):
            raise ValueError("Unexpected conflict count")
        body += f"Files in conflict in the trial merge: **{raw}**.\n\n"
        if remaining:
            body += f"Files still in conflict after standing decisions (if needed): **{remaining}**."
        else:
            body += "The standing decision pass failed. The initial Git count is shown above."
    else:
        raise ValueError("Unexpected trial result")
    body += f"\n\n[Workflow run](https://github.com/{repo}/actions/runs/{run_id})"

    issue_body = body
    if result == "failure":
        issue_body += f"\n\n{FAILURE_MARKER}"
    fields = ["-f", f"title={title}", "-f", f"body={issue_body}"]
    if existing:
        number = int(existing["number"])
        if integrated:
            fields.extend(["-f", "state=closed"])
        else:
            run([
                "gh", "api", "--method", "POST", f"repos/{repo}/issues/{number}/comments",
                "-f", "body=The release check succeeded. The release is ready for review.",
            ])
            fields.extend(["-f", "state=open"])
        run(["gh", "api", "--method", "PATCH", f"repos/{repo}/issues/{number}", *fields])
    else:
        owner = os.environ["GITHUB_REPOSITORY_OWNER"]
        run(["gh", "api", f"repos/{repo}/assignees/{owner}"])
        issue = json.loads(run([
            "gh", "api", "--method", "POST", f"repos/{repo}/issues",
            *fields, "-f", f"assignees[]={owner}",
        ]).stdout)
        number = int(issue["number"])
    summary(body + f"\n\n[Release report](https://github.com/{repo}/issues/{number})")


def main():
    command = sys.argv[1]
    try:
        if command == "select":
            select()
        elif command == "notify":
            notify(checked_tag(os.environ["RELEASE_TAG"]))
        elif command == "fetch":
            fetch(Path(os.environ["RUNNER_TEMP"]) / "upstream-trial")
        elif command == "trial":
            trial(Path(os.environ["RUNNER_TEMP"]) / "upstream-trial",
                  checked_tag(os.environ["RELEASE_TAG"]))
        else:
            raise ValueError("Unknown stage")
    except Exception:
        # Tracebacks and tool output can contain private paths or credentials.
        sys.exit("Release check stage failed. See the failed step for the stage name.")


if __name__ == "__main__":
    main()
