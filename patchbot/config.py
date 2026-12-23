"""patchbot.toml loader. CLI flags always win over file config."""
from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

FAIL_ON = ("critical", "high", "medium", "low", "none")


@dataclass
class Config:
    paths: List[str] = field(default_factory=lambda: ["."])
    sbom: Optional[str] = None
    feeds: Dict[str, dict] = field(default_factory=lambda: {"osv": {"enabled": True}})
    scanners: Dict[str, dict] = field(default_factory=dict)
    fail_on: str = "high"
    ignore: List[str] = field(default_factory=list)
    agent: str = "claude"
    max_prs: int = 5
    test_cmd: Optional[str] = None
    model: Optional[str] = None
    agent_config: Dict[str, str] = field(default_factory=dict)

    @classmethod
    def load(cls, path: Optional[str]) -> "Config":
        cfg = cls()
        toml_path = Path(path) if path else Path("patchbot.toml")
        if not toml_path.exists():
            if path:
                raise RuntimeError(f"config file not found: {path}")
            return cfg
        try:
            data = tomllib.loads(toml_path.read_text(encoding="utf-8"))
        except tomllib.TOMLDecodeError as exc:
            raise RuntimeError(f"{toml_path} is not valid TOML: {exc}") from exc
        inventory = data.get("inventory", {})
        if "paths" in inventory:
            cfg.paths = inventory["paths"]
        if "sbom" in inventory:
            cfg.sbom = inventory["sbom"]
        if "feeds" in data:
            cfg.feeds |= data["feeds"]  # OSV.dev stays on unless disabled
        if "scanners" in data:
            cfg.scanners = data["scanners"]
        report = data.get("report", {})
        cfg.fail_on = report.get("fail_on", cfg.fail_on)
        if cfg.fail_on not in FAIL_ON:
            raise RuntimeError(f"{toml_path}: fail_on must be one of {', '.join(FAIL_ON)}, not {cfg.fail_on!r}")
        cfg.ignore = report.get("ignore", cfg.ignore)
        fix = data.get("fix", {})
        cfg.agent = fix.get("agent", cfg.agent)
        cfg.max_prs = fix.get("max_prs", cfg.max_prs)
        cfg.test_cmd = fix.get("test_cmd", cfg.test_cmd)
        cfg.model = fix.get("model", cfg.model)
        if "cmd" in fix:
            cfg.agent_config["cmd"] = fix["cmd"]
        managed = fix.get("managed", {})
        for key in ("agent_id", "environment_id", "vault_id"):
            if key in managed:
                cfg.agent_config[key] = managed[key]
        return cfg
