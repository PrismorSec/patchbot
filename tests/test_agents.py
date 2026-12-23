import sys

import pytest

from patchbot.agents import claude, codex, command


def test_command_agent_substitutes_prompt_and_model(tmp_path):
    out = tmp_path / "out.txt"
    cfg = {"cmd": f"{sys.executable} -c \"import os,sys; open(sys.argv[1],'w').write(os.environ['PATCHBOT_PROMPT']+'|'+sys.argv[2])\" {out} {{model}}"}
    rc = command.run("fix the thing", str(tmp_path), model="some-model", config=cfg)
    assert rc == 0
    assert out.read_text() == "fix the thing|some-model"


def test_command_agent_requires_cmd_config(tmp_path):
    with pytest.raises(RuntimeError):
        command.run("prompt", str(tmp_path), config={})


@pytest.mark.parametrize("template", [
    "printf %s {prompt} > out", "printf %s '{prompt}' > out",
    'printf %s "{prompt}" > out', 'printf %s "say: {prompt}" > out',
])
def test_prompt_text_never_runs_as_shell(tmp_path, template):
    prompt = """it's "$(touch marker)" `touch marker`; touch marker {model}"""
    assert command.run(prompt, str(tmp_path), config={"cmd": template}) == 0
    assert not (tmp_path / "marker").exists()
    assert "it's" in (tmp_path / "out").read_text()


@pytest.mark.parametrize("agent", [claude, codex])
def test_cli_agents_do_not_wait_on_stdin(tmp_path, monkeypatch, agent):
    script = tmp_path / agent.__name__.rsplit(".", 1)[1]
    script.write_text("#!/bin/sh\ncat > /dev/null\n")  # both CLIs read stdin to the end
    script.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:/usr/bin:/bin")
    assert agent.run("prompt", str(tmp_path), timeout=5) == 0
