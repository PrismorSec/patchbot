"""Bring-your-own-agent: run any command that can edit files given a prompt.

Configure with `[fix] agent = "command"` and a `cmd` template, e.g.:

    [fix]
    agent = "command"
    cmd = "aider --yes --message {prompt}"

`{prompt}` and `{model}` become references to the PATCHBOT_PROMPT and
PATCHBOT_MODEL environment variables, already quoted. Advisory text comes from
outside the repository, so it is never pasted into the shell command itself.
"""
from __future__ import annotations

import os
import re
import subprocess
from typing import Optional


def run(prompt: str, cwd: str, model: Optional[str] = None, timeout: int = 600,
        config: Optional[dict] = None) -> int:
    cmd_template = (config or {}).get("cmd")
    if not cmd_template:
        raise RuntimeError("agent 'command' requires [fix] cmd = \"...\" in patchbot.toml")
    cmd = re.sub(r"""(['"]?)\{(prompt|model)\}\1""",
                 lambda m: f'"$PATCHBOT_{m.group(2).upper()}"', cmd_template)
    env = dict(os.environ, PATCHBOT_PROMPT=prompt, PATCHBOT_MODEL=model or "")
    result = subprocess.run(cmd, shell=True, cwd=cwd, env=env, stdin=subprocess.DEVNULL, timeout=timeout)
    return result.returncode
