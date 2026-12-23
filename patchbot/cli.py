from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

from patchbot import __version__, inventory, feeds, scanners, report, fix
from patchbot.config import Config, FAIL_ON
from patchbot.models import dedupe
from patchbot.registry import load_plugins

EXAMPLES = """\
examples:
  patchbot scan                          scan this directory
  patchbot scan --format json -o out.json
  patchbot fix --dry-run                 show what would change, change nothing
  patchbot fix --agent none              version bumps only, no AI, local branches
  patchbot fix --test-cmd "npm ci && npm test" --pr
                                         test each fix, then open pull requests

docs: https://github.com/PrismorSec/patchbot
"""


def _load_config(args) -> Config:
    cfg = Config.load(args.config)
    if args.paths:
        cfg.paths = args.paths
    return cfg


def _collect_findings(cfg: Config, quiet: bool = False) -> list:
    packages = inventory.collect(cfg.paths, cfg.sbom)
    if not quiet:
        files = {pkg.path for pkg in packages}
        print(f"patchbot: checking {len(packages)} package(s) from {len(files)} file(s)", file=sys.stderr)
        if not packages:
            print("patchbot: warning: no supported lockfile or pinned manifest found in "
                  f"{', '.join(cfg.paths)}, so this is not a clean bill of health", file=sys.stderr)
    findings = feeds.match_all(packages, cfg.feeds)
    for path in cfg.paths:
        findings.extend(scanners.run_all(path, cfg.scanners))
    ignored = set(cfg.ignore)
    return [f for f in dedupe(findings) if not f.ids & ignored]


def cmd_scan(args) -> int:
    cfg = _load_config(args)
    findings = _collect_findings(cfg)
    output = report.FORMATS[args.format](findings)
    if args.output:
        Path(args.output).write_text(output, encoding="utf-8")
    else:
        print(output)
    return report.exit_code(findings, args.fail_on or cfg.fail_on)


def cmd_fix(args) -> int:
    cfg = _load_config(args)
    if cfg.sbom:
        # Nothing here can regenerate it, so it would report every fix as failed.
        print("patchbot: `fix` reads your manifests and lockfiles and ignores the SBOM", file=sys.stderr)
        cfg.sbom = None

    findings = _collect_findings(cfg)
    if not findings:
        print("No vulnerabilities found; nothing to fix.")
        return 0

    agent_config = dict(cfg.agent_config)
    if args.cmd:
        agent_config["cmd"] = args.cmd

    results = fix.run(
        # The agent and test_cmd run here. With several paths, no single one is right.
        findings, cfg.paths[0] if len(cfg.paths) == 1 else ".",
        agent_name=args.agent or cfg.agent,
        max_prs=args.max if args.max is not None else cfg.max_prs,
        open_pr=args.pr,
        scan=lambda: _collect_findings(cfg, quiet=True),
        test_cmd=args.test_cmd or cfg.test_cmd,
        dry_run=args.dry_run,
        model=args.model or cfg.model,
        agent_config=agent_config,
    )
    for r in results:
        print(f"[{r['status']}] {r['package']}: {r['detail']}")
    if args.dry_run:
        print("\nNothing was changed. Run again without --dry-run to apply.")
    return 1 if any(r["status"] in fix.FAILED for r in results) else 0


def cmd_plugins(args) -> int:
    from patchbot.feeds import BUILTIN as feed_builtins
    from patchbot.scanners import BUILTIN as scanner_builtins
    from patchbot.agents import BUILTIN as agent_builtins
    print("feeds:   ", ", ".join(sorted(load_plugins("patchbot.feeds", feed_builtins))))
    print("scanners:", ", ".join(sorted(load_plugins("patchbot.scanners", scanner_builtins))))
    print("agents:  ", ", ".join(sorted(load_plugins("patchbot.agents", agent_builtins))))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="patchbot", description="Find vulnerable dependencies and open the pull requests that fix them.",
        epilog=EXAMPLES, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--version", action="version", version=f"patchbot {__version__}")
    sub = parser.add_subparsers(dest="command")

    scan = sub.add_parser(
        "scan", help="report vulnerable packages",
        description="Report vulnerable packages. Exits 0 if nothing meets --fail-on, "
                    "1 if something does, 2 if the scan could not finish.")
    scan.add_argument("paths", nargs="*", help="directories to scan (default: the config's paths, or .)")
    scan.add_argument("--config", help="path to a config file (default: ./patchbot.toml if there is one)")
    scan.add_argument("--format", choices=sorted(report.FORMATS), default="table")
    scan.add_argument("-o", "--output", help="write the report to a file instead of stdout")
    scan.add_argument("--fail-on", choices=FAIL_ON, help="lowest severity that makes the exit code 1 (default: high)")
    scan.set_defaults(func=cmd_scan)

    fix_p = sub.add_parser(
        "fix", help="fix vulnerable packages, one branch each",
        description="Fix vulnerable packages, one branch each. Tries a version bump first and calls the "
                    "agent only if that is not enough. Needs a clean git tree, and leaves you on the branch "
                    "you started from. Exits 1 if a fix failed, 2 if the run could not start.")
    fix_p.add_argument("paths", nargs="*", help="directories to fix (default: the config's paths, or .)")
    fix_p.add_argument("--config", help="path to a config file (default: ./patchbot.toml if there is one)")
    fix_p.add_argument("--dry-run", action="store_true", help="show what would change, change nothing")
    fix_p.add_argument("--pr", action="store_true", help="push each branch and open a pull request (needs gh)")
    fix_p.add_argument("--test-cmd", help="command that must pass before a fix is committed")
    fix_p.add_argument("--max", type=int, help="how many packages to fix in this run, worst first (default: 5)")
    fix_p.add_argument("--agent", help="claude (default) | codex | api | openai | command | managed | none, or a plugin")
    fix_p.add_argument("--model", help="model ID for the agent")
    fix_p.add_argument("--cmd", help="command for --agent command, e.g. 'aider --yes --message {prompt}'")
    fix_p.set_defaults(func=cmd_fix)

    plugins = sub.add_parser("plugins", help="list registered feeds, scanners, and agents")
    plugins.set_defaults(func=cmd_plugins)

    from patchbot import managed_setup
    managed_setup.add_subparser(sub)

    return parser


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.command:
        parser.print_help()
        return 0
    try:
        return args.func(args)
    except (RuntimeError, ValueError, OSError, ImportError, subprocess.TimeoutExpired) as exc:
        print(f"patchbot: error: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
