<div align="center">

# patchbot

**Finds vulnerable dependencies and opens the pull requests that fix them.**

[![PyPI](https://img.shields.io/pypi/v/patchbot?color=blue)](https://pypi.org/project/patchbot/)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue)](https://pypi.org/project/patchbot/)
[![CI](https://github.com/PrismorSec/patchbot/actions/workflows/ci.yml/badge.svg)](https://github.com/PrismorSec/patchbot/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](https://github.com/PrismorSec/patchbot/blob/main/LICENSE)

<img src="https://raw.githubusercontent.com/PrismorSec/patchbot/main/docs/img/patchbot-demo.gif" alt="patchbot finds advisories, fixes them, and re-scans clean" width="800">

</div>

patchbot reads your lockfiles, checks every package against [OSV.dev](https://osv.dev), and fixes what it finds, one branch per package. It tries a plain version bump first. If the bump breaks your tests, it hands the failure to a coding agent (Claude Code, Codex, or your own) to fix the code. It re-scans before it commits anything.

- [Get started](#get-started)
- [Everyday use](#everyday-use)
- [What it reads and what it can fix](#what-it-reads-and-what-it-can-fix)
- [Run it in GitHub Actions](#run-it-in-github-actions)
- [Configuration](#configuration)
- [Choose an agent](#choose-an-agent)
- [Troubleshooting](#troubleshooting)

## Get started

You need Python 3.11 or newer. Scanning needs no account or API key.

**1. Install**

```bash
pip install patchbot
```

**2. Scan.** Run this in your project's directory. It changes nothing.

```bash
patchbot scan
```

```
patchbot: checking 1 package(s) from 1 file(s)
SEVERITY  PACKAGE     VERSION  ID                   FIXED IN  FILE               SOURCE
HIGH      npm:lodash  4.17.20  GHSA-35jh-r3h4-6jhm  4.17.21   package-lock.json  osv
HIGH      npm:lodash  4.17.20  GHSA-r5fr-rjxr-66jc  4.18.0    package-lock.json  osv
```

Each row is one advisory for one installed version. `FIXED IN` is where the fix landed.

**3. Preview the fixes.** This changes nothing either.

```bash
patchbot fix --dry-run
```

```
[dry-run] npm:lodash: 4.17.20 -> 4.18.0 in package-lock.json
    clears GHSA-35jh-r3h4-6jhm, GHSA-r5fr-rjxr-66jc
```

**4. Fix, with version bumps only.** Commit or stash your own work first; patchbot refuses to run on a dirty tree. `--agent none` means no AI is involved.

```bash
patchbot fix --agent none --test-cmd "npm ci && npm test"
```

```
[committed] npm:lodash: patchbot-npm-lodash (bump)
```

You are still on your own branch. The fix is on `patchbot-npm-lodash`. Look at it with `git diff main patchbot-npm-lodash`, then merge or delete it.

**5. Open pull requests.** This needs the [GitHub CLI](https://cli.github.com), logged in with `gh auth login`.

```bash
patchbot fix --test-cmd "npm ci && npm test" --pr
```

Without `--agent none`, a bump that fails your tests goes to Claude Code. See [Choose an agent](#choose-an-agent) for the others.

> The bump updates your lockfile, not your installed packages. Start `--test-cmd` with an install (`npm ci`, `pip install -r requirements.txt`, `uv sync`), or your tests run against the old version. It runs in the directory you asked to fix, or in the current directory if you listed several.

## Everyday use

| I want to | Command |
|---|---|
| Scan another directory, or several | `patchbot scan services/api services/web` |
| Fail a build only on critical findings | `patchbot scan --fail-on critical` |
| Get machine-readable output | `patchbot scan --format json -o report.json` |
| Get SARIF for a code scanning tool | `patchbot scan --format sarif -o report.sarif` |
| Fix only the worst package | `patchbot fix --max 1` |
| Fix with Codex | `patchbot fix --agent codex` |
| Silence an advisory you have accepted | `ignore = ["GHSA-..."]` under `[report]` in `patchbot.toml` |
| See every option | `patchbot scan --help`, `patchbot fix --help` |

**Exit codes**

| Code | `patchbot scan` | `patchbot fix` |
|---|---|---|
| 0 | Nothing at or above `--fail-on` (default `high`) | Every attempted fix worked, or there was nothing to fix |
| 1 | Something at or above `--fail-on` | At least one fix or pull request failed |
| 2 | The scan could not finish, so don't trust it as clean | The run could not start |

**What each `fix` result means**

| Result | Meaning |
|---|---|
| `committed` | The fix is on a local branch |
| `pr-opened` | The fix is pushed and the pull request is open |
| `pr-failed` | The fix is on a local branch, but pushing it or opening the pull request failed |
| `failed` | Neither the bump nor the agent worked. The branch is deleted |
| `skipped` | No fixed version exists, the branch already exists, or `--max` was reached |

### How a fix is checked

For each package, worst severity first, patchbot creates a branch from the one you are on, and then:

1. **Bumps** the version to the lowest one that clears every advisory, and regenerates the lockfile with your package manager.
2. **Checks** the result. The advisories must be gone from a fresh scan, `--test-cmd` must pass, and the diff must not touch CI config, dotfiles or `node_modules`.
3. **Asks the agent** if a check failed, giving it the failure output, then runs the same checks again.
4. **Commits**, and with `--pr` pushes the branch and opens a pull request that lists the advisories and the checks.

If the checks still fail, the branch is deleted. Either way you end up back where you started.

## What it reads and what it can fix

| Ecosystem | Reads | Indirect dependencies | Automatic bump |
|---|---|---|---|
| npm | `package-lock.json`, `npm-shrinkwrap.json` | yes | yes |
| pnpm | `pnpm-lock.yaml` | yes | yes |
| Yarn 1 | `yarn.lock` | yes | direct dependencies |
| Yarn 2+ | `yarn.lock` | yes | yes |
| Python (uv) | `uv.lock` | yes | yes |
| Python (Poetry) | `poetry.lock` | yes | no, goes to the agent |
| Python (pip) | `requirements*.txt`, `pyproject.toml` | only if pinned there | `==` pins without hashes |
| Go | `go.mod` | as listed in `go.mod` | yes |
| Rust | `Cargo.lock`, or `Cargo.toml` without one | yes, with `Cargo.lock` | yes |

A bump needs the matching tool (`npm`, `uv`, `go` and so on) on your `PATH`. An indirect dependency can only move as far as the packages that depend on it allow.

Python requirements without an `==` pin are skipped, because the installed version is unknown. patchbot prints how many it skipped.

For Ruby, Java, or anything else, generate a CycloneDX SBOM with a tool such as `syft` or `cdxgen` and set `[inventory] sbom`. This works for `scan` only.

## Run it in GitHub Actions

### Scan and report to the Security tab

Save this as `.github/workflows/patchbot.yml`:

```yaml
name: patchbot
on:
  push:
    branches: [main]
  pull_request:

permissions:
  contents: read
  security-events: write

jobs:
  scan:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: PrismorSec/patchbot@v0
        with:
          fail-on: high
```

On a private repository without GitHub code scanning, add `upload-sarif: "false"`.

<img src="https://raw.githubusercontent.com/PrismorSec/patchbot/main/docs/img/code-scanning.jpg" alt="Code scanning alerts detected by patchbot" width="800">

### Open fix pull requests every week

First, allow it: **Settings → Actions → General → Allow GitHub Actions to create and approve pull requests**.

```yaml
name: patchbot fix
on:
  schedule:
    - cron: "0 6 * * 1"
  workflow_dispatch:

permissions:
  contents: write
  pull-requests: write
  security-events: write

jobs:
  fix:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: PrismorSec/patchbot@v0
        with:
          fix: "true"
          agent: none                     # version bumps only
          test-cmd: npm ci && npm test
          fail-on: none                   # report through pull requests, not a red build
```

To let an agent handle the bumps that break your tests, change `agent` and add its key:

```yaml
        with:
          fix: "true"
          agent: api                      # or claude, codex, openai, managed
          test-cmd: npm ci && npm test
        env:
          ANTHROPIC_API_KEY: ${{ secrets.ANTHROPIC_API_KEY }}
```

Run `fix` on `schedule`, `workflow_dispatch` or `push`. On `pull_request`, GitHub checks out a detached commit and `fix` will refuse to start.

GitHub does not start other workflows for pull requests opened with the default token. If your required checks don't run on patchbot's pull requests, pass a personal access token or GitHub App token as `GH_TOKEN` in `env`, and as `token` to `actions/checkout`.

<img src="https://raw.githubusercontent.com/PrismorSec/patchbot/main/docs/img/fix-pr.jpg" alt="A pull request opened by patchbot" width="800">

Every input is described in [`action.yml`](https://github.com/PrismorSec/patchbot/blob/main/action.yml).

## Configuration

patchbot needs no config file. To save your settings, put `patchbot.toml` in the directory you run it from, or pass `--config`. Command-line flags win over the file.

A good starting point:

```toml
[report]
fail_on = "high"                # critical | high | medium | low | none
ignore  = ["GHSA-xxxx-xxxx-xxxx"]   # GHSA, CVE and PYSEC ids all work

[fix]
agent    = "claude"             # claude | codex | api | openai | command | managed | none
test_cmd = "npm ci && npm test"
max_prs  = 5
# model  = "claude-opus-5-6"    # default: whatever the agent uses
```

Everything else:

```toml
[inventory]
paths = ["services/api", "services/web"]   # default: ["."]
sbom  = "sbom.cdx.json"                    # CycloneDX; scan only

# Threat feeds. OSV.dev is on unless you turn it off.
[feeds.osv]
enabled = true

[feeds.internal]                # your own advisories, as OSV-format JSON
type = "url"                    # or "file" with path = "advisories.json"
url  = "https://intel.example.com/advisories.json"

# Extra scanners. Install them yourself; a missing one is an error.
[scanners.trivy]                # also: grype, osv-scanner
enabled = true

[scanners.custom]               # any tool that prints one of these formats
type   = "command"
cmd    = "./scan.sh"
format = "sarif"                # sarif | trivy | grype | osv-scanner
```

A private feed is a JSON list of [OSV records](https://ossf.github.io/osv-schema/), or `{"vulns": [...]}`:

```json
[{
  "id": "INTERNAL-1",
  "summary": "Do not use before 2.0",
  "database_specific": {"severity": "HIGH"},
  "affected": [{
    "package": {"ecosystem": "npm", "name": "left-pad"},
    "ranges": [{"type": "SEMVER", "events": [{"introduced": "0"}, {"fixed": "2.0.0"}]}]
  }]
}]
```

`cmd` and `test_cmd` run in your shell, so only use a `patchbot.toml` you trust. SARIF carries no package versions, so findings from a `sarif` scanner are reported but not fixed.

## Choose an agent

The agent only runs when a version bump is not enough.

| `--agent` | Where it runs | What it needs |
|---|---|---|
| `none` | Nowhere: version bumps only | Nothing |
| `claude` (default) | Your machine | [Claude Code](https://claude.com/claude-code), logged in |
| `codex` | Your machine | The Codex CLI, logged in |
| `api` | Your machine, no CLI needed | `pip install "patchbot[api]"` and `ANTHROPIC_API_KEY` |
| `openai` | Your machine, no CLI needed | `pip install "patchbot[openai]"` and `OPENAI_API_KEY` |
| `command` | Your machine | Any tool that takes a prompt and edits files |
| `managed` | Anthropic's sandbox | One-time setup, below |

For your own tool, `{prompt}` is replaced with the task, already quoted:

```bash
patchbot fix --agent command --cmd "aider --yes --message {prompt}"
```

**Security.** Every agent except `managed` has a shell where patchbot runs, and its prompt includes advisory text and test output. In CI that puts it next to your secrets, so give that job only the secrets it needs. patchbot rejects changes to CI config and dotfiles, but review the pull requests before you merge them.

### Managed Agents

`managed` runs the agent in a [Claude Managed Agents](https://platform.claude.com/docs/en/managed-agents/overview) sandbox, away from your CI runner and its secrets. patchbot pushes the branch, the agent works on a clone, and patchbot re-checks the result on your side.

```bash
pip install "patchbot[api]"
export ANTHROPIC_API_KEY=...  GITHUB_TOKEN=...
patchbot managed init --github-mcp-token "$GITHUB_MCP_TOKEN"   # prints three ids
```

Put the ids in `patchbot.toml`, or in the action's `managed-*` inputs:

```toml
[fix]
agent = "managed"

[fix.managed]
agent_id       = "agent_..."
environment_id = "env_..."
vault_id       = "vlt_..."
```

[`patchbot-fix-example.yml`](https://github.com/PrismorSec/patchbot/blob/main/.github/workflows/patchbot-fix-example.yml) is a complete workflow. You can also skip CI and run on a schedule against GitHub repositories:

```bash
patchbot managed deploy \
  --repos owner/api,owner/web \
  --cron "0 6 * * *" --tz UTC \
  --agent-id agent_... --environment-id env_... --vault-id vlt_... \
  --run-now                       # also run once now, to test it
```

Manage schedules with `patchbot managed list`, `pause` and `unpause`.

## Troubleshooting

**`you have uncommitted changes or untracked files`.** patchbot switches branches and resets files, so it only starts from a clean tree. Commit, `git stash -u`, or add the files to `.gitignore`.

**`no supported lockfile or pinned manifest found`.** Nothing was checked. Generate a lockfile (`npm install --package-lock-only`, `uv lock`), or point patchbot at the right directory.

**`branch patchbot-... already exists`.** An earlier fix is waiting. Merge it, or delete the branch to try again. With `--pr`, delete it on GitHub too.

**`failed` with `still vulnerable after the change`.** Usually another package pins the old version. Update that package, or let an agent try.

**`failed` with `test_cmd ... failed`.** The last 80 lines of its output are printed below the message. Check that the command passes on your branch without any fix.

**`OSV.dev request failed`.** The scan stopped rather than report a false "clean". Try again, or set `[feeds.osv] enabled = false` if you work offline with your own feed.

**`gh pr create` failed in Actions.** Allow Actions to create pull requests, as shown [above](#open-fix-pull-requests-every-week).

## Extend it

Register your own scanner, feed or agent from a Python package. `patchbot plugins` lists what is installed.

```toml
# your_package/pyproject.toml
[project.entry-points."patchbot.scanners"]
mytool = "your_package.scanner:run"      # run(cwd: str, config: dict) -> list[Finding]

[project.entry-points."patchbot.feeds"]
myfeed = "your_package.feed"             # match(packages, config) -> list[Finding]

[project.entry-points."patchbot.agents"]
myagent = "your_package.agent"           # run(prompt, cwd, model=None, timeout=600, config=None) -> int
```

## Development

```bash
git clone https://github.com/PrismorSec/patchbot && cd patchbot
python -m venv .venv && .venv/bin/pip install -e ".[dev,api]"
.venv/bin/pytest                 # bump tests use the package managers you have, and the network
docs/screenshots.sh              # regenerate docs/img (needs charmbracelet/freeze)
```

`examples/demo-npm` has a vulnerable `lodash` on purpose. This repository's CI scans it.

[Changelog](https://github.com/PrismorSec/patchbot/blob/main/CHANGELOG.md) · MIT license
