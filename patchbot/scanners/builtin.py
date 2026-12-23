"""Built-in scanner wrappers: shell out to a CLI, parse its JSON output.

Each expects its tool to already be installed (trivy, grype, osv-scanner) -
patchbot doesn't manage tool installs; the GitHub Action or the user's own
environment does. `command` is the generic BYO-scanner escape hatch: run
any command and parse its stdout with one of the known formats.
"""
from __future__ import annotations

import shutil
import subprocess
from typing import List

from patchbot.models import Finding
from patchbot.scanners import formats


def _run(cmd, **kwargs) -> str:
    """Stdout of a scanner. Most exit non-zero when they find something, so
    only a failure that also printed nothing is an error."""
    if isinstance(cmd, list) and shutil.which(cmd[0]) is None:
        raise RuntimeError(f"scanner {cmd[0]!r} is enabled in patchbot.toml but is not installed")
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=600, **kwargs)
    if result.returncode != 0 and not result.stdout.strip():
        name = cmd[0] if isinstance(cmd, list) else cmd
        raise RuntimeError(f"scanner {name!r} failed (exit {result.returncode}): {result.stderr.strip()[-2000:]}")
    return result.stdout


def trivy(cwd: str, config: dict) -> List[Finding]:
    out = _run(["trivy", "fs", "--format", "json", "--scanners", "vuln", "--quiet", cwd])
    return formats.parse_trivy(out) if out.strip() else []


def grype(cwd: str, config: dict) -> List[Finding]:
    out = _run(["grype", f"dir:{cwd}", "-o", "json"])
    return formats.parse_grype(out) if out.strip() else []


def osv_scanner(cwd: str, config: dict) -> List[Finding]:
    out = _run(["osv-scanner", "--format", "json", "-r", cwd])
    return formats.parse_osv_scanner(out) if out.strip() else []


def command(cwd: str, config: dict) -> List[Finding]:
    cmd = config.get("cmd")
    fmt = config.get("format", "sarif")
    if not cmd:
        raise ValueError("scanner type 'command' requires a 'cmd'")
    parser = formats.PARSERS.get(fmt)
    if parser is None:
        raise ValueError(f"unknown scanner output format: {fmt!r} (use one of {sorted(formats.PARSERS)})")
    out = _run(cmd, shell=True, cwd=cwd)
    return parser(out) if out.strip() else []
