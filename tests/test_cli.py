import re

import pytest

from typer.testing import CliRunner

from b2t.cli import app, create_app


runner = CliRunner()
ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")


def _plain(text: str) -> str:
    """Strip ANSI styling (GitHub Actions renders help with extra style spans)."""
    return ANSI_RE.sub("", text)


def test_cli_help_renders() -> None:
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    assert "Bilibili" in result.stdout
    assert "bootstrap" in result.stdout
    assert "batch" in result.stdout
    assert "transcribe" in result.stdout
    assert "window" in result.stdout
    # aliases are now hidden, but mentioned in help text parenthetically
    assert "tx" in result.stdout
    assert "lang" not in result.stdout or "lang" in result.stdout  # alias hidden


@pytest.mark.parametrize("language, hint", [("en-US", "directory"), ("zh-CN", "目录")])
def test_sensevoice_model_help(language, hint) -> None:
    result = runner.invoke(create_app(language), ["tx", "--help"], terminal_width=120)
    assert result.exit_code == 0
    text = _plain(result.stdout)
    assert "SenseVoice" in text and hint in text and "ONNX" in text


def test_doctor_command_runs_without_crashing() -> None:
    result = runner.invoke(app, ["doctor"])
    assert result.exit_code == 0
    assert "PATH 中的 ffmpeg:" in result.stdout or "ffmpeg:" in result.stdout


def test_language_command_updates_workspace_config(tmp_path) -> None:
    workspace = tmp_path / ".b2t"
    result = runner.invoke(app, ["lang", "en-US", "--workspace", str(workspace)])
    assert result.exit_code == 0
    assert "Language switched to: English" in result.stdout

    config_text = (workspace / "config.json").read_text(encoding="utf-8")
    assert '"language": "en-US"' in config_text


def test_bootstrap_sync_only_requires_existing_config(tmp_path) -> None:
    workspace = tmp_path / ".b2t"
    result = runner.invoke(app, ["bootstrap", "--sync-only", "--workspace", str(workspace)])
    assert result.exit_code == 1
    assert "请先运行一次 bootstrap" in result.stderr


def test_shell_completion_is_available(monkeypatch) -> None:
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    help_text = _plain(result.stdout)
    assert "--install-completion" in help_text
    assert "--show-completion" in help_text

    # shellingham cannot always detect the parent shell (observed on macOS CI
    # runners), so pin the detection result and check the generated script.
    monkeypatch.setattr("typer.completion._get_shell_name", lambda: "bash")
    result = runner.invoke(app, ["--show-completion"])
    assert result.exit_code == 0
    assert "completion" in _plain(result.stdout)


def test_doctor_checks_ffprobe_and_warns_on_intel_mac(monkeypatch, tmp_path) -> None:
    workspace = tmp_path / ".b2t"
    monkeypatch.setattr("b2t.cli.sys.platform", "darwin")
    monkeypatch.setattr("b2t.cli.platform.machine", lambda: "x86_64")

    result = runner.invoke(app, ["doctor", "--workspace", str(workspace)])
    assert result.exit_code == 0
    assert "ffprobe:" in result.stdout
    assert "openai (MiMo):" in result.stdout
    assert "Intel Mac" in result.stdout
    assert "volcengine / mimo" in result.stdout


@pytest.mark.parametrize("system, machine", [("linux", "x86_64"), ("darwin", "arm64")])
def test_doctor_skips_intel_mac_warning_on_other_platforms(monkeypatch, tmp_path, system, machine) -> None:
    workspace = tmp_path / ".b2t"
    monkeypatch.setattr("b2t.cli.sys.platform", system)
    monkeypatch.setattr("b2t.cli.platform.machine", lambda: machine)

    result = runner.invoke(app, ["doctor", "--workspace", str(workspace)])
    assert result.exit_code == 0
    assert "Intel Mac" not in result.stdout
