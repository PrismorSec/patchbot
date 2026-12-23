"""Manifest and lockfile parsers: stdlib only, one Package per installed copy.

A file that exists but can't be read raises. Skipping it would report a
clean scan for a project nobody looked at.
"""
from __future__ import annotations

import json
import os
import re
import sys
import tomllib
from fnmatch import fnmatch
from pathlib import Path
from typing import Iterator, List, Tuple

from patchbot.models import Package

_SKIP_DIR_NAMES = frozenset({
    ".git", ".hg", ".svn",
    "node_modules", "bower_components", "vendor",
    ".venv", "venv", "__pycache__", ".mypy_cache", ".pytest_cache", ".tox",
    ".next", ".nuxt", ".cache", ".terraform",
    "dist", "build",
    ".claude", ".codex", ".cursor",
})

Pins = Iterator[Tuple[str, str]]


def _iter_files(workspace: Path, *patterns: str) -> Iterator[Path]:
    for dirpath, dirnames, filenames in os.walk(workspace, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIR_NAMES)
        for name in sorted(filenames):
            if any(fnmatch(name, pattern) for pattern in patterns):
                yield Path(dirpath) / name


def _npm_lock(text: str) -> Pins:
    data = json.loads(text)
    if data.get("packages"):  # lockfile v2/v3
        for path, meta in data["packages"].items():
            if "node_modules/" in path and meta.get("version"):
                # an aliased install records its real name in "name"
                yield meta.get("name") or path.rsplit("node_modules/", 1)[-1], meta["version"]
        return

    def walk(deps):  # lockfile v1 nests dependencies
        for name, meta in (deps or {}).items():
            if re.match(r"\d", meta.get("version", "")):
                yield name, meta["version"]
            yield from walk(meta.get("dependencies"))
    yield from walk(data.get("dependencies"))


# Keys under `packages:`  v9 `lodash@4.17.20`, v6 `/lodash@4.17.20(peer@1.0.0)`, v5 `/lodash/4.17.20_peer@1`
_PNPM_KEY_RE = re.compile(r"""^  ['"]?/?((?:@[^/@\s]+/)?[^@/\s'"]+)[@/](\d[^\s('":_]*)""")


def _pnpm_lock(text: str) -> Pins:
    in_packages = False
    for line in text.splitlines():
        if line and not line[0].isspace():
            in_packages = line.startswith("packages:")
        elif in_packages and (match := _PNPM_KEY_RE.match(line)):
            yield match.group(1), match.group(2)


# v1 `lodash@^4.17.0, lodash@^4.17.20:`  Berry `"lodash@npm:^4.17.20":`
_YARN_HEADER_RE = re.compile(r'^"?((?:@[^/@\s]+/)?[^@\s"]+)@(?:npm:((?:@[^/@\s]+/)?[A-Za-z][^@\s"]*)@)?')
_YARN_VERSION_RE = re.compile(r'^\s+version:?\s+"?([^"\s]+)"?\s*$')


def _yarn_lock(text: str) -> Pins:
    current = None
    for line in text.splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        if not line[0].isspace():
            header = _YARN_HEADER_RE.match(line)
            current = (header.group(2) or header.group(1)) if header else None
        elif current and (match := _YARN_VERSION_RE.match(line)):
            if match.group(1) != "0.0.0-use.local":  # Berry workspace member
                yield current, match.group(1)
            current = None


def _toml_lock(text: str) -> Pins:
    """uv.lock and poetry.lock share the same [[package]] table."""
    for pkg in tomllib.loads(text).get("package", []):
        source = pkg.get("source")
        if isinstance(source, dict) and source.keys() & {"virtual", "editable", "directory"}:
            continue  # the project itself
        if pkg.get("name") and pkg.get("version"):
            yield pkg["name"], pkg["version"]


def _cargo_lock(text: str) -> Pins:
    for pkg in tomllib.loads(text).get("package", []):
        if str(pkg.get("source", "")).startswith(("registry+", "sparse+")):  # not a local crate
            yield pkg["name"], pkg["version"]


