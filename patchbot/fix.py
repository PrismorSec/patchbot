"""Tiered fix loop: one branch + one PR per vulnerable package.

Tier 0 (patchbot.bump) tries a deterministic version bump + lockfile
regen first: no agent involved, mirrors what Dependabot already does well.
Only when that fails to clear the advisory (or fails a configured
test_cmd) does the configured agent get a turn, with the failure itself as
its brief rather than the original vague "go fix this" task.

Sequential by design (`--max` caps how many packages get a PR per run) -
concurrent agents editing the same working tree would race on git state.
Every branch starts from the branch you ran patchbot on, and you are back on
it, with a clean tree, when the run ends.
"""
from __future__ import annotations

import os
import shutil
import subprocess
from collections import defaultdict
from pathlib import Path
from typing import Callable, List, Optional, Tuple

from patchbot import agents, bump
from patchbot.models import Finding, severity_rank, sort_findings
from patchbot.versions import parse_version, version_lt

# A fix has no business in CI config or dotfiles. The agent has a shell and
# reads advisory text from outside the repo, so a diff that reaches there is
# rejected rather than shipped in a PR.
_ALLOWED_DOTFILES = {".yarn", ".pnp.cjs", ".pnp.loader.mjs"}  # Yarn 2+ install state
_FORBIDDEN_NAMES = {"Jenkinsfile", "azure-pipelines.yml", "bitbucket-pipelines.yml",
                    "node_modules", "__pycache__"}  # install output nobody ignored

FAILED = ("failed", "pr-failed")


def _git(args: List[str], cwd: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)


def _git_ok(args: List[str], cwd: str) -> str:
    result = _git(args, cwd)
    if result.returncode != 0:
        raise RuntimeError(f"`git {args[0]}` failed: {(result.stderr or result.stdout).strip()}")
    return result.stdout.strip()


def group_by_package(findings: List[Finding]) -> dict:
    """{(ecosystem, name): findings}, worst severity first so --max keeps what matters."""
    groups = defaultdict(list)
    for f in sort_findings(findings):
        groups[f.package.key].append(f)
    return dict(sorted(groups.items(), key=lambda item: severity_rank(item[1][0].severity)))


def _lowest_fix(f: Finding) -> Optional[str]:
    """Scanners list a fix per release line; ones below the installed version are downgrades."""
    newer = [v for v in f.fixed_versions if version_lt(f.package.version, v)]
    return min(newer, key=parse_version, default=None)


def pick_target_version(group: List[Finding]) -> Optional[str]:
    """The lowest version that resolves every advisory in the group: for
    each finding take its lowest offered fix, then the highest of those
    across findings (a version has to clear every advisory at once)."""
    return max(filter(None, map(_lowest_fix, group)), key=parse_version, default=None)


def _installed(group: List[Finding]) -> str:
    return ", ".join(sorted({f.package.version for f in group}, key=parse_version))


def _files(group: List[Finding]) -> List[str]:
    return sorted({f.package.path for f in group if f.package.path})


def build_bump_prompt(ecosystem: str, name: str, group: List[Finding], target_version: str,
                      bump_detail: str = "") -> str:
    lines = [
        f"Fix the following security advisories affecting {ecosystem} package "
        f"'{name}' (currently {_installed(group)}) in this repository.",
        "",
    ]
    for f in group:
        lines.append(f"- {f.id} ({f.severity}): {f.summary or 'see ' + f.url}. "
                     f"Fixed in: {', '.join(f.fixed_versions)}.")
    lines += [
        "",
        f"Bump the package to {target_version} in every manifest and lockfile that "
        f"references it ({', '.join(_files(group)) or 'find them'}), then update the "
        "lockfile using the project's package manager so it stays in sync. "
        "Do not modify unrelated files or unrelated dependencies.",
    ]
    if bump_detail:
        lines += ["", "An automatic bump was tried first and gave up:", "", bump_detail]
    return "\n".join(lines)


