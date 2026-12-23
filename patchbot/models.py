"""Core data types shared by every plugin seam."""
from __future__ import annotations

import re
from dataclasses import dataclass, field, replace

SEVERITY_ORDER = ["critical", "high", "medium", "low", "unknown"]

# Every scanner has its own name for the same ecosystem. Findings only merge,
# and bumps only run, if they agree.
_ECOSYSTEM_ALIASES = {
    "pnpm": "npm", "yarn": "npm", "bun": "npm", "node-pkg": "npm",
    "pypi": "pip", "python": "pip", "python-pkg": "pip", "uv": "pip", "poetry": "pip", "pipenv": "pip",
    "crates.io": "cargo", "rust-crate": "cargo", "rustbinary": "cargo",
    "golang": "go", "gomod": "go", "go-module": "go", "gobinary": "go",
    "rubygems": "gem", "bundler": "gem", "gemspec": "gem",
    "pom": "maven", "jar": "maven", "java-archive": "maven", "gradle": "maven",
}


def normalize_name(ecosystem: str, name: str) -> str:
    """PyPI treats Flask_Login, flask.login and flask-login as one package."""
    return re.sub(r"[-_.]+", "-", name).lower() if ecosystem == "pip" else name


@dataclass(frozen=True)
class Package:
    ecosystem: str  # npm, pip, cargo, go, gem, maven
    name: str
    version: str
    path: str = ""  # manifest/lockfile this came from

    def __post_init__(self):
        eco = self.ecosystem.lower()
        object.__setattr__(self, "ecosystem", _ECOSYSTEM_ALIASES.get(eco, eco))

    @property
    def key(self) -> tuple:
        return (self.ecosystem, normalize_name(self.ecosystem, self.name))


@dataclass
class Finding:
    id: str  # advisory id, e.g. GHSA-xxxx or CVE-xxxx
    package: Package
    fixed_versions: list = field(default_factory=list)
    severity: str = "unknown"
    summary: str = ""
    url: str = ""
    source: str = ""  # which feed/scanner produced this
    aliases: list = field(default_factory=list)  # other ids for the same advisory

    @property
    def ids(self) -> set:
        return {self.id, *self.aliases}


def _merge(a: Finding, b: Finding) -> Finding:
    """One advisory reported twice. GHSA records carry a reviewed severity, so
    they win; gaps are filled from the other record."""
    if b.id.startswith("GHSA-") and not a.id.startswith("GHSA-"):
        a, b = b, a
    return replace(
        a,
        fixed_versions=a.fixed_versions or b.fixed_versions,
        severity=b.severity if a.severity == "unknown" else a.severity,
        summary=a.summary or b.summary,
        url=a.url or b.url,
        aliases=sorted((a.ids | b.ids) - {a.id}),
    )


def dedupe(findings: list) -> list:
    """Merge findings that name the same advisory (by id or alias) for the
    same installed package."""
    groups: dict = {}
    for f in findings:
        kept = groups.setdefault((*f.package.key, f.package.version, f.package.path), [])
        for i, existing in enumerate(kept):
            if existing.ids & f.ids:
                kept[i] = _merge(existing, f)
                break
        else:
            kept.append(f)
    return [f for kept in groups.values() for f in kept]


def severity_rank(sev: str) -> int:
    sev = (sev or "unknown").lower()
    return SEVERITY_ORDER.index(sev) if sev in SEVERITY_ORDER else len(SEVERITY_ORDER)


def sort_findings(findings: list) -> list:
    return sorted(findings, key=lambda f: (severity_rank(f.severity), f.package.name, f.package.path, f.id))
