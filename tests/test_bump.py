import json
import shutil
import subprocess

import pytest

from patchbot import bump, inventory
from patchbot.versions import version_gte


def needs(tool):
    # Being on PATH isn't enough: a corepack shim can be there and broken.
    works = shutil.which(tool) and subprocess.run(
        [tool, "version" if tool == "go" else "--version"], capture_output=True).returncode == 0
    return pytest.mark.skipif(not works, reason=f"no working {tool}")


def _versions(path, name):
    return [p.version for p in inventory.collect([str(path)]) if p.name == name]


def _package_json(path, **sections):
    (path / "package.json").write_text(json.dumps({"name": "demo", "version": "1.0.0", **sections}, indent=2) + "\n")


@needs("npm")
def test_npm_direct(tmp_path):
    _package_json(tmp_path, scripts={"lodash": "echo keep me"}, dependencies={"lodash": "^4.17.20"})
    (tmp_path / "package-lock.json").write_text(json.dumps({
        "name": "demo", "version": "1.0.0", "lockfileVersion": 3, "packages": {
            "": {"name": "demo", "version": "1.0.0", "dependencies": {"lodash": "^4.17.20"}},
            "node_modules/lodash": {"version": "4.17.20"}}}))
    assert bump.try_bump(str(tmp_path), "npm", "lodash", "4.17.21") == (True, "")
    manifest = json.loads((tmp_path / "package.json").read_text())
    assert manifest["dependencies"]["lodash"] == "^4.17.21"
    assert manifest["scripts"]["lodash"] == "echo keep me"
    assert all(version_gte(v, "4.17.21") for v in _versions(tmp_path, "lodash"))


@needs("npm")
def test_npm_transitive(tmp_path):
    # mkdirp 0.5.5 allows any minimist ^1.2.5, so the lockfile alone can move.
    _package_json(tmp_path, dependencies={"mkdirp": "0.5.5"})
    (tmp_path / "package-lock.json").write_text(json.dumps({
        "name": "demo", "version": "1.0.0", "lockfileVersion": 3, "packages": {
            "": {"name": "demo", "version": "1.0.0", "dependencies": {"mkdirp": "0.5.5"}},
            "node_modules/mkdirp": {"version": "0.5.5", "dependencies": {"minimist": "^1.2.5"}},
            "node_modules/minimist": {"version": "1.2.5"}}}))
    before = (tmp_path / "package.json").read_text()
    assert bump.try_bump(str(tmp_path), "npm", "minimist", "1.2.6") == (True, "")
    assert all(version_gte(v, "1.2.6") for v in _versions(tmp_path, "minimist"))
    assert (tmp_path / "package.json").read_text() == before


@needs("pnpm")
@pytest.mark.parametrize("name,target", [("lodash", "4.17.21"), ("minimist", "1.2.6")])
def test_pnpm_direct_and_transitive(tmp_path, name, target):
    _package_json(tmp_path, dependencies={"lodash": "4.17.20", "mkdirp": "0.5.5"},
                  pnpm={"overrides": {"minimist": "1.2.5"}})
    (tmp_path / "pnpm-workspace.yaml").write_text("overrides:\n  minimist: 1.2.5\n")
    ok, detail = bump._run(tmp_path, "pnpm", "install", "--lockfile-only", "--no-frozen-lockfile")
    assert ok, detail
    assert _versions(tmp_path, "minimist") == ["1.2.5"]
    # Drop the override that forced the old copy; the lockfile still holds it.
    _package_json(tmp_path, dependencies={"lodash": "4.17.20", "mkdirp": "0.5.5"})
    (tmp_path / "pnpm-workspace.yaml").unlink()
    assert bump.try_bump(str(tmp_path), "npm", name, target) == (True, "")
    assert all(version_gte(v, target) for v in _versions(tmp_path, name))


@needs("yarn")
def test_yarn_direct(tmp_path):
    _package_json(tmp_path, dependencies={"lodash": "4.17.20"})
    ok, detail = bump._run(tmp_path, "yarn", "install", "--ignore-scripts")
    assert ok, detail
    assert _versions(tmp_path, "lodash") == ["4.17.20"]
    assert bump.try_bump(str(tmp_path), "npm", "lodash", "4.17.21") == (True, "")
    assert _versions(tmp_path, "lodash") == ["4.17.21"]


@pytest.mark.parametrize("spec,expected", [
    ("^4.0.0", "^5.0.0"), ("~4.0.0", "~5.0.0"), ("4.0.0", "5.0.0"), (">=4 <5", "^5.0.0"),
    ("workspace:*", None), ("npm:other@4.0.0", None), ("github:a/b", None),
])
def test_package_json_ranges(tmp_path, spec, expected):
    _package_json(tmp_path, dependencies={"x": spec})
    assert bump._edit_package_json(tmp_path / "package.json", "x", "5.0.0") is (expected is not None)
    assert json.loads((tmp_path / "package.json").read_text())["dependencies"]["x"] == (expected or spec)


