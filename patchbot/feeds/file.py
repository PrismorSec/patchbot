"""Bring-your-own threat feed: an OSV-schema JSON file or URL.

Accepts either a bare list of OSV vuln records or `{"vulns": [...]}`
(OSV's own bulk export shape), so a user's private feed needs no custom
parser: just OSV-format JSON.
"""
from __future__ import annotations

import json
import urllib.request
from pathlib import Path
from typing import List

from patchbot.models import Finding, Package
from patchbot.versions import in_range
from patchbot.feeds.osv import finding_from


def _load(source: str) -> list:
    if source.startswith("http://") or source.startswith("https://"):
        with urllib.request.urlopen(source, timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    else:
        data = json.loads(Path(source).read_text(encoding="utf-8"))
    return data.get("vulns", data) if isinstance(data, dict) else data


def match(packages: List[Package], config: dict) -> List[Finding]:
    name = config.get("name", "file")
    source = config.get("url") or config.get("path")
    if not source:
        raise ValueError(f"feed {name!r} needs a 'url' or a 'path'")

    by_key: dict = {}
    for pkg in packages:
        by_key.setdefault(pkg.key, []).append(pkg)

    findings: List[Finding] = []
    for vuln in _load(source):
        if vuln.get("withdrawn"):
            continue
        for affected in vuln.get("affected") or []:
            target = affected.get("package") or {}
            key = Package(target.get("ecosystem", ""), target.get("name", ""), "").key
            findings.extend(finding_from(vuln, pkg, name)
                            for pkg in by_key.get(key, []) if in_range(pkg.version, affected))
    return findings
