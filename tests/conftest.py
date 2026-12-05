"""测试公共配置。

测试默认使用 Qt 的 offscreen 平台，不会在桌面上弹出窗口。
"""
from __future__ import annotations

import os
import shutil
import time
from collections.abc import Callable
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

PROJECT_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def project_root() -> Path:
    return PROJECT_ROOT


@pytest.fixture
def temp_home(tmp_path: Path) -> Path:
    """带有真实 config/、characters/、prompts/ 副本的临时项目根目录。

    日志等运行数据写在这里，不污染真实 data/；测试也不会碰到用户维护的原件。
    """
    for name in ("config", "characters", "prompts"):
        shutil.copytree(PROJECT_ROOT / name, tmp_path / name)
    return tmp_path


@pytest.fixture
def project_paths():
    """指向真实 characters/ 和 prompts/ 的路径配置（只读取，不修改）。"""
    from ati.settings.manager import PathsSection

    return PathsSection(
        characters_dir=str(PROJECT_ROOT / "characters"),
        prompts_dir=str(PROJECT_ROOT / "prompts"),
    )


#: 测试用的角色资料。全部是带 [测试] 标记的占位文字，不是任何角色的设定。
TEST_CHARACTER_FILES = {
    "identity.md": "# [测试] 核心人格\n\n这是测试用的占位人格，不是角色设定。",
    "biography.md": "# [测试] 经历\n\n这是测试用的占位经历。",
    "relationships.md": "# [测试] 关系\n\n这是测试用的占位关系。",
    "world.md": "# [测试] 世界观\n\n这是测试用的占位世界观。",
}


@pytest.fixture
def make_character(tmp_path: Path):
    """在临时目录里生成一个测试角色。返回 characters 目录。"""

    def _make(character_id: str = "tester", files: dict[str, str] | None = None) -> Path:
        directory = tmp_path / "characters" / character_id
        directory.mkdir(parents=True, exist_ok=True)
        for name, text in (TEST_CHARACTER_FILES if files is None else files).items():
            (directory / name).write_text(text, encoding="utf-8", newline="")
        return tmp_path / "characters"

    return _make


@pytest.fixture(scope="session")
def qapp():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app


@pytest.fixture
def wait_until(qapp) -> Callable[..., bool]:
    """处理 Qt 事件直到条件成立或超时。返回条件最终是否成立。"""

    def _wait(condition: Callable[[], bool], timeout_ms: int = 5000) -> bool:
        deadline = time.monotonic() + timeout_ms / 1000.0
        while time.monotonic() < deadline:
            qapp.processEvents()
            if condition():
                return True
            time.sleep(0.002)
        qapp.processEvents()
        return bool(condition())

    return _wait


@pytest.fixture
def fast_config():
    """打字速度调到最快的程序配置，避免测试等待逐字输出。"""
    from ati.settings import AppConfig, TypingSection

    return AppConfig(typing=TypingSection(chars_per_second=2000))


@pytest.fixture
def make_permissions():
    """生成权限配置：默认允许全部已注册的动作，可以指定禁用的动作和数值上限。"""
    from ati.actions import ACTION_NAMES
    from ati.settings import LimitsSection, PermissionsConfig

    def _make(*, deny: tuple[str, ...] = (), **limits) -> PermissionsConfig:
        actions = {name: name not in deny for name in ACTION_NAMES}
        return PermissionsConfig(actions=actions, limits=LimitsSection(**limits))

    return _make


@pytest.fixture
def rig(qapp, make_permissions, make_character):
    """Agent 测试台：真实的窗口、动作系统和 Agent，加一个按脚本返回内容的假模型后端。

    用法：r = rig(第一次的输出, 第二次的输出, ..., deny=("hide_window",), max_retries=1)
    """
    from agent_rig import build_rig

    created = []

    def _make(*steps, deny: tuple[str, ...] = (), **options):
        instance = build_rig(make_character(), make_permissions(deny=deny), *steps, **options)
        created.append(instance)
        qapp.processEvents()
        return instance

    yield _make
    for instance in created:
        instance.close()
    qapp.processEvents()


@pytest.fixture
def fake_server():
    """本机模拟的模型服务（见 fake_llm_server.py）。"""
    from fake_llm_server import FakeServer

    server = FakeServer()
    yield server
    server.close()


@pytest.fixture(autouse=True)
def _release_log_handlers():
    """每个测试结束后释放日志文件，避免 Windows 下临时目录无法清理。"""
    yield
    from ati.logging_setup import shutdown_logging

    shutdown_logging()