def test_package_json_keeps_its_formatting(tmp_path):
    text = '{\n\t"name": "é",\n\t"dependencies": {\n\t\t"x": "^1.0.0"\n\t}\n}\n'
    (tmp_path / "package.json").write_text(text, encoding="utf-8")
    bump._edit_package_json(tmp_path / "package.json", "x", "1.0.1")
    assert (tmp_path / "package.json").read_text(encoding="utf-8") == text.replace("^1.0.0", "^1.0.1")


def test_pip_requirements_and_pyproject(tmp_path):
    (tmp_path / "requirements.txt").write_text("Flask_Login[x]==0.5.0  # why\nflask==2.0.0\nflask-login-extra==0.5.0\n")
    (tmp_path / "pyproject.toml").write_text('[project]\ndependencies = ["flask.login==0.5.0", "flask==2.0.0"]\n')
    assert bump.try_bump(str(tmp_path), "pip", "flask-login", "0.6.0") == (True, "")
    assert (tmp_path / "requirements.txt").read_text() == (
        "Flask_Login[x]==0.6.0  # why\nflask==2.0.0\nflask-login-extra==0.5.0\n")
    assert (tmp_path / "pyproject.toml").read_text() == '[project]\ndependencies = ["flask.login==0.6.0", "flask==2.0.0"]\n'


def test_pip_declines_hash_pinned_files(tmp_path):
    text = "flask==2.0.0 \\\n    --hash=sha256:abc\n"
    (tmp_path / "requirements.txt").write_text(text)
    ok, detail = bump.try_bump(str(tmp_path), "pip", "flask", "2.0.3")
    assert not ok and "hashes" in detail
    assert (tmp_path / "requirements.txt").read_text() == text


@needs("uv")
def test_uv_lock(tmp_path):
    pyproject = '[project]\nname = "demo"\nversion = "0.1.0"\nrequires-python = ">=3.11"\ndependencies = ["idna=={}"]\n'
    (tmp_path / "pyproject.toml").write_text(pyproject.format("3.6"))
    assert bump._run(tmp_path, "uv", "lock") == (True, "")
    assert bump.try_bump(str(tmp_path), "pip", "idna", "3.7") == (True, "")
    assert _versions(tmp_path, "idna") == ["3.7"]


@needs("go")
def test_go(tmp_path):
    (tmp_path / "go.mod").write_text("module example.com/demo\n\ngo 1.21\n\nrequire golang.org/x/text v0.3.7\n")
    (tmp_path / "main.go").write_text('package main\n\nimport "golang.org/x/text/language"\n\nfunc main() { _ = language.English }\n')
    assert bump.try_bump(str(tmp_path), "go", "golang.org/x/text", "0.3.8") == (True, "")
    assert _versions(tmp_path, "golang.org/x/text") == ["0.3.8"]


def _cargo_toml(path, spec):
    (path / "src").mkdir(exist_ok=True)
    (path / "src/lib.rs").write_text("")
    (path / "Cargo.toml").write_text(
        f'[package]\nname = "demo"\nversion = "0.1.0"\nedition = "2021"\n\n[dependencies]\nsmallvec = {spec}\n')


@needs("cargo")
@pytest.mark.parametrize("spec,expected", [
    ('"=1.6.0"', '"=1.6.1"'),                                      # exact pin: moved, and stays exact
    ('{ version = "=1.6.0", default-features = false }', '{ version = "=1.6.1", default-features = false }'),
    ('"1.6.0"', '"1.6.0"'),                                        # range allows it: lockfile only
])
def test_cargo(tmp_path, spec, expected):
    _cargo_toml(tmp_path, '"=1.6.0"')
    assert bump._run(tmp_path, "cargo", "generate-lockfile") == (True, "")
    _cargo_toml(tmp_path, spec)
    assert bump.try_bump(str(tmp_path), "cargo", "smallvec", "1.6.1") == (True, "")
    assert _versions(tmp_path, "smallvec") == ["1.6.1"]
    assert f"smallvec = {expected}\n" in (tmp_path / "Cargo.toml").read_text()


@pytest.mark.parametrize("spec,expected", [
    ('"1.6.0"', '"1.6.1"'), ('{ version = "=1.6.0", features = ["x"] }', '{ version = "=1.6.1", features = ["x"] }')])
def test_cargo_without_a_lockfile(tmp_path, spec, expected):
    _cargo_toml(tmp_path, spec)
    assert bump.try_bump(str(tmp_path), "cargo", "smallvec", "1.6.1") == (True, "")
    assert f"smallvec = {expected}\n" in (tmp_path / "Cargo.toml").read_text()
    assert bump.try_bump(str(tmp_path), "cargo", "other", "1.0.0")[0] is False


def test_unsupported_ecosystem_says_so(tmp_path):
    ok, detail = bump.try_bump(str(tmp_path), "maven", "org.example", "1.0.0")
    assert not ok and "maven" in detail


@pytest.mark.parametrize("name,version", [("x", "--upload-pack=evil"), ("--global", "1.0.0"), ("x", r"\g<0>")])
def test_hostile_advisory_values_are_refused(tmp_path, name, version):
    (tmp_path / "requirements.txt").write_text("x==0.1\n")
    ok, detail = bump.try_bump(str(tmp_path), "pip", name, version)
    assert not ok and "refusing" in detail
