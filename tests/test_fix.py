"""The fix loop against real git repos, a bare "origin", and a stub `gh`."""
import os
import subprocess
import types

import pytest

from patchbot import cli, fix, inventory
from patchbot.models import Finding, Package
from patchbot.versions import version_lt

FIXED = {"flask": "2.0.3", "jinja2": "3.0.1"}


def git(repo, *args):
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=True).stdout.strip()


@pytest.fixture
def repo(tmp_path, monkeypatch):
    for role in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{role}_NAME", "test")
        monkeypatch.setenv(f"GIT_{role}_EMAIL", "test@example.com")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    origin, path = tmp_path / "origin.git", tmp_path / "repo"
    subprocess.run(["git", "init", "-q", "--bare", str(origin)], check=True)
    subprocess.run(["git", "init", "-q", "-b", "main", str(path)], check=True)
    (path / "requirements.txt").write_text("flask==2.0.0\njinja2==3.0.0\n")
    git(path, "add", "-A")
    git(path, "commit", "-q", "-m", "init")
    git(path, "remote", "add", "origin", str(origin))
    git(path, "push", "-q", "-u", "origin", "main")
    return path


@pytest.fixture
def gh(tmp_path, monkeypatch):
    """A `gh` that records its arguments. Create `fail` to make it fail."""
    bindir = tmp_path / "bin"
    bindir.mkdir()
    log, fail = tmp_path / "gh.log", bindir / "fail"
    script = bindir / "gh"
    script.write_text(f'#!/bin/sh\nif [ -f "{fail}" ]; then echo "not allowed to create PRs" >&2; exit 1; fi\n'
                      f'printf "%s\\n" "$@" >> "{log}"\necho https://example.com/pull/1\n')
    script.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")
    return types.SimpleNamespace(log=log, fail=fail)


def scanner(repo):
    def scan():
        return [Finding(f"GHSA-{p.name}", p, [FIXED[p.name]], "critical" if p.name == "jinja2" else "high", "a | b")
                for p in inventory.collect([str(repo)]) if p.name in FIXED and version_lt(p.version, FIXED[p.name])]
    return scan


def run(repo, agent_name="none", findings=None, scan=None, max_prs=5, open_pr=False, **kwargs):
    scan = scan or scanner(repo)
    return fix.run(findings or scan(), str(repo), agent_name=agent_name, max_prs=max_prs,
                   open_pr=open_pr, scan=scan, **kwargs)


def use_agent(monkeypatch, fn):
    monkeypatch.setattr(fix.agents, "get", lambda name: types.SimpleNamespace(
        run=lambda prompt, cwd, model=None, timeout=600, config=None: fn(prompt)))


def assert_back_on_clean_main(repo, *branches):
    assert git(repo, "branch", "--show-current") == "main"
    assert git(repo, "status", "--porcelain") == ""
    assert set(git(repo, "branch", "--format=%(refname:short)").split()) == {"main", *branches}


def test_dry_run_changes_nothing_even_on_a_dirty_tree(repo):
    (repo / "wip.txt").write_text("mine")
    results = run(repo, dry_run=True)
    assert [r["status"] for r in results] == ["dry-run", "dry-run"]
    assert "2.0.0 -> 2.0.3" in results[1]["detail"]
    assert git(repo, "status", "--porcelain") == "?? wip.txt"


def test_each_package_gets_its_own_branch_from_main(repo):
    results = run(repo)
    assert [(r["package"], r["status"]) for r in results] == [("pip:jinja2", "committed"), ("pip:flask", "committed")]
    assert git(repo, "show", "patchbot-pip-flask:requirements.txt") == "flask==2.0.3\njinja2==3.0.0"
    assert git(repo, "show", "patchbot-pip-jinja2:requirements.txt") == "flask==2.0.0\njinja2==3.0.1"
    assert git(repo, "rev-parse", "patchbot-pip-flask^") == git(repo, "rev-parse", "main")
    assert_back_on_clean_main(repo, "patchbot-pip-flask", "patchbot-pip-jinja2")


@pytest.mark.parametrize("path", ["requirements.txt", "new.txt"])
def test_uncommitted_work_is_refused_and_kept(repo, path):
    with open(repo / path, "a") as f:
        f.write("# precious\n")
    with pytest.raises(RuntimeError, match="uncommitted changes"):
        run(repo)
    assert "# precious" in (repo / path).read_text()


