import pytest

from patchbot.versions import parse_version, version_lt, version_gte, in_range, fixed_versions_for


@pytest.mark.parametrize("ordered", [
    ["1.2.3", "1.2.4", "1.10.0"],
    ["2.0.0-alpha.1", "2.0.0-rc.2", "2.0.0-rc.10", "2.0.0"],
    ["2.0.0.dev1", "2.0.0rc1", "2.0.0", "2.0.0.post1"],
    ["0.0.0-20210921155107-089bfa567519", "0.0.0-20211209124913-491a49abca63"],  # Go pseudo-versions
])
def test_ordering(ordered):
    for a, b in zip(ordered, ordered[1:]):
        assert version_lt(a, b), (a, b)
        assert not version_lt(b, a), (a, b)


@pytest.mark.parametrize("a,b", [("1.0", "1.0.0"), ("v1.2.3", "1.2.3"), ("5.3.0.RELEASE", "5.3.0"), ("1.0+build", "1.0")])
def test_equal(a, b):
    assert parse_version(a) == parse_version(b)


@pytest.mark.parametrize("odd", ["", None, "latest", "*", "1..2", "deadbeef"])
def test_unusual_versions_never_crash(odd):
    assert version_gte("1.0", odd) in (True, False)


def _affected(*events, kind="SEMVER"):
    return {"ranges": [{"type": kind, "events": list(events)}]}


def test_in_range_exact_versions():
    affected = {"versions": ["4.17.19", "4.17.20"]}
    assert in_range("4.17.20", affected)
    assert not in_range("4.17.21", affected)


def test_in_range_basic():
    assert in_range("4.17.20", _affected({"introduced": "0"}, {"fixed": "4.17.21"}))
    assert not in_range("4.17.21", _affected({"introduced": "0"}, {"fixed": "4.17.21"}))
    assert in_range("5.0.0", _affected({"introduced": "1.0.0"}))
    assert not in_range("0.9.0", _affected({"introduced": "1.0.0"}))


def test_in_range_several_release_lines():
    affected = _affected({"introduced": "0"}, {"fixed": "1.5.0"}, {"introduced": "2.0.0"}, {"fixed": "2.3.0"})
    assert [in_range(v, affected) for v in ("1.0.0", "1.5.0", "1.9.0", "2.0.0", "2.2.9", "2.3.0")] == [
        True, False, False, True, True, False]


def test_in_range_last_affected():
    affected = _affected({"introduced": "0"}, {"last_affected": "2.0.0"})
    assert in_range("2.0.0", affected)
    assert not in_range("2.0.1", affected)


def test_fixed_versions_are_newer_and_in_version_order():
    affected = {"ranges": [{"events": [{"introduced": "0"}, {"fixed": "4.10.0"}, {"fixed": "4.9.0"}, {"fixed": "1.0"}]}]}
    assert fixed_versions_for("4.2.0", affected) == ["4.9.0", "4.10.0"]
    assert fixed_versions_for("5.0.0", affected) == []


def test_git_ranges_hold_commits_not_versions():
    affected = _affected({"introduced": "0"}, {"fixed": "9f0c1d2e3b4a5968"}, kind="GIT")
    assert fixed_versions_for("1.0.0", affected) == []
    assert not in_range("1.0.0", affected)
