"""Tier 0 of the fix loop: a deterministic version bump, no agent involved.

Most vulnerable-package fixes are exactly this: rewrite the pin, regenerate
the lockfile, done. The agent tiers in fix.py only run when this fails
(major bump breaks the build, tests fail, or the package is out of reach).

Each bumper returns (ok, detail). `detail` says why it gave up, and reaches
the user and the agent. fix.py verifies the result either way.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Tuple

from patchbot.models import normalize_name

Result = Tuple[bool, str]


def _run(cwd: Path, *cmd: str, **env: str) -> Result:
    if shutil.which(cmd[0]) is None:
        return False, f"{cmd[0]} is not installed, so the lockfile cannot be regenerated"
    try:
        result = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=600,
                                env={**os.environ, **env})
    except subprocess.TimeoutExpired:
        return False, f"`{' '.join(cmd)}` timed out"
    if result.returncode != 0:
        output = (result.stdout + result.stderr).strip()
        return False, f"`{' '.join(cmd)}` failed:\n{output[-3000:]}"
    return True, ""


def _edit_package_json(manifest: Path, name: str, version: str) -> bool:
    """Rewrite a direct dependency's range. False if it isn't one."""
    if not manifest.exists():
        return False
    text = manifest.read_text(encoding="utf-8")
    data = json.loads(text)
    found = False
    for section in ("dependencies", "devDependencies", "optionalDependencies"):
        spec = (data.get(section) or {}).get(name)
        # Leave "workspace:*", git URLs and aliases alone.
        if isinstance(spec, str) and re.match(r"^[\^~=<>v\s]*\d", spec):
            prefix = "~" if spec.startswith("~") else "" if re.match(r"^[=v]?\d+\.\d+\.\d+\S*$", spec) else "^"
            data[section][name] = prefix + version
            found = True
    if found:
        indent = re.search(r"\n([ \t]+)\S", text)
        manifest.write_text(
            json.dumps(data, indent=indent.group(1) if indent else 2, ensure_ascii=False)
            + ("\n" if text.endswith("\n") else ""), encoding="utf-8")
    return found


def _bump_npm(cwd: Path, name: str, version: str) -> Result:
    direct = _edit_package_json(cwd / "package.json", name, version)

    if (cwd / "package-lock.json").exists() or (cwd / "npm-shrinkwrap.json").exists():
        flags = ("--package-lock-only", "--ignore-scripts", "--no-audit", "--no-fund")
        if direct:
            ok, detail = _run(cwd, "npm", "install", *flags)
            if not ok:
                return ok, detail
        # Also moves copies nested under other packages, as far as their ranges allow.
        return _run(cwd, "npm", "update", name, *flags)

    if (cwd / "pnpm-lock.yaml").exists():
        if direct:
            return _run(cwd, "pnpm", "install", "--lockfile-only", "--no-frozen-lockfile", "--ignore-scripts")
        return _run(cwd, "pnpm", "update", name, "--depth", "Infinity", "--lockfile-only", "--ignore-scripts")

    if (cwd / "yarn.lock").exists():
        if "__metadata:" in (cwd / "yarn.lock").read_text(encoding="utf-8"):  # Yarn 2+
            cmd = ("install",) if direct else ("up", "-R", name)
            return _run(cwd, "yarn", *cmd, "--mode=update-lockfile", YARN_ENABLE_IMMUTABLE_INSTALLS="false")
        if direct:
            return _run(cwd, "yarn", "install", "--ignore-scripts", "--non-interactive")
        return False, f"{name} is a transitive dependency, which Yarn 1 cannot update on its own"

    return False, "no npm, pnpm or Yarn lockfile next to the package.json"


def _bump_pip(cwd: Path, name: str, version: str) -> Result:
    # Flask_Login, flask.login and flask-login are the same package.
    loose_name = r"[-_.]+".join(re.escape(part) for part in normalize_name("pip", name).split("-"))
    pin = rf"({loose_name}\s*(?:\[[^\]]*\])?\s*==\s*)[\w.+!\-]+"
    bumped = False
    for manifest in sorted(cwd.glob("requirements*.txt")):
        text = manifest.read_text(encoding="utf-8")
        new_text, count = re.subn(rf"(?im)^(\s*){pin}", rf"\g<1>\g<2>{version}", text)
        if count:
            if "--hash" in text:
                return False, f"{manifest.name} pins hashes; regenerate it with the tool that wrote it"
            manifest.write_text(new_text, encoding="utf-8")
            bumped = True
    pyproject = cwd / "pyproject.toml"
    if pyproject.exists():
        text = pyproject.read_text(encoding="utf-8")
        new_text, count = re.subn(rf"(?i)([\"']\s*){pin}", rf"\g<1>\g<2>{version}", text)
        if count:
            pyproject.write_text(new_text, encoding="utf-8")
            bumped = True
    if (cwd / "uv.lock").exists():
        return _run(cwd, "uv", "lock", "--upgrade-package", f"{name}=={version}")
    if (cwd / "poetry.lock").exists():
        return False, f"patchbot cannot regenerate poetry.lock; run `poetry update {name}`"
    return bumped, "" if bumped else f"no `{name}==` pin found in requirements*.txt or pyproject.toml"


def _bump_go(cwd: Path, name: str, version: str) -> Result:
    ok, detail = _run(cwd, "go", "get", f"{name}@v{version}")
    return _run(cwd, "go", "mod", "tidy") if ok else (ok, detail)


def _bump_cargo(cwd: Path, name: str, version: str) -> Result:
    locked = (cwd / "Cargo.lock").exists()
    update = ("cargo", "update", "-p", name, "--precise", version)
    if locked:
        # Enough whenever the manifest's range already allows the fixed version.
        ok, detail = _run(cwd, *update)
        if ok:
            return ok, detail
    manifest = cwd / "Cargo.toml"
    text = manifest.read_text(encoding="utf-8") if manifest.exists() else ""
    new_text, count = re.subn(
        rf'(?m)^(\s*{re.escape(name)}\s*=\s*(?:\{{[^}}\n]*?\bversion\s*=\s*)?"=?)[^"]*"', rf'\g<1>{version}"', text)
    if count:
        manifest.write_text(new_text, encoding="utf-8")
    elif locked:
        return False, detail
    else:
        return False, f"{name} is not a direct dependency in Cargo.toml"
    return _run(cwd, *update) if locked else (True, "")


_BUMPERS = {
    "npm": _bump_npm,
    "pip": _bump_pip,
    "go": _bump_go,
    "cargo": _bump_cargo,
}


def try_bump(cwd: str, ecosystem: str, name: str, target_version: str) -> Result:
    """Attempt the deterministic fix in the directory holding the manifest."""
    bumper = _BUMPERS.get(ecosystem)
    if bumper is None:
        return False, f"patchbot has no automatic bump for {ecosystem} packages"
    # Both come from advisory data and end up in argv and regex templates.
    if not re.match(r"^\d[\w.+!-]*$", target_version) or name.startswith("-"):
        return False, f"refusing an unexpected package name or version: {name} {target_version}"
    try:
        return bumper(Path(cwd), name, target_version)
    except (OSError, ValueError) as exc:
        return False, str(exc)