def test_not_a_git_repo_and_detached_head(repo, tmp_path):
    outside = tmp_path / "plain"
    outside.mkdir()
    (outside / "requirements.txt").write_text("flask==2.0.0\n")
    with pytest.raises(RuntimeError, match="not in a git repository"):
        run(outside)
    git(repo, "checkout", "-q", "--detach")
    with pytest.raises(RuntimeError, match="detached"):
        run(repo)


def test_second_run_leaves_existing_branches_alone(repo):
    run(repo)
    heads = git(repo, "for-each-ref", "refs/heads")
    assert [r["status"] for r in run(repo)] == ["skipped", "skipped"]
    assert git(repo, "for-each-ref", "refs/heads") == heads


def test_max_keeps_the_worst(repo):
    assert [(r["package"], r["status"]) for r in run(repo, max_prs=1)] == [
        ("pip:jinja2", "committed"), ("pip:flask", "skipped")]


def test_pull_requests(repo, gh):
    results = run(repo, open_pr=True, test_cmd="true")
    assert [r["status"] for r in results] == ["pr-opened", "pr-opened"]
    assert "https://example.com/pull/1" in results[0]["detail"]
    log = gh.log.read_text()
    assert "--base\nmain" in log and "| GHSA-flask | high | a \\| b | 2.0.3 |" in log and "`true` passed" in log
    assert "patchbot-pip-flask" in git(repo, "ls-remote", "--heads", "origin")
    # A fresh clone, as in CI, has no local branches but must not open duplicates.
    git(repo, "branch", "-D", "patchbot-pip-flask", "patchbot-pip-jinja2")
    assert {r["status"] for r in run(repo, open_pr=True)} == {"skipped"}


def test_failed_pull_request_is_reported_and_keeps_the_branch(repo, gh):
    gh.fail.touch()
    results = run(repo, open_pr=True, max_prs=1)
    assert results[0]["status"] == "pr-failed" and "not allowed to create PRs" in results[0]["detail"]
    assert_back_on_clean_main(repo, "patchbot-pip-jinja2")


def test_failed_push_is_reported(repo, gh):
    git(repo, "remote", "set-url", "--push", "origin", "/nonexistent.git")
    results = run(repo, open_pr=True, max_prs=1)
    assert results[0]["status"] == "pr-failed" and "git push" in results[0]["detail"]


def test_failing_tests_discard_the_branch_and_show_the_log(repo):
    results = run(repo, max_prs=1, test_cmd="echo junk > leftover.txt; echo assertion went wrong >&2; exit 3")
    assert results[0]["status"] == "failed"
    assert "exit 3" in results[0]["detail"] and "assertion went wrong" in results[0]["detail"]
    assert_back_on_clean_main(repo)


def test_files_written_by_the_tests_are_not_committed(repo):
    run(repo, max_prs=1, test_cmd="echo junk > coverage.xml")
    assert git(repo, "diff", "--name-only", "main", "patchbot-pip-jinja2") == "requirements.txt"
    assert_back_on_clean_main(repo, "patchbot-pip-jinja2")


def test_agent_gets_the_failure_and_can_fix_the_code(repo, monkeypatch):
    prompts = []

    def agent(prompt):
        prompts.append(prompt)
        (repo / "app.py").write_text("compatible = True\n")
    use_agent(monkeypatch, agent)
    results = run(repo, "claude", max_prs=1, test_cmd="test -f app.py || { echo needs app.py; exit 1; }")
    assert results[0]["status"] == "committed" and "(agent)" in results[0]["detail"]
    assert "needs app.py" in prompts[0]
    assert git(repo, "diff", "--name-only", "main", "patchbot-pip-jinja2").split() == ["app.py", "requirements.txt"]


CI = ".github/workflows/ci.yml"


@pytest.fixture
def repo_with_ci(repo):
    (repo / CI).parent.mkdir(parents=True)
    (repo / CI).write_text("original")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "ci")
    return repo


