"""Minimal, dependency-free version comparison for OSV range matching.

Not a full semver/PEP 440 implementation: enough to order the versions
real-world ecosystems publish, including pre-releases, Python post-releases
and Go pseudo-versions. An unusual version never crashes a scan.
"""
from __future__ import annotations

import re

_RELEASE_RE = re.compile(r"^\D*?(\d+(?:\.\d+)*)(.*)$", re.DOTALL)
_FINAL_SUFFIXES = {"", "final", "release", "ga"}


def parse_version(v: str) -> tuple:
    """Sortable key: (release numbers, stage, suffix).

    Trailing zeros are dropped so 1.2 == 1.2.0. Stage is -1 for a
    pre-release, 0 for a final release, 1 for a Python post-release.
    """
    match = _RELEASE_RE.match((v or "").strip())
    if not match:
        return ((), 0, ())
    release = [int(n) for n in match.group(1).split(".")]
    while release and release[-1] == 0:
        release.pop()
    suffix = match.group(2).split("+", 1)[0].strip(".-_").lower()
    if suffix in _FINAL_SUFFIXES:
        return (tuple(release), 0, ())
    # Numbers sort before words, as in semver; the tag keeps them comparable.
    parts = tuple((0, int(t), "") if t.isdigit() else (1, 0, t)
                  for t in re.findall(r"\d+|[a-z]+", suffix))
    return (tuple(release), 1 if suffix.startswith("post") else -1, parts)


def version_lt(a: str, b: str) -> bool:
    return parse_version(a) < parse_version(b)


def version_gte(a: str, b: str) -> bool:
    return parse_version(a) >= parse_version(b)


def in_range(version: str, affected: dict) -> bool:
    """Does `version` fall inside an OSV `affected[]` entry?

    Checks the explicit `versions` list first, then replays each range's
    events in version order, so a range with several introduced/fixed pairs
    (one per release line) is handled. A range with no "fixed" is open-ended.
    """
    if version in (affected.get("versions") or []):
        return True

    for rng in affected.get("ranges") or []:
        if rng.get("type") == "GIT":
            continue  # events are commit hashes, not versions
        events = [(kind, at) for event in rng.get("events") or [] for kind, at in event.items()]
        vulnerable = not any(kind == "introduced" for kind, _ in events)
        order = {"fixed": 0, "introduced": 1, "last_affected": 2}
        for kind, at in sorted((e for e in events if e[0] in order),
                               key=lambda e: (e[1] != "0", parse_version(e[1]), order[e[0]])):
            if kind == "introduced" and (at == "0" or version_gte(version, at)):
                vulnerable = True
            elif kind == "fixed" and version_gte(version, at):
                vulnerable = False
            elif kind == "last_affected" and version_lt(at, version):
                vulnerable = False
        if vulnerable:
            return True
    return False


def fixed_versions_for(version: str, affected: dict) -> list:
    """Fixed versions newer than `version`, lowest first."""
    out = {
        event["fixed"]
        for rng in affected.get("ranges") or [] if rng.get("type") != "GIT"
        for event in rng.get("events") or []
        if event.get("fixed") and version_lt(version, event["fixed"])
    }
    return sorted(out, key=parse_version)