def build_escalation_prompt(ecosystem: str, name: str, target_version: str, failure_detail: str) -> str:
    return (
        f"A deterministic bump of the {ecosystem} package '{name}' to "
        f"{target_version} did not fully fix things. Detail:\n\n"
        f"{failure_detail}\n\n"
        "Fix the code so the tests pass and the advisory no longer reproduces. "
        f"Do not downgrade '{name}' below {target_version}. "
        "Do not modify unrelated files or unrelated dependencies."
    )


def build_pr_body(ecosystem: str, name: str, group: List[Finding], target_version: str,
                  tier: str, tested: Optional[str], unfixable: List[Finding]) -> str:
    def cell(text: str) -> str:
        return " ".join(text.replace("|", "\\|").split())

    lines = [
        f"Updates **{name}** ({ecosystem}) from {_installed(group)} to {target_version} or newer.",
        "",
        "| Advisory | Severity | Summary | Fixed in |",
        "|---|---|---|---|",
    ]
    for f in group:
        link = f"[{f.id}]({f.url})" if f.url else f.id
        lines.append(f"| {link} | {f.severity} | {cell(f.summary)} | {', '.join(f.fixed_versions)} |")
    lines += [
        "",
        "**Checks**",
        "- Re-scanned after the change: none of the advisories above are reported.",
        f"- `{tested}` passed." if tested else "- No `test_cmd` is configured, so no tests were run.",
        "- Made by a version bump alone." if tier == "bump"
        else "- A coding agent changed this branch. Review the diff with that in mind.",
    ]
    if unfixable:
        lines.append(f"- Still open, no fixed release yet: {', '.join(f.id for f in unfixable)}.")
    return "\n".join(lines)


def _is_dotfile(path: str) -> bool:
    return any(part.startswith(".") and part not in _ALLOWED_DOTFILES for part in Path(path).parts)


def _touches_forbidden(paths: List[str]) -> List[str]:
    return [path for path in paths if _is_dotfile(path) or _FORBIDDEN_NAMES & set(Path(path).parts)]


def _stage(root: str) -> None:
    """Stage everything except new dotfiles, which are deleted. Agents and
    their hooks drop state directories in the tree; they are not the fix, and
    must be gone before test_cmd runs so the tests see what will ship."""
    _git_ok(["add", "-A"], root)
    added = _git_ok(["-c", "core.quotepath=off", "diff", "--cached", "--name-only", "--no-renames",
                     "--diff-filter=A", "HEAD"], root).splitlines()
    stray = [path for path in added if _is_dotfile(path)]
    if stray:
        _git_ok(["rm", "-f", "--quiet", "--", *stray], root)


