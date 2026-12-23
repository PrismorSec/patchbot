import json

import pytest

from patchbot import inventory
from patchbot.models import Package


def _pins(path, **files):
    for name, text in files.items():
        target = path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
    return {(p.ecosystem, p.name, p.version) for p in inventory.collect([str(path)])}


def test_npm_lock_keeps_every_copy_and_workspaces(tmp_path):
    lock = {"packages": {
        "": {"name": "root"},
        "node_modules/lodash": {"version": "4.17.21"},
        "node_modules/old/node_modules/lodash": {"version": "3.10.1"},
        "packages/web/node_modules/@babel/core": {"version": "7.0.0"},
        "node_modules/web": {"link": True, "resolved": "packages/web"},
        "node_modules/alias": {"name": "real-name", "version": "1.0.0"},
    }}
    assert _pins(tmp_path, **{"package-lock.json": json.dumps(lock)}) == {
        ("npm", "lodash", "4.17.21"), ("npm", "lodash", "3.10.1"),
        ("npm", "@babel/core", "7.0.0"), ("npm", "real-name", "1.0.0")}


def test_npm_lock_v1(tmp_path):
    lock = {"lockfileVersion": 1, "dependencies": {
        "a": {"version": "1.0.0", "dependencies": {"b": {"version": "2.0.0"}}}}}
    assert _pins(tmp_path, **{"package-lock.json": json.dumps(lock)}) == {("npm", "a", "1.0.0"), ("npm", "b", "2.0.0")}


@pytest.mark.parametrize("keys", [
    ["lodash@4.17.20", "'@babel/core@7.0.0'"],            # v9
    ["/lodash@4.17.20", "/@babel/core@7.0.0(peer@1.0.0)"],  # v6
    ["/lodash/4.17.20", "/@babel/core/7.0.0_peer@1.0.0"],   # v5
])
def test_pnpm_lock_versions(tmp_path, keys):
    text = ("importers:\n\n  .:\n    dependencies:\n      other@9.9.9:\n        version: 9.9.9\n\npackages:\n\n"
            + "".join(f"  {k}:\n    resolution: {{integrity: x}}\n\n" for k in keys)
            + "snapshots:\n\n  ghost@1.0.0: {}\n")
    assert _pins(tmp_path, **{"pnpm-lock.yaml": text}) == {("npm", "lodash", "4.17.20"), ("npm", "@babel/core", "7.0.0")}


def test_yarn_v1_and_berry(tmp_path):
    v1 = '# yarn lockfile v1\n\n\n"@babel/core@^7.0.0", "@babel/core@^7.0.1":\n  version "7.0.1"\n\nlodash@^4.0.0:\n  version "4.17.20"\n'
    berry = ('__metadata:\n  version: 8\n\n"lodash@npm:^4.0.0, lodash@npm:^4.1.0":\n  version: 4.17.19\n'
             '  resolution: "lodash@npm:4.17.19"\n\n"alias@npm:real@^1.0.0":\n  version: 1.0.0\n\n'
             '"root@workspace:.":\n  version: 0.0.0-use.local\n')
    assert _pins(tmp_path, **{"a/yarn.lock": v1, "b/yarn.lock": berry}) == {
        ("npm", "@babel/core", "7.0.1"), ("npm", "lodash", "4.17.20"),
        ("npm", "lodash", "4.17.19"), ("npm", "real", "1.0.0")}


def test_requirements(tmp_path, capsys):
    text = ("# comment\n-r other.txt\nFlask==2.0.0\nuvicorn[standard]==0.1.0 ; python_version > '3'\n"
            "hashed==1.0 \\\n    --hash=sha256:abc\nloose>=2\nwild==1.*\n")
    assert _pins(tmp_path, **{"requirements_dev.txt": text}) == {
        ("pip", "Flask", "2.0.0"), ("pip", "uvicorn", "0.1.0"), ("pip", "hashed", "1.0")}
    assert "skipped 2 requirement(s)" in capsys.readouterr().err