_PIN_RE = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9_.-]*)\s*(?:\[[^\]]*\])?\s*={2,3}\s*(\d[^\s;,#\\*]*)(\*?)")


def _requirements(lines: List[str], path: Path) -> Pins:
    unpinned = 0
    for line in lines:
        if not line.strip() or line.lstrip().startswith(("#", "-")):
            continue
        match = _PIN_RE.match(line)
        if match and not match.group(3):
            yield match.group(1), match.group(2)
        else:
            unpinned += 1
    if unpinned:
        print(f"patchbot: {path}: skipped {unpinned} requirement(s) not pinned with ==", file=sys.stderr)


def _requirements_txt(text: str, path: Path) -> Pins:
    # `pip-compile --generate-hashes` continues lines with a backslash
    yield from _requirements(text.replace("\\\n", " ").splitlines(), path)


def _pyproject(text: str, path: Path) -> Pins:
    project = tomllib.loads(text).get("project", {})
    lines = list(project.get("dependencies", []))
    for extra in project.get("optional-dependencies", {}).values():
        lines.extend(extra)
    yield from _requirements(lines, path)


def _go_mod(text: str) -> Pins:
    for match in re.finditer(r"(?m)^\s*(?:require\s+)?([\w.~-]+\.[\w.~/-]+)\s+v(\d\S*)", _go_requires(text)):
        yield match.group(1), match.group(2)


def _go_requires(text: str) -> str:
    """Only require directives: `replace`, `exclude` and `retract` also list versions."""
    text = re.sub(r"//.*", "", text)
    blocks = re.findall(r"(?ms)^require\s*\((.*?)^\s*\)", text)
    return "\n".join(blocks + re.findall(r"(?m)^require\s+[^(\s].*$", text))


def _cargo_toml(text: str) -> Pins:
    data = tomllib.loads(text)
    tables = [data, data.get("workspace", {}), *data.get("target", {}).values()]
    for table in tables:
        for section in ("dependencies", "dev-dependencies", "build-dependencies"):
            for name, spec in table.get(section, {}).items():
                version = spec.get("version") if isinstance(spec, dict) else spec
                match = re.match(r"^[=^~\s]*(\d[\w.+-]*)$", version or "")
                if match:
                    yield (spec.get("package", name) if isinstance(spec, dict) else name), match.group(1)


_LOCKS = {
    "package-lock.json": ("npm", _npm_lock),
    "npm-shrinkwrap.json": ("npm", _npm_lock),
    "pnpm-lock.yaml": ("npm", _pnpm_lock),
    "yarn.lock": ("npm", _yarn_lock),
    "uv.lock": ("pip", _toml_lock),
    "poetry.lock": ("pip", _toml_lock),
    "Cargo.lock": ("cargo", _cargo_lock),
    "go.mod": ("go", _go_mod),
}


def collect(workspace: Path) -> List[Package]:
    """Walk `workspace` and return every Package with a known version."""
    packages: List[Package] = []
    locked = {"uv.lock": set(), "poetry.lock": set(), "Cargo.lock": set()}

    def read(path: Path, ecosystem: str, parse) -> None:
        try:
            pins = list(parse(path.read_text(encoding="utf-8-sig")))
        except (OSError, ValueError, AttributeError, TypeError) as exc:
            raise RuntimeError(f"could not read {path}: {exc}") from exc
        packages.extend(Package(ecosystem, name, version, str(path)) for name, version in dict.fromkeys(pins))

    for path in _iter_files(workspace, *_LOCKS):
        read(path, *_LOCKS[path.name])
        if path.name in locked:
            locked[path.name].add(path.parent)

    def has_lock(path: Path, *names: str) -> bool:
        return any(parent in locked[name] for name in names for parent in path.parents)

    # Manifests only fill in where no lockfile says what is really installed.
    for path in _iter_files(workspace, "requirements*.txt"):
        read(path, "pip", lambda text, path=path: _requirements_txt(text, path))
    for path in _iter_files(workspace, "pyproject.toml"):
        if not has_lock(path, "uv.lock", "poetry.lock"):
            read(path, "pip", lambda text, path=path: _pyproject(text, path))
    for path in _iter_files(workspace, "Cargo.toml"):
        if not has_lock(path, "Cargo.lock"):
            read(path, "cargo", _cargo_toml)
    return packages
