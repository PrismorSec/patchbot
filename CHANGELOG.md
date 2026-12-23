# Changelog

## 0.4.0

Two kinds of bug drove this release: `fix` could lose your work, and `scan` could say "clean" when it had not looked.

### Changed behaviour

- `patchbot fix` refuses to start with uncommitted changes, untracked files or a detached HEAD. It used to reset them away or commit them.
- `patchbot fix` returns to the branch you started on, and every fix branch starts there. Before, the second fix was stacked on the first.
- A package whose fix branch already exists is skipped. Before, a second run could commit to your main branch.
- `scan` exits 2 when it could not finish: OSV.dev unreachable, unreadable lockfile, or an enabled scanner that is missing or failing. These used to pass as clean.
- OSV.dev stays on when you add another feed. Set `[feeds.osv] enabled = false` to turn it off.
- `patchbot fix` ignores the SBOM, because it cannot regenerate one.
- A fix may not touch dotfiles, CI config or `node_modules`, even if the agent committed the change itself. New dotfiles left lying around by a tool are dropped from the fix.

### Added

- Inventory from `uv.lock`, `poetry.lock`, `Cargo.lock` and npm lockfile v1.
- Automatic bumps for transitive npm, pnpm and Yarn 2+ dependencies, for `uv.lock`, and in subdirectories.
- Pull request bodies with an advisory table and the checks that ran.
- `patchbot --version`, usage examples in `--help`, and errors as one line in place of a traceback.
- `test-cmd` input for the GitHub Action.

### Fixed

- `--agent codex` works with current Codex CLIs, which dropped `--full-auto`. Agents no longer hang waiting for input.
- Every installed copy of an npm package is checked, not just one per name. Workspace installs are included.
- pnpm and Yarn 2+ lockfiles are read without PyYAML. The `yaml` extra still installs, and is empty.
- Scans with more than 200 advisories, and paged OSV.dev answers, are no longer cut short.
- "Fixed in" lists only versions of the package itself, never commit hashes, and in version order. Pre-releases sort before releases.
- GitHub's "moderate" severity is read as medium.
- The same advisory reported under GHSA, CVE and PYSEC ids is one finding. `ignore` accepts any of them.
- Trivy, Grype and osv-scanner findings use the same ecosystem names as patchbot, so they merge and can be bumped.
- SARIF results point at the real lockfile.
- `[inventory] paths` in the config is honoured.
- A failing `test_cmd` shows its output. Failed commits, pushes and `gh` calls are reported.
- The npm bump edits only the dependency sections of `package.json`.
- `--agent command` no longer lets advisory text run as shell code.
- The GitHub Action sets a git identity and token for `fix`, and keeps its SARIF report out of pull requests.

## 0.3.0

- OpenAI Agents API backend.