def test_pyproject_inline_list_and_extras(tmp_path):
    text = '[project]\nname="x"\ndependencies = ["flask==2.0.0"]\n[project.optional-dependencies]\ndev = ["pytest==7.0.0"]\n'
    assert _pins(tmp_path, **{"pyproject.toml": text}) == {("pip", "flask", "2.0.0"), ("pip", "pytest", "7.0.0")}


def test_uv_lock_wins_over_pyproject_and_skips_the_project(tmp_path):
    lock = ('version = 1\n[[package]]\nname = "x"\nversion = "0.1.0"\nsource = { virtual = "." }\n'
            '[[package]]\nname = "flask"\nversion = "2.0.1"\nsource = { registry = "https://pypi.org/simple" }\n')
    assert _pins(tmp_path, **{"uv.lock": lock, "pyproject.toml": '[project]\ndependencies=["flask==2.0.0"]\n'}) == {
        ("pip", "flask", "2.0.1")}


def test_go_mod_reads_only_requires(tmp_path):
    text = ("module example.com/me\n\ngo 1.21\n\nrequire github.com/one/a v1.0.0\n\nrequire (\n"
            "\tgithub.com/two/b v2.0.0+incompatible // indirect\n)\n\nreplace github.com/two/b => github.com/fork/b v9.0.0\n"
            "exclude (\n\tgithub.com/three/c v3.0.0\n)\n")
    assert _pins(tmp_path, **{"go.mod": text}) == {
        ("go", "github.com/one/a", "1.0.0"), ("go", "github.com/two/b", "2.0.0+incompatible")}


def test_cargo_lock_wins_and_skips_local_crates(tmp_path):
    lock = ('[[package]]\nname = "mine"\nversion = "0.1.0"\n\n[[package]]\nname = "time"\nversion = "0.1.43"\n'
            'source = "registry+https://github.com/rust-lang/crates.io-index"\n')
    toml = '[dependencies]\ntime = "0.1"\n'
    assert _pins(tmp_path, **{"Cargo.lock": lock, "member/Cargo.toml": toml}) == {("cargo", "time", "0.1.43")}


def test_cargo_toml_without_lock(tmp_path):
    toml = '[dependencies]\ntime = "0.1.43"\nserde = { version = "=1.0.0", features = ["x"] }\nlocal = { path = "../l" }\n'
    assert _pins(tmp_path, **{"Cargo.toml": toml}) == {("cargo", "time", "0.1.43"), ("cargo", "serde", "1.0.0")}


def test_unreadable_lockfile_is_an_error_not_a_clean_scan(tmp_path):
    (tmp_path / "package-lock.json").write_text("<<<<<<< HEAD\n{}")
    with pytest.raises(RuntimeError, match="could not read .*package-lock.json"):
        inventory.collect([str(tmp_path)])


def test_missing_directory_is_an_error(tmp_path):
    with pytest.raises(RuntimeError, match="not a directory"):
        inventory.collect([str(tmp_path / "nope")])


def test_cyclonedx_names_match_osv(tmp_path):
    sbom = tmp_path / "sbom.json"
    sbom.write_text(json.dumps({"components": [{"purl": p} for p in (
        "pkg:npm/%40babel/core@7.0.0", "pkg:golang/github.com/gin-gonic/gin@v1.6.0?type=module",
        "pkg:maven/org.apache.logging.log4j/log4j-core@2.14.0", "pkg:pypi/flask@2.0.0")]}))
    (tmp_path / "empty").mkdir()
    assert {(p.ecosystem, p.name, p.version) for p in inventory.collect([str(tmp_path / "empty")], str(sbom))} == {
        ("npm", "@babel/core", "7.0.0"), ("go", "github.com/gin-gonic/gin", "1.6.0"),
        ("maven", "org.apache.logging.log4j:log4j-core", "2.14.0"), ("pip", "flask", "2.0.0")}


def test_ecosystem_names_from_other_scanners_agree():
    assert Package("gomod", "a", "1").ecosystem == Package("go-module", "a", "1").ecosystem == "go"
    assert Package("PyPI", "Flask_Login", "1").key == Package("python", "flask-login", "1").key