def _agent_that_writes(repo, path, commit):
    def agent(prompt):
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_text("unwanted")
        (repo / "app.py").write_text("x = 1\n")
        if commit:
            git(repo, "add", "-A")
            git(repo, "commit", "-q", "-m", "done")
    return agent


@pytest.mark.parametrize("path,commit", [
    (CI, False), (CI, True), (".npmrc", True), ("Jenkinsfile", False), ("node_modules/x/i.js", False)])
def test_agent_cannot_ship_ci_or_dotfile_changes(repo_with_ci, monkeypatch, path, commit):
    repo = repo_with_ci
    use_agent(monkeypatch, _agent_that_writes(repo, path, commit))
    results = run(repo, "claude", max_prs=1, test_cmd="test -f app.py")
    assert results[0]["status"] == "failed" and path in results[0]["detail"]
    assert_back_on_clean_main(repo)
    assert (repo / CI).read_text() == "original"


@pytest.mark.parametrize("path", [".state/log.json", ".github/workflows/new.yml", "sub/.hidden"])
def test_new_dotfiles_are_left_out_of_the_fix(repo_with_ci, monkeypatch, path):
    repo = repo_with_ci
    use_agent(monkeypatch, _agent_that_writes(repo, path, False))
    results = run(repo, "claude", max_prs=1, test_cmd=f"test -f app.py && test ! -e {path}")
    assert results[0]["status"] == "committed"
    assert git(repo, "diff", "--name-only", "main", "patchbot-pip-jinja2").split() == ["app.py", "requirements.txt"]
    assert_back_on_clean_main(repo, "patchbot-pip-jinja2")


@pytest.mark.parametrize("commit", [False, True], ids=["left-dirty", "committed-by-agent"])
def test_ignored_files_survive_an_agent_that_edits_gitignore(repo, monkeypatch, commit):
    (repo / ".gitignore").write_text(".local\nbuild/\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "ignore")
    (repo / "build").mkdir()
    for path in (".local", "build/out.bin"):
        (repo / path).write_text("mine")

    def agent(prompt):
        (repo / ".gitignore").write_text("")
        if commit:
            git(repo, "commit", "-q", "-m", "tidy", ".gitignore")
    use_agent(monkeypatch, agent)
    results = run(repo, "claude", max_prs=1, test_cmd="false")
    assert results[0]["status"] == "failed" and ".gitignore" in results[0]["detail"]
    assert (repo / ".local").read_text() == (repo / "build/out.bin").read_text() == "mine"
    assert_back_on_clean_main(repo)


def test_agent_that_commits_its_own_work(repo, monkeypatch):
    def agent(prompt):
        (repo / "app.py").write_text("x = 1\n")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "agent commit")
    use_agent(monkeypatch, agent)
    assert run(repo, "claude", max_prs=1, test_cmd="test -f app.py")[0]["status"] == "committed"
    assert_back_on_clean_main(repo, "patchbot-pip-jinja2")


def test_deleting_the_manifest_is_not_a_fix(repo, monkeypatch):
    use_agent(monkeypatch, lambda prompt: (repo / "requirements.txt").unlink())
    results = run(repo, "claude", max_prs=1, test_cmd="false")
    assert results[0]["status"] == "failed" and "deleted" in results[0]["detail"]
    assert_back_on_clean_main(repo)


@pytest.mark.parametrize("error", [FileNotFoundError("claude"), RuntimeError("no key"),
                                   subprocess.TimeoutExpired("claude", 600), KeyError("sdk")])
def test_agent_crash_never_strands_the_user(repo, monkeypatch, error):
    def agent(prompt):
        raise error
    use_agent(monkeypatch, agent)
    results = run(repo, "claude", test_cmd="false")
    assert [r["status"] for r in results] == ["failed", "failed"]
    assert ("timed out after 600 seconds" if isinstance(error, subprocess.TimeoutExpired) else "could not run") in results[0]["detail"]
    assert_back_on_clean_main(repo)


def test_interrupt_restores_the_branch(repo, monkeypatch):
    def agent(prompt):
        raise KeyboardInterrupt
    use_agent(monkeypatch, agent)
    with pytest.raises(KeyboardInterrupt):
        run(repo, "claude", test_cmd="false")
    assert_back_on_clean_main(repo)


