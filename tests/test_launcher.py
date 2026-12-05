"""双击启动器（tools/launcher.py 和几个 cmd 文件）。"""
from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

LAUNCHER = Path("tools") / "launcher.py"
CMD_FILES = ["启动ATI.cmd", "运行测试.cmd", "检查模型.cmd", "配置密钥.cmd", "模型配置.cmd", "打包.cmd"]

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="启动器只用于 Windows")


def run_launcher(project_root: Path, *args: str, **env: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(project_root / LAUNCHER), *args],
        cwd=project_root.parent,  # 故意不在项目目录中运行：双击时的工作目录不可靠
        env=dict(os.environ, QT_QPA_PLATFORM="offscreen", PYTHONUTF8="1", **env),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )


def wait_for_log(home: Path, text: str, timeout: float = 20.0) -> str:
    """启动器只看程序开头 2 秒有没有出错就返回，程序还在继续启动、写日志。等日志里出现 text（最多 timeout 秒）。"""
    log_file = home / "data" / "logs" / "ati.log"
    deadline = time.monotonic() + timeout
    while True:
        log_text = log_file.read_text(encoding="utf-8") if log_file.exists() else ""
        if text in log_text or time.monotonic() > deadline:
            return log_text
        time.sleep(0.2)


@pytest.mark.parametrize("name", CMD_FILES)
def test_cmd_files_are_ascii_with_crlf(project_root: Path, name: str):
    """cmd 文件必须是纯 ASCII + CRLF，否则 cmd.exe 可能读坏内容或找不到 goto 标签。"""
    data = (project_root / name).read_bytes()

    assert data.isascii(), "cmd 文件中出现了非 ASCII 字符"
    assert b"\n" in data
    assert data.count(b"\r\n") == data.count(b"\n"), "存在不带 CR 的换行"


def test_start_succeeds_when_program_runs(project_root: Path, temp_home: Path):
    result = run_launcher(project_root, "start", "--smoke-test", ATI_HOME=str(temp_home))

    assert result.returncode == 0, result.stdout + result.stderr
    assert "正在启动 ATI" in result.stdout
    assert "[出错]" not in result.stdout


def test_start_reports_failure_with_reason(project_root: Path, tmp_path: Path):
    """程序启动失败时，启动器必须给出提示，而不是悄无声息地结束。"""
    result = run_launcher(project_root, "start", ATI_HOME=str(tmp_path))  # 空目录，没有配置文件

    assert result.returncode == 1
    assert "[出错] 程序没有成功启动（退出码 2）" in result.stdout
    assert "配置加载失败：找不到配置文件" in result.stdout  # 直接显示日志里的原因


def test_unknown_command(project_root: Path):
    result = run_launcher(project_root, "dance")
    assert result.returncode == 2


def test_no_dev_panel_cmd(project_root: Path):
    """用户不要单独的开发者面板入口了（已经合并进「设置」窗口）；开发者模式只留命令行参数。"""
    assert not (project_root / "开发者面板.cmd").exists()


def test_start_with_dev_panel(project_root: Path, temp_home: Path):
    result = run_launcher(project_root, "start", "--dev-panel", "--smoke-test", ATI_HOME=str(temp_home))

    assert result.returncode == 0, result.stdout + result.stderr
    assert "[出错]" not in result.stdout
    assert "「动作测试」页已加入「设置」窗口" in wait_for_log(temp_home, "「动作测试」页已加入「设置」窗口")


# ---- 检查模型 / 配置密钥 ----


@pytest.mark.parametrize(("name", "command"), [("检查模型.cmd", "check-model"), ("配置密钥.cmd", "edit-env"), ("打包.cmd", "build")])
def test_model_cmd_files_call_the_right_command(project_root: Path, name: str, command: str):
    text = (project_root / name).read_text(encoding="ascii")
    lines = [line for line in text.splitlines() if "launcher.py" in line and not line.startswith("rem")]
    assert len(lines) == 3 and all(line.endswith(f"launcher.py {command}") for line in lines)


def test_check_model_with_the_mock_backend(project_root: Path, temp_home: Path):
    result = run_launcher(project_root, "check-model", ATI_HOME=str(temp_home))

    assert result.returncode == 0, result.stdout + result.stderr
    assert "模型后端：mock" in result.stdout and "这个后端可以使用" in result.stdout


def test_check_model_failure_points_to_the_log(project_root: Path, temp_home: Path):
    result = run_launcher(project_root, "check-model", "--provider", "online", ATI_HOME=str(temp_home))

    assert result.returncode == 5
    assert "[失败]" in result.stdout and "没有找到密钥" in result.stdout
    assert "详细记录在日志里" in result.stdout


