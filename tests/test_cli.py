import json
from pathlib import Path

import pytest

from patchbot import __version__, cli
from patchbot.config import Config
from patchbot.scanners import run_all

FEED = Path(__file__).parent / "fixtures" / "feed.json"
LOCK = json.dumps({"packages": {"node_modules/lodash": {"version": "4.17.20"}}})


@pytest.fixture
def project(tmp_path, monkeypatch):
    """Offline: OSV.dev off, one private feed on."""
    (tmp_path / "web").mkdir()
    (tmp_path / "web/package-lock.json").write_text(LOCK)
    (tmp_path / "patchbot.toml").write_text(
        f'[inventory]\npaths = ["web"]\n[feeds.osv]\nenabled = false\n[feeds.internal]\ntype = "file"\npath = "{FEED}"\n'
        '[report]\nfail_on = "medium"\n')
    monkeypatch.chdir(tmp_path)
    return tmp_path


def _append(text):
    path = Path("patchbot.toml")
    path.write_text(path.read_text() + text)


def test_scan_uses_the_configs_paths(project, capsys):
    assert cli.main(["scan"]) == 1
    out = capsys.readouterr()
    assert "GHSA-test-lodash" in out.out and "web/package-lock.json" in out.out
    assert "checking 1 package(s) from 1 file(s)" in out.err


def test_fail_on_and_ignore(project, capsys):
    assert cli.main(["scan", "--fail-on", "high"]) == 0
    _append('ignore = ["GHSA-test-lodash"]\n')
    assert cli.main(["scan"]) == 0
    assert "No vulnerabilities found" in capsys.readouterr().out


def test_sarif_points_at_the_real_file(project):
    cli.main(["scan", "--format", "sarif", "-o", "out.sarif"])
    result = json.loads(Path("out.sarif").read_text())["runs"][0]["results"][0]
    assert result["locations"][0]["physicalLocation"]["artifactLocation"]["uri"] == "web/package-lock.json"


def test_nothing_to_scan_is_called_out(project, capsys):
    (project / "empty").mkdir()
    assert cli.main(["scan", "empty"]) == 0
    assert "not a clean bill of health" in capsys.readouterr().err


@pytest.mark.parametrize("args,config,message", [
    (["scan", "--config", "nope.toml"], None, "config file not found"),
    (["scan", "nope"], None, "not a directory"),
    (["scan"], "[report\n", "not valid TOML"),
    (["scan"], '[report]\nfail_on = "hgih"\n', "fail_on must be one of"),
    (["scan"], '[feeds.osv]\nenabled=false\n[feeds.mine]\ntype="url"\n', "needs a 'url' or a 'path'"),
    (["scan"], '[feeds.osv]\nenabled=false\n[scanners.x]\ntype="command"\ncmd="echo broken >&2; exit 4"\n', "exit 4"),
    (["fix", "--agent", "nope"], None, "unknown agent"),
])
def test_errors_exit_2_without_a_traceback(project, capsys, args, config, message):
    if config:
        Path("patchbot.toml").write_text(config)
    assert cli.main(args) == 2
    err = capsys.readouterr().err
    assert "patchbot: error:" in err and message in err


def test_enabled_scanner_that_is_missing_is_an_error(monkeypatch, tmp_path):
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(RuntimeError, match="not installed"):
        run_all(str(tmp_path), {"trivy": {"enabled": True}})


def test_osv_stays_on_next_to_a_private_feed(tmp_path):
    (tmp_path / "c.toml").write_text('[feeds.internal]\ntype="file"\npath="x"\n')
    assert set(Config.load(str(tmp_path / "c.toml")).feeds) == {"osv", "internal"}


def test_scanner_and_feed_findings_merge(project):
    """The scanner reports a path relative to the scanned directory: still one row."""
    trivy = {"Results": [{"Type": "npm", "Target": "package-lock.json", "Vulnerabilities": [
        {"VulnerabilityID": "GHSA-test-lodash", "PkgName": "lodash", "InstalledVersion": "4.17.20", "Severity": "HIGH"}]}]}
    (project / "trivy.json").write_text(json.dumps(trivy))
    _append('[scanners.x]\ntype="command"\ncmd="cat ../trivy.json"\nformat="trivy"\n')
    cli.main(["scan", "--format", "json", "-o", "out.json"])
    assert len(json.loads(Path("out.json").read_text())) == 1


def test_help_and_version(capsys):
    assert cli.main([]) == 0
    assert "examples:" in capsys.readouterr().out
    with pytest.raises(SystemExit) as exc:
        cli.main(["--version"])
    assert exc.value.code == 0 and __version__ in capsys.readouterr().out
