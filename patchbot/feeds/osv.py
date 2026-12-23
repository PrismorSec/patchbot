"""OSV.dev feed: the default, always-on threat feed.

Batch-query adapted from prismor's supplychain/scoring/osv_lookup.py:
querybatch returns id+modified only, so full details (severity, summary,
fixed versions) are fetched once per distinct vuln ID rather than once
per package. An unreachable API raises: a scan that could not finish must
not look like a clean one.
"""
from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List, Optional

from patchbot import __version__
from patchbot.models import Finding, Package, normalize_name
from patchbot.versions import fixed_versions_for, parse_version

OSV_BATCH_URL = "https://api.osv.dev/v1/querybatch"
OSV_VULN_URL_TEMPLATE = "https://api.osv.dev/v1/vulns/{id}"
_ATTEMPTS = 3

_ECOSYSTEM_MAP = {
    "npm": "npm", "pnpm": "npm", "yarn": "npm", "bun": "npm",
    "pip": "PyPI", "uv": "PyPI",
    "cargo": "crates.io",
    "go": "Go",
    "gem": "RubyGems",
    "maven": "Maven",
}


def _request(url: str, body: Optional[Dict[str, Any]] = None, timeout: int = 20) -> Dict[str, Any]:
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8") if body is not None else None,
        headers={"Content-Type": "application/json", "Accept": "application/json",
                 "User-Agent": f"patchbot/{__version__}"},
    )
    for attempt in range(1, _ATTEMPTS + 1):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except (OSError, ValueError) as exc:
            client_error = isinstance(exc, urllib.error.HTTPError) and exc.code < 500 and exc.code != 429
            if client_error or attempt == _ATTEMPTS:
                raise RuntimeError(f"OSV.dev request failed, so the scan is incomplete: {exc} ({url})") from exc
            time.sleep(attempt)
    raise AssertionError("unreachable")


def classify_severity(vuln: Dict[str, Any]) -> str:
    if vuln.get("id", "").startswith("MAL-"):
        return "critical"
    db = vuln.get("database_specific") or {}
    text = str(db.get("severity") or "").lower()
    text = {"moderate": "medium"}.get(text, text)  # GitHub's word for medium
    if text in ("critical", "high", "medium", "low"):
        return text
    for sev in vuln.get("severity") or []:
        vector = str(sev.get("score") or "")
        if "CVSS" not in vector:
            continue
        # C/I/A in CVSS 3, VC/VI/VA in CVSS 4. Not AC:H or PR:H, which lower the score.
        n_high_impact = len(re.findall(r"/V?[CIA]:H", vector))
        network = "AV:N" in vector
        if network and n_high_impact >= 3:
            return "critical"
        if network and n_high_impact >= 1:
            return "high"
        if n_high_impact >= 1:
            return "medium"
        return "low"
    return "medium"


def summary_of(vuln: Dict[str, Any]) -> str:
    summary = (vuln.get("summary") or "").strip()
    if not summary:
        details = (vuln.get("details") or "").strip().splitlines()
        summary = details[0] if details else ""
    return summary


def url_for(vuln: Dict[str, Any]) -> str:
    for ref in vuln.get("references") or []:
        if ref.get("type") == "ADVISORY":
            return ref.get("url", "")
    return f"https://osv.dev/vulnerability/{vuln.get('id', '')}"


def finding_from(vuln: Dict[str, Any], pkg: Package, source: str) -> Finding:
    """One OSV record + the installed package it affects -> Finding."""
    fixed = set()
    for affected in vuln.get("affected") or []:
        target = affected.get("package") or {}
        # One advisory can cover several packages; only this one's fixes count.
        if Package(target.get("ecosystem", ""), target.get("name", ""), "").key == pkg.key:
            fixed.update(fixed_versions_for(pkg.version, affected))
    return Finding(
        id=vuln.get("id", "UNKNOWN"),
        package=pkg,
        fixed_versions=sorted(fixed, key=parse_version),
        severity=classify_severity(vuln),
        summary=summary_of(vuln),
        url=url_for(vuln),
        source=source,
        aliases=list(vuln.get("aliases") or []),
    )


def match(packages: List[Package], config: dict) -> List[Finding]:
    """Query OSV for every package and return Findings with fixed_versions."""
    by_query: Dict[tuple, List[Package]] = {}
    for pkg in packages:
        ecosystem = _ECOSYSTEM_MAP.get(pkg.ecosystem)
        if ecosystem:
            query = (normalize_name(pkg.ecosystem, pkg.name), ecosystem, pkg.version)
            by_query.setdefault(query, []).append(pkg)

    ids: Dict[tuple, List[str]] = {}
    pending = [(query, None) for query in by_query]
    while pending:
        chunk, pending = pending[:100], pending[100:]
        queries = [
            {"package": {"name": n, "ecosystem": e}, "version": v, **({"page_token": token} if token else {})}
            for (n, e, v), token in chunk
        ]
        results = _request(OSV_BATCH_URL, {"queries": queries}).get("results") or []
        if len(results) != len(chunk):
            raise RuntimeError("OSV.dev returned a partial answer, so the scan is incomplete")
        for (query, _token), result in zip(chunk, results):
            result = result or {}
            ids.setdefault(query, []).extend(v["id"] for v in result.get("vulns") or [])
            if result.get("next_page_token"):
                pending.append((query, result["next_page_token"]))

    distinct = sorted({vid for found in ids.values() for vid in found})
    with ThreadPoolExecutor(max_workers=10) as pool:
        details = dict(zip(distinct, pool.map(
            lambda vid: _request(OSV_VULN_URL_TEMPLATE.format(id=vid)), distinct)))

    return [
        finding_from(details[vid], pkg, "osv")
        for query, found in ids.items()
        for vid in found if not details[vid].get("withdrawn")
        for pkg in by_query[query]
    ]
