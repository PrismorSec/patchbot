import urllib.error

import pytest

from patchbot.feeds import osv
from patchbot.models import Finding, Package, dedupe


def _vuln(vid, name="lodash", fixed="4.17.21", **extra):
    return {"id": vid, "affected": [{"package": {"ecosystem": "npm", "name": name},
            "ranges": [{"type": "SEMVER", "events": [{"introduced": "0"}, {"fixed": fixed}]}]}], **extra}


def _serve(monkeypatch, batches, vulns):
    batches = iter(batches)
    monkeypatch.setattr(osv, "_request", lambda url, body=None, timeout=0:
                        next(batches) if body else vulns[url.rsplit("/", 1)[1]])


def test_follows_pages_and_drops_withdrawn(monkeypatch):
    _serve(monkeypatch,
           [{"results": [{"vulns": [{"id": "A"}, {"id": "W"}], "next_page_token": "t"}]}, {"results": [{"vulns": [{"id": "B"}]}]}],
           {"A": _vuln("A"), "B": _vuln("B"), "W": _vuln("W", withdrawn="2024-01-01")})
    assert [f.id for f in osv.match([Package("npm", "lodash", "4.17.20")], {})] == ["A", "B"]


def test_only_this_packages_fixes_count(monkeypatch):
    vuln = _vuln("A")
    vuln["affected"] += _vuln("A", name="lodash-es", fixed="9.9.9")["affected"]
    _serve(monkeypatch, [{"results": [{"vulns": [{"id": "A"}]}]}], {"A": vuln})
    assert osv.match([Package("npm", "lodash", "4.17.20")], {})[0].fixed_versions == ["4.17.21"]


def test_more_than_200_advisories_are_all_reported(monkeypatch):
    ids = [f"A{i}" for i in range(250)]
    _serve(monkeypatch, [{"results": [{"vulns": [{"id": i} for i in ids]}]}], {i: _vuln(i) for i in ids})
    assert len(osv.match([Package("npm", "lodash", "4.17.20")], {})) == 250


def test_unreachable_osv_is_an_error(monkeypatch):
    calls = []

    def down(*args, **kwargs):
        calls.append(1)
        raise urllib.error.URLError("no route to host")
    monkeypatch.setattr(osv.urllib.request, "urlopen", down)
    monkeypatch.setattr(osv.time, "sleep", lambda s: None)
    with pytest.raises(RuntimeError, match="scan is incomplete"):
        osv.match([Package("npm", "lodash", "4.17.20")], {})
    assert len(calls) == 3


@pytest.mark.parametrize("vuln,expected", [
    ({"id": "MAL-1"}, "critical"),
    ({"database_specific": {"severity": "MODERATE"}}, "medium"),
    ({"severity": [{"score": "CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:H/A:H"}]}, "critical"),
    ({"severity": [{"score": "CVSS:3.1/AV:N/AC:H/PR:H/UI:N/S:U/C:L/I:N/A:N"}]}, "low"),
    ({"severity": [{"score": "CVSS:4.0/AV:N/AC:L/AT:N/PR:N/UI:N/VC:H/VI:N/VA:N/SC:N/SI:N/SA:N"}]}, "high"),
])
def test_severity(vuln, expected):
    assert osv.classify_severity(vuln) == expected


def test_same_advisory_under_two_ids_merges_and_ghsa_wins():
    pkg = Package("pip", "flask", "2.0.0", "requirements.txt")
    merged = dedupe([
        Finding("PYSEC-1", pkg, severity="medium", aliases=["CVE-1", "GHSA-1"], fixed_versions=["2.0.1"]),
        Finding("GHSA-1", pkg, severity="high", aliases=["CVE-1"]),
        Finding("CVE-1", pkg, severity="unknown"),
        Finding("CVE-2", pkg),
    ])
    assert [(f.id, f.severity, f.fixed_versions) for f in merged] == [("GHSA-1", "high", ["2.0.1"]), ("CVE-2", "unknown", [])]
    assert merged[0].aliases == ["CVE-1", "PYSEC-1"]