def test_failed_rescan_is_not_a_fix(repo):
    findings = scanner(repo)()

    def scan():
        raise RuntimeError("OSV.dev is down")
    results = run(repo, findings=findings, scan=scan, max_prs=1)
    assert results[0]["status"] == "failed" and "OSV.dev is down" in results[0]["detail"]
    assert_back_on_clean_main(repo)


def test_managed_agent_failure_cleans_up_the_remote(repo, monkeypatch):
    use_agent(monkeypatch, lambda prompt: 1)
    results = run(repo, "managed", max_prs=1, test_cmd="false")
    assert results[0]["status"] == "failed" and "exited with code 1" in results[0]["detail"]
    assert "patchbot" not in git(repo, "ls-remote", "--heads", "origin")
    assert_back_on_clean_main(repo)


def test_managed_agent_push_is_pulled_back_and_checked(repo, tmp_path, monkeypatch):
    def agent(prompt):
        clone = tmp_path / "sandbox"
        subprocess.run(["git", "clone", "-q", "-b", "patchbot-pip-jinja2",
                        str(tmp_path / "origin.git"), str(clone)], check=True)
        (clone / "app.py").write_text("x = 1\n")
        git(clone, "add", "-A")
        git(clone, "commit", "-q", "-m", "remote fix")
        git(clone, "push", "-q")
    use_agent(monkeypatch, agent)
    assert run(repo, "managed", max_prs=1, test_cmd="test -f app.py")[0]["status"] == "committed"
    assert "app.py" in git(repo, "diff", "--name-only", "main", "patchbot-pip-jinja2")
    assert_back_on_clean_main(repo, "patchbot-pip-jinja2")


def test_every_directory_with_the_package_is_bumped(repo):
    (repo / "svc").mkdir()
    (repo / "svc/requirements.txt").write_text("jinja2==3.0.0\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "svc")
    run(repo, max_prs=1)
    assert git(repo, "diff", "--name-only", "main", "patchbot-pip-jinja2").split() == [
        "requirements.txt", "svc/requirements.txt"]


def test_no_known_fix_is_skipped_and_does_not_block_the_rest(repo):
    pkg = Package("pip", "jinja2", "3.0.0", str(repo / "requirements.txt"))
    findings = scanner(repo)() + [Finding("GHSA-open", pkg), Finding("X", Package("unknown", "a.py", "", "a.py"))]
    results = run(repo, findings=findings)
    assert {r["package"]: r["status"] for r in results} == {
        "pip:jinja2": "committed", "pip:flask": "committed", "unknown:a.py": "skipped"}


@pytest.mark.parametrize("installed,per_finding,expected", [
    ("3.0.0", [["2.1.0", "3.0.5"], ["3.0.2"]], "3.0.5"),   # 2.1.0 would be a downgrade
    ("1.0.0", [["1.10.0", "1.9.0"]], "1.9.0"),
    ("3.0.0", [["2.0.0"]], None),
])
def test_target_version(installed, per_finding, expected):
    pkg = Package("npm", "x", installed)
    assert fix.pick_target_version([Finding(str(i), pkg, f) for i, f in enumerate(per_finding)]) == expected


def test_files_outside_the_repository_are_refused(repo, tmp_path):
    (tmp_path / "other").mkdir()
    (tmp_path / "other/requirements.txt").write_text("flask==2.0.0\n")
    with pytest.raises(RuntimeError, match="outside the git repository"):
        run(repo, findings=scanner(tmp_path / "other")())


@pytest.mark.parametrize("paths,expected", [(["api"], "api"), (["api", "web"], "repo")])
def test_test_cmd_runs_in_the_right_directory(repo, tmp_path, monkeypatch, paths, expected):
    for name in ("api", "web"):
        (repo / name).mkdir()
        (repo / name / "requirements.txt").write_text("jinja2==3.0.0\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "services")
    monkeypatch.chdir(repo)
    monkeypatch.setattr(cli, "_collect_findings", lambda cfg, quiet=False: [
        f for path in cfg.paths for f in scanner(path)()])
    log = tmp_path / "cwd"
    assert cli.main(["fix", *paths, "--agent", "none", "--test-cmd", f"basename $PWD > {log}"]) == 0
    assert log.read_text().strip() == expected
