"""用户数据文件夹：第一次使用时从种子复制（不删除、不覆盖），以后不再复制；ATI_HOME 指定的文件夹按原样使用。

全部在临时文件夹里进行，不碰真正的「文档」文件夹，也不碰项目里的数据。
"""
from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

import pytest

from ati.system import home as home_module
from ati.system.home import default_home, documents_dir, home_is_explicit, is_home, prepare_home, resolve_home


def make_seed(root: Path) -> Path:
    seed = root / "项目"
    (seed / "config").mkdir(parents=True)
    (seed / "config" / "app.toml").write_text("[app]\n", encoding="utf-8")
    (seed / "characters" / "someone").mkdir(parents=True)
    (seed / "characters" / "someone" / "profile.md").write_text("[测试] 设定", encoding="utf-8")
    (seed / "prompts").mkdir()
    (seed / "prompts" / "agent_system.md").write_text("[测试] 提示词", encoding="utf-8")
    (seed / "data" / "logs").mkdir(parents=True)
    (seed / "data" / "logs" / "ati.log").write_text("[测试] 日志\n", encoding="utf-8")
    (seed / "data" / "verification" / "style-x").mkdir(parents=True)
    (seed / "data" / "verification" / "style-x" / "junk.txt").write_text("验证数据", encoding="utf-8")
    (seed / "data" / "memory.sqlite3-journal").write_bytes(b"journal")
    conn = sqlite3.connect(seed / "data" / "memory.sqlite3")
    conn.execute("CREATE TABLE memories (content TEXT)")
    conn.execute("INSERT INTO memories VALUES ('[测试] 一条记忆')")
    conn.commit()
    conn.close()
    (seed / ".env").write_text("ATI_API_KEY=[测试]不是真的密钥\n", encoding="utf-8")
    (seed / ".env.example").write_text("ATI_API_KEY=\n", encoding="utf-8")
    return seed


def test_first_run_copies_everything_from_the_seed(tmp_path):
    seed = make_seed(tmp_path)
    home = tmp_path / "文档" / "Augustine"

    copied = prepare_home(home, seed)

    assert is_home(home)
    assert set(copied) == {
        "config/app.toml", "characters/someone/profile.md", "prompts/agent_system.md",
        "data/logs/ati.log", "data/memory.sqlite3", ".env", ".env.example",
    }
    assert (home / ".env").read_text(encoding="utf-8") == "ATI_API_KEY=[测试]不是真的密钥\n"
    assert not (home / "data" / "verification").exists()  # 开发时的验证数据不复制
    assert not (home / "data" / "memory.sqlite3-journal").exists()
    conn = sqlite3.connect(home / "data" / "memory.sqlite3")
    try:
        assert conn.execute("SELECT content FROM memories").fetchall() == [("[测试] 一条记忆",)]
    finally:
        conn.close()
    assert not list(home.rglob("*.copying"))
    # 种子原样不动
    assert (seed / "data" / "verification" / "style-x" / "junk.txt").exists()
    assert (seed / ".env").exists()


def test_first_run_never_overwrites_existing_files(tmp_path):
    seed = make_seed(tmp_path)
    home = tmp_path / "home"
    (home / "characters" / "someone").mkdir(parents=True)
    (home / "characters" / "someone" / "profile.md").write_text("[测试] 用户自己的版本", encoding="utf-8")
    (home / ".env").write_text("ATI_API_KEY=[测试]已经填好的\n", encoding="utf-8")

    copied = prepare_home(home, seed)

    assert "characters/someone/profile.md" not in copied and ".env" not in copied
    assert (home / "characters" / "someone" / "profile.md").read_text(encoding="utf-8") == "[测试] 用户自己的版本"
    assert (home / ".env").read_text(encoding="utf-8") == "ATI_API_KEY=[测试]已经填好的\n"
    assert (home / "config" / "app.toml").is_file()


def test_later_runs_copy_nothing(tmp_path):
    seed = make_seed(tmp_path)
    home = tmp_path / "home"
    prepare_home(home, seed)
    (home / "prompts" / "agent_system.md").unlink()  # 用户自己删掉的
    (seed / "prompts" / "new.md").write_text("[测试] 新加的", encoding="utf-8")

    assert prepare_home(home, seed) == []
    assert not (home / "prompts" / "agent_system.md").exists()  # 不会被悄悄补回来
    assert not (home / "prompts" / "new.md").exists()


def test_home_that_is_the_seed_is_left_alone(tmp_path):
    seed = make_seed(tmp_path)
    (seed / "config" / "app.toml").unlink()
    assert prepare_home(seed, seed) == []
    assert not (seed / "config" / "app.toml").exists()


def test_database_is_copied_while_it_is_open(tmp_path):
    """旧版程序还开着、数据库正在使用时也能复制出完整的一份。"""
    seed = make_seed(tmp_path)
    holder = sqlite3.connect(seed / "data" / "memory.sqlite3")
    holder.execute("INSERT INTO memories VALUES ('[测试] 第二条')")
    holder.commit()
    try:
        prepare_home(tmp_path / "home", seed)
    finally:
        holder.close()
    conn = sqlite3.connect(tmp_path / "home" / "data" / "memory.sqlite3")
    try:
        assert len(conn.execute("SELECT * FROM memories").fetchall()) == 2
    finally:
        conn.close()


def test_resolve_home(tmp_path, monkeypatch):
    monkeypatch.setenv("ATI_HOME", str(tmp_path / "指定的"))
    assert resolve_home() == (tmp_path / "指定的").resolve() and home_is_explicit()

    monkeypatch.delenv("ATI_HOME")
    monkeypatch.setattr(home_module, "documents_dir", lambda: tmp_path / "Documents")
    assert resolve_home() == tmp_path / "Documents" / "Augustine" and not home_is_explicit()
    assert not (tmp_path / "Documents").exists()  # 只算位置，不创建


@pytest.mark.skipif(sys.platform != "win32", reason="Windows 的「文档」文件夹")
def test_documents_dir_is_real():
    assert documents_dir().is_dir()
    assert default_home().name == "Augustine" and default_home().parent == documents_dir()


def test_packaged_program_seeds_from_the_recorded_project(tmp_path, monkeypatch):
    """打包好的程序：打包时记下的项目文件夹还在，就从它复制（带上原来的记忆和密钥）；不在了才用自带的默认内容。"""
    from ati.system.home import SOURCE_RECORD, seed_dir

    project = make_seed(tmp_path)
    bundle = tmp_path / "_internal"
    (bundle / "seed" / "config").mkdir(parents=True)
    (bundle / "seed" / "config" / "app.toml").write_text("[app]\n", encoding="utf-8")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(bundle), raising=False)

    assert seed_dir() == bundle / "seed"  # 没有记录
    (bundle / "seed" / SOURCE_RECORD).write_text(str(project), encoding="utf-8")
    assert seed_dir() == project
    (project / "config" / "app.toml").unlink()  # 项目文件夹不在了（或者不完整）
    assert seed_dir() == bundle / "seed"

    copied = prepare_home(tmp_path / "home", seed_dir())
    assert "config/app.toml" in copied and SOURCE_RECORD not in " ".join(copied)
