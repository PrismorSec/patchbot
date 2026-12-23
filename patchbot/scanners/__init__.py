from __future__ import annotations

import os
from dataclasses import replace
from typing import List

from patchbot.models import Finding, dedupe
from patchbot.registry import load_plugins
from patchbot.scanners import builtin

BUILTIN = {
    "trivy": builtin.trivy,
    "grype": builtin.grype,
    "osv-scanner": builtin.osv_scanner,
    "command": builtin.command,
}


def _relocate(finding: Finding, cwd: str) -> Finding:
    """Scanners report paths relative to the scanned directory (grype with a
    leading slash). Make them match patchbot's own, so findings merge."""
    path = finding.package.path
    for candidate in (path, os.path.join(cwd, path.lstrip("/"))):
        if path and os.path.isfile(candidate):
            candidate = os.path.normpath(candidate)
            if os.path.isabs(candidate) and not os.path.isabs(cwd):
                candidate = os.path.relpath(candidate)
            return replace(finding, package=replace(finding.package, path=candidate))
    return finding


def run_all(cwd: str, scanners_config: dict) -> List[Finding]:
    plugins = load_plugins("patchbot.scanners", BUILTIN)
    findings: List[Finding] = []
    for name, cfg in scanners_config.items():
        cfg = dict(cfg or {})
        if not cfg.pop("enabled", True):
            continue
        scanner_type = cfg.pop("type", name)
        fn = plugins.get(scanner_type)
        if fn is None:
            raise ValueError(f"unknown scanner type: {scanner_type!r} (scanner {name!r})")
        findings.extend(_relocate(f, cwd) for f in fn(cwd, cfg))
    return dedupe(findings)