@pytest.fixture
def launcher_module(project_root: Path, tmp_path: Path, monkeypatch):
    """把启动器当作模块载入，并把它的项目目录换成临时目录、把「打开记事本」换成记录。"""
    import importlib.util

    spec = importlib.util.spec_from_file_location("ati_launcher_under_test", project_root / LAUNCHER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    opened: list[list[str]] = []
    monkeypatch.setattr(module, "ROOT", tmp_path)
    monkeypatch.setattr(module, "HOME", tmp_path)
    monkeypatch.setattr(module.subprocess, "Popen", lambda command, *args, **kwargs: opened.append(command))
    module.opened = opened
    return module


def test_edit_env_creates_the_file_from_the_example(launcher_module, project_root: Path, tmp_path: Path, capsys):
    example = (project_root / ".env.example").read_text(encoding="utf-8")
    (tmp_path / ".env.example").write_text(example, encoding="utf-8")

    assert launcher_module.main(["edit-env"]) == 0

    assert (tmp_path / ".env").read_text(encoding="utf-8") == example
    assert launcher_module.opened == [["notepad.exe", str(tmp_path / ".env")]]
    assert "不会进入版本库" in capsys.readouterr().out


def test_edit_env_never_overwrites_an_existing_file(launcher_module, tmp_path: Path):
    filled = "ATI_API_KEY=[测试] 用户已经填好的内容"
    (tmp_path / ".env.example").write_text("ATI_API_KEY=", encoding="utf-8")
    (tmp_path / ".env").write_text(filled, encoding="utf-8")

    assert launcher_module.main(["edit-env"]) == 0

    assert (tmp_path / ".env").read_text(encoding="utf-8") == filled
    assert len(launcher_module.opened) == 1


def test_example_env_file_contains_no_key(project_root: Path):
    """.env.example 会进入版本库：等号后面必须是空的。"""
    for line in (project_root / ".env.example").read_text(encoding="utf-8").splitlines():
        if line.strip() and not line.lstrip().startswith("#"):
            name, _, value = line.partition("=")
            assert value.strip() == "", f"{name} 后面不应该有内容"


def test_env_file_is_ignored_by_git(project_root: Path):
    ignored = (project_root / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert ".env" in ignored and "!.env.example" in ignored


def test_edit_env_adds_newly_supported_services_without_touching_existing_lines(launcher_module, tmp_path: Path, capsys):
    filled = "# 我的备注\nATI_API_KEY=[测试] 用户已经填好的内容"
    (tmp_path / ".env.example").write_text("# 样板\nANTHROPIC_API_KEY=\nATI_API_KEY=\nDEEPSEEK_API_KEY=\n", encoding="utf-8")
    (tmp_path / ".env").write_text(filled, encoding="utf-8")

    assert launcher_module.main(["edit-env"]) == 0

    text = (tmp_path / ".env").read_text(encoding="utf-8")
    assert text.startswith(filled + "\n")  # 原来的内容一个字都没有动
    assert text.count("ATI_API_KEY=") == 1
    assert "ANTHROPIC_API_KEY=\n" in text and "DEEPSEEK_API_KEY=\n" in text
    assert "ANTHROPIC_API_KEY、DEEPSEEK_API_KEY" in capsys.readouterr().out

    # 再运行一次：不会重复添加
    assert launcher_module.main(["edit-env"]) == 0
    assert (tmp_path / ".env").read_text(encoding="utf-8") == text


def test_missing_components_are_detected(project_root: Path, monkeypatch):
    """已经装好环境的电脑更新程序之后，启动器要能发现少了新增的组件。"""
    import importlib.util

    # 这里要真的启动虚拟环境里的 Python 去检查，所以不使用把「启动进程」换成记录的那个夹具
    spec = importlib.util.spec_from_file_location("ati_launcher_real", project_root / LAUNCHER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    assert module.missing_modules() == []  # 当前环境是齐全的

    monkeypatch.setattr(module, "REQUIRED_MODULES", ("pydantic", "ati_no_such_module"))
    assert module.missing_modules() == ["ati_no_such_module"]


def test_required_components_match_the_declared_dependencies(launcher_module, project_root: Path):
    import tomllib

    declared = tomllib.loads((project_root / "pyproject.toml").read_text(encoding="utf-8"))["project"]["dependencies"]

    assert len(declared) == len(launcher_module.REQUIRED_MODULES)
    assert any(item.startswith("anthropic") for item in declared)
    assert "anthropic" in launcher_module.REQUIRED_MODULES


def test_missing_component_is_installed_before_starting(launcher_module, monkeypatch, capsys):
    commands: list[list[str]] = []

    class Done:
        returncode = 0

    monkeypatch.setattr(launcher_module, "missing_modules", lambda: ["anthropic"])
    monkeypatch.setattr(launcher_module.subprocess, "run", lambda command, **kwargs: commands.append(command) or Done())
    monkeypatch.setattr(launcher_module.Path, "exists", lambda self: True)

    assert launcher_module.ensure_environment() is True

    assert len(commands) == 1 and commands[0][1:] == ["-m", "pip", "install", "-e", ".[dev]"]
    assert "补装新的组件（anthropic）" in capsys.readouterr().out


def test_edit_env_uses_the_data_folder_and_brings_the_old_key_along(launcher_module, tmp_path: Path, monkeypatch):
    """数据文件夹还没用过：先把项目里的设置和 .env 复制过去，再打开数据文件夹里的 .env（不新建空的）。"""
    project = tmp_path / "项目"
    (project / "config").mkdir(parents=True)
    (project / "config" / "app.toml").write_text("[app]\n", encoding="utf-8")
    (project / ".env").write_text("ATI_API_KEY=[测试] 原来填的\n", encoding="utf-8")
    (project / ".env.example").write_text("ATI_API_KEY=\n", encoding="utf-8")
    home = tmp_path / "文档" / "Augustine"
    monkeypatch.delenv("ATI_HOME", raising=False)
    monkeypatch.setattr(launcher_module, "ROOT", project)
    monkeypatch.setattr(launcher_module, "HOME", home)

    assert launcher_module.main(["edit-env"]) == 0

    assert (home / ".env").read_text(encoding="utf-8") == "ATI_API_KEY=[测试] 原来填的\n"
    assert (home / "config" / "app.toml").is_file()
    assert launcher_module.opened == [["notepad.exe", str(home / ".env")]]
    assert (project / ".env").exists()  # 项目里的原件不动