def _verify(cwd: str, root: str, branch: str, base_sha: str, group: List[Finding],
            files: List[str], scan: Callable[[], List[Finding]], test_cmd: Optional[str]) -> Tuple[bool, str]:
    """Is the working tree a shippable fix? The detail of a failure is
    suitable for handing to the next tier as its prompt. Leaves the change
    staged, so files that test_cmd writes afterwards stay out of the commit."""
    if _git(["symbolic-ref", "--short", "HEAD"], root).stdout.strip() != branch:
        return False, f"the repository is no longer on branch {branch}"

    # Before staging: with changed ignore rules, `add` and `clean` would reach
    # files the user keeps out of git, and cleaning up would delete them.
    if _git_ok(["diff", "--name-only", base_sha, "--", ":(glob)**/.gitignore"], root):
        return False, "the change touched .gitignore"

    # Compare with where we started, not HEAD: an agent may have committed.
    _stage(root)
    changed = _git_ok(["-c", "core.quotepath=off", "diff", "--cached", "--name-only", "--no-renames", base_sha],
                      root).splitlines()
    if not changed:
        return False, "nothing changed"
    forbidden = _touches_forbidden(changed)
    if forbidden:
        return False, "the change touched CI config, dotfiles or installed packages: " + ", ".join(forbidden[:10])
    gone = [path for path in files if not os.path.exists(path)]
    if gone:
        return False, f"the change deleted {', '.join(gone)}"

    try:
        after = scan()
    except (RuntimeError, ValueError, OSError) as exc:
        return False, f"the re-scan failed: {exc}"
    wanted = set().union(*(f.ids for f in group))
    still = [f for f in after if f.package.key == group[0].package.key and f.ids & wanted]
    if still:
        return False, "still vulnerable after the change: " + ", ".join(
            sorted({f"{f.id} ({f.package.name} {f.package.version} in {f.package.path})" for f in still}))

    if test_cmd:
        result = subprocess.run(test_cmd, shell=True, cwd=cwd, text=True, errors="replace",
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        if result.returncode != 0:
            tail = "\n".join(result.stdout.splitlines()[-80:])
            return False, f"test_cmd `{test_cmd}` failed (exit {result.returncode}):\n{tail}"

    return True, ""


def _preflight(cwd: str, open_pr: bool) -> Tuple[str, str]:
    """Refuse to start anywhere the loop could lose work. -> (repo root, branch)"""
    if _git(["rev-parse", "--is-inside-work-tree"], cwd).stdout.strip() != "true":
        raise RuntimeError(f"{cwd} is not in a git repository; `patchbot fix` works on branches")
    root = _git_ok(["rev-parse", "--show-toplevel"], cwd)
    if _git_ok(["status", "--porcelain"], root):
        raise RuntimeError("you have uncommitted changes or untracked files. Commit, stash or ignore "
                           "them first (`git status` lists them), or preview with --dry-run")
    base = _git(["symbolic-ref", "--short", "HEAD"], root).stdout.strip()
    if not base:
        raise RuntimeError("HEAD is detached; check out the branch the fixes should start from")
    if open_pr:
        if shutil.which("gh") is None:
            raise RuntimeError("--pr needs the GitHub CLI (https://cli.github.com), logged in")
        if _git(["remote", "get-url", "origin"], root).returncode != 0:
            raise RuntimeError("--pr needs a git remote named 'origin'")
    return root, base


def _run_agent(agent, agent_name: str, prompt: str, cwd: str, root: str, branch: str,
               model: Optional[str], agent_config: dict) -> str:
    """Give the agent its turn. Returns a note about anything that went wrong."""
    try:
        if agent_name != "managed":
            code = agent.run(prompt, cwd, model=model, config=agent_config)
        else:
            # The session edits a remote clone, not `cwd`: push what we have so
            # far so it exists to check out, then pull its result back.
            _stage(root)
            _git_ok(["commit", "--allow-empty", "-m", "wip: patchbot handoff"], root)
            _git_ok(["push", "-u", "origin", branch], root)
            prompt += (
                f"\n\nWork on the '{branch}' branch (already checked out). "
                "Commit and push your fix to that same branch when done."
            )
            code = agent.run(prompt, cwd, model=model, config={**agent_config, "branch": branch})
            _git_ok(["fetch", "origin", branch], root)
            _git_ok(["reset", "--hard", "FETCH_HEAD"], root)
    except subprocess.TimeoutExpired as exc:  # str(exc) would repeat the whole prompt
        return f"agent {agent_name!r} timed out after {exc.timeout:g} seconds"
    except Exception as exc:  # plugin and SDK code: any failure means "not fixed", never a stranded branch
        return f"agent {agent_name!r} could not run: {exc}"
    return f"agent {agent_name!r} exited with code {code}" if code else ""


def run(
    findings: List[Finding],
    cwd: str,
    agent_name: str,
    max_prs: int,
    open_pr: bool,
    scan: Callable[[], List[Finding]],
    test_cmd: Optional[str] = None,
    dry_run: bool = False,
    model: Optional[str] = None,
    agent_config: Optional[dict] = None,
) -> List[dict]:
    """Fix up to `max_prs` vulnerable packages. `scan` re-runs the scan that
    produced `findings`. Returns a report list of {package, status, detail}
    dicts, one per package looked at."""
    agent = None if agent_name == "none" else agents.get(agent_name)
    root = base = ""
    if not dry_run:
        root, base = _preflight(cwd, open_pr)
        outside = [path for path in _files(findings)
                   if os.path.isfile(path) and not Path(path).resolve().is_relative_to(Path(root).resolve())]
        if outside:
            raise RuntimeError(f"{outside[0]} is outside the git repository at {root}; fix one repository at a time")

    results: List[dict] = []
    attempted = 0
    for (ecosystem, name), everything in group_by_package(findings).items():
        def report(status: str, detail: str) -> None:
            results.append({"package": f"{ecosystem}:{name}", "status": status, "detail": detail})

        # Some of a package's advisories may have no fixed release; clear the rest.
        group = [f for f in everything if _lowest_fix(f)]
        unfixable = [f for f in everything if not _lowest_fix(f)]
        if not group:
            report("skipped", "no fixed version is known for " + ", ".join(f.id for f in everything))
            continue
        target = pick_target_version(group)
        # A scanner may name something that isn't a file here, such as "Node.js".
        files = [path for path in _files(group) if os.path.isfile(path)]
        ids = ", ".join(dict.fromkeys(f.id for f in group))

        if attempted >= max_prs:
            report("skipped", f"over the limit of {max_prs} per run (--max)")
            continue
        if dry_run:
            attempted += 1
            report("dry-run", f"{_installed(group)} -> {target} in {', '.join(files) or 'unknown file'}\n"
                              f"    clears {ids}")
            continue

        branch = f"patchbot/{ecosystem}-{name}".replace("/", "-")
        if _git(["rev-parse", "--verify", "--quiet", f"refs/heads/{branch}"], root).returncode == 0:
            report("skipped", f"branch {branch} already exists; merge it, or `git branch -D {branch}` to retry")
            continue
        if (open_pr or agent_name == "managed") and _git_ok(["ls-remote", "--heads", "origin", branch], root):
            report("skipped", f"branch {branch} is already on origin; merge or delete it to retry")
            continue

        attempted += 1
        base_sha = _git_ok(["rev-parse", "HEAD"], root)
        _git_ok(["switch", "-c", branch], root)
        keep = False
        try:
            # Tier 0: deterministic bump, no agent. One directory at a time.
            tier = "bump"
            bumped, detail = True, ""
            for directory in sorted({os.path.dirname(p) or "." for p in files}) or [cwd]:
                bumped, detail = bump.try_bump(directory, ecosystem, name, target)
                if not bumped:
                    break
            ok = False
            if bumped:
                ok, detail = _verify(cwd, root, branch, base_sha, group, files, scan, test_cmd)

            # Tier 1: agent escalation, only on tier-0 failure.
            if not ok and agent is not None:
                tier = "agent"
                prompt = (build_escalation_prompt(ecosystem, name, target, detail) if bumped
                          else build_bump_prompt(ecosystem, name, group, target, detail))
                note = _run_agent(agent, agent_name, prompt, cwd, root, branch, model, agent_config or {})
                ok, after = _verify(cwd, root, branch, base_sha, group, files, scan, test_cmd)
                if not ok:
                    detail = "\n".join(filter(None, [f"bump: {detail}", note, f"after the agent: {after}"]))

            if not ok:
                report("failed", detail)
                continue

            if _git(["diff", "--cached", "--quiet"], root).returncode != 0:
                _git_ok(["commit", "-m", f"fix({ecosystem}): patch {name} ({ids})"], root)
            keep = True
            if not open_pr:
                report("committed", f"{branch} ({tier})")
                continue
            _git_ok(["push", "-u", "origin", branch], root)
            pr = subprocess.run(
                ["gh", "pr", "create", "--title", f"fix({ecosystem}): patch {name}",
                 "--body", build_pr_body(ecosystem, name, group, target, tier, test_cmd, unfixable),
                 "--head", branch, "--base", base],
                cwd=root, capture_output=True, text=True,
            )
            if pr.returncode == 0:
                report("pr-opened", f"{pr.stdout.strip() or branch} ({tier})")
            else:
                report("pr-failed", f"{branch} is pushed, but `gh pr create` failed: {pr.stderr.strip()}")
        except RuntimeError as exc:  # a git step failed
            report("pr-failed" if keep else "failed", str(exc))
        finally:
            # The tree was clean when we started, so nothing here is the user's.
            # Clean last, under the base branch's own ignore rules.
            _git(["reset", "--hard"], root)
            _git_ok(["switch", "--discard-changes", base], root)
            _git(["clean", "-fd"], root)
            if not keep:
                _git(["branch", "-D", branch], root)
                if agent_name == "managed":
                    _git(["push", "origin", "--delete", branch], root)

    return results
