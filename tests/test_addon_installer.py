"""附加包的一键安装：tools/addon_installer 里的脚本和 tools/pack_addon.py。

脚本是真的跑的（Windows 自带的 PowerShell），但只动测试的临时文件夹：
数据文件夹用环境变量 ATI_HOME 指到临时文件夹里，和程序自己找数据文件夹的办法一样。
"""
from __future__ import annotations

import ctypes
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
INSTALLER = ROOT / "tools" / "addon_installer"
sys.path.insert(0, str(ROOT / "tools"))

import pack_addon  # noqa: E402

windows_only = pytest.mark.skipif(
    sys.platform != "win32" or shutil.which("powershell") is None, reason="安装脚本用的是 Windows 自带的 PowerShell"
)


def write_addon(folder: Path, addon_id: str = "demo", title: str = "演示", version: str = "1.2.3") -> Path:
    """写一个最小的附加包文件夹。"""
    source = folder / addon_id
    (source / f"ati_{addon_id}").mkdir(parents=True)
    (source / "addon.toml").write_text(
        f'id = "{addon_id}"\ntitle = "{title}"\nversion = "{version}"\napi = 1\nmodule = "ati_{addon_id}"\n', encoding="utf-8"
    )
    (source / f"ati_{addon_id}" / "__init__.py").write_text("def setup(host):\n    return None\n", encoding="utf-8")
    (source / "README.md").write_text("# 演示\n", encoding="utf-8")
    return source


def unpack(zip_path: Path, folder: Path) -> Path:
    with zipfile.ZipFile(zip_path) as archive:
        archive.extractall(folder)
    return folder / zip_path.stem


def decode(data: bytes) -> str:
    """PowerShell 和 cmd 输出用的是控制台的编码（没有控制台时是系统的 OEM 编码）。"""
    kernel32 = ctypes.windll.kernel32
    page = kernel32.GetConsoleOutputCP() or kernel32.GetOEMCP()
    return data.decode(f"cp{page}", "replace")


def double_click(script: Path, home: Path) -> tuple[int, str]:
    """像双击那样运行一个 .cmd：没有键盘输入，最后那句「按任意键」立刻过去。"""
    env = dict(os.environ, ATI_HOME=str(home))
    done = subprocess.run(
        ["cmd", "/c", str(script)], stdin=subprocess.DEVNULL, capture_output=True, env=env, cwd=script.parent, timeout=120
    )
    return done.returncode, decode(done.stdout) + decode(done.stderr)


@pytest.fixture
def package(tmp_path: Path) -> Path:
    """打好再解压出来的附加包：就是下载的人解压以后看到的那个文件夹。"""
    source = write_addon(tmp_path / "source")
    return unpack(pack_addon.pack(source, tmp_path / "out"), tmp_path / "unzipped")


def test_the_cmd_files_are_ascii_with_windows_line_endings() -> None:
    for name in ("安装.cmd", "卸载.cmd"):
        data = (INSTALLER / name).read_bytes()
        assert all(byte < 128 for byte in data), name
        assert b"\n" in data and data.count(b"\n") == data.count(b"\r\n"), name


def test_the_package_has_the_installer_and_the_addon(tmp_path: Path) -> None:
    source = write_addon(tmp_path / "source")
    (source / "ati_demo" / "__pycache__").mkdir()
    (source / "ati_demo" / "__pycache__" / "x.pyc").write_bytes(b"x")
    zip_path = pack_addon.pack(source, tmp_path / "out")
    assert zip_path.name == "ATI-addon-demo-1.2.3.zip"
    with zipfile.ZipFile(zip_path) as archive:
        names = sorted(archive.namelist())
        guide = archive.read("ATI-addon-demo-1.2.3/先看这里.txt")
        script = archive.read("ATI-addon-demo-1.2.3/addon-setup.ps1")
        install = archive.read("ATI-addon-demo-1.2.3/安装.cmd")
    assert names == sorted(
        f"ATI-addon-demo-1.2.3/{name}"
        for name in (
            "先看这里.txt", "安装.cmd", "卸载.cmd", "addon-setup.ps1",
            "demo/addon.toml", "demo/README.md", "demo/ati_demo/__init__.py",
        )
    )
    # PowerShell 5.1 和旧记事本靠 BOM 认 UTF-8；批处理文件必须是 Windows 的换行
    assert script.startswith(pack_addon.BOM) and guide.startswith(pack_addon.BOM)
    assert install.count(b"\n") == install.count(b"\r\n") > 0
    text = guide.decode("utf-8-sig")
    assert "演示 1.2.3" in text and "addons\\demo" in text and "1.19.0" in text
    assert "{" not in text


@pytest.mark.parametrize(
    "manifest",
    [
        'id = "Demo"\nversion = "1.0"\napi = 1\n',
        'id = "../x"\nversion = "1.0"\napi = 1\n',
        'id = "demo"\napi = 1\n',
        'id = "demo"\nversion = "1/0"\napi = 1\n',
        'id = "demo"\nversion = "1.0"\napi = 99\n',
        "id = ",
    ],
)
def test_a_bad_manifest_is_not_packed(tmp_path: Path, manifest: str) -> None:
    source = tmp_path / "bad"
    source.mkdir()
    (source / "addon.toml").write_text(manifest, encoding="utf-8")
    with pytest.raises(pack_addon.PackError):
        pack_addon.pack(source, tmp_path / "out")
    assert not (tmp_path / "out").exists() or not list((tmp_path / "out").iterdir())


@windows_only
def test_double_click_installs_into_the_data_folder(package: Path, tmp_path: Path) -> None:
    home = tmp_path / "数据 文件夹"
    (home / "config").mkdir(parents=True)
    (home / "config" / "app.toml").write_text("", encoding="utf-8")
    (home / "data").mkdir()
    (home / "data" / "demo.json").write_text("{}", encoding="utf-8")

    code, output = double_click(package / "安装.cmd", home)

    assert code == 0, output
    assert "装好了" in output and "演示" in output
    target = home / "addons" / "demo"
    assert (target / "addon.toml").is_file() and (target / "ati_demo" / "__init__.py").is_file()
    # 只多了 addons/demo，别的都没动，也没有留下临时文件夹
    assert sorted(item.name for item in (home / "addons").iterdir()) == ["demo"]
    assert sorted(item.name for item in home.iterdir()) == ["addons", "config", "data"]
    assert (home / "data" / "demo.json").read_text(encoding="utf-8") == "{}"


@windows_only
def test_the_program_finds_what_the_installer_installed(package: Path, tmp_path: Path) -> None:
    from ati import addons

    home = tmp_path / "home"
    code, output = double_click(package / "安装.cmd", home)
    assert code == 0, output
    # 数据文件夹里还没有程序的数据：照样先放好，并且提醒一句
    assert "还没有程序的数据" in output

    found, problems = addons.find(addons.default_dirs(home, tmp_path / "program"))

    assert problems == []
    assert [(info.id, info.title, info.version) for info in found] == [("demo", "演示", "1.2.3")]


@windows_only
def test_installing_again_replaces_the_old_copy(package: Path, tmp_path: Path) -> None:
    home = tmp_path / "home"
    assert double_click(package / "安装.cmd", home)[0] == 0
    target = home / "addons" / "demo"
    (target / "left-over.py").write_text("old", encoding="utf-8")
    (target / "ati_demo" / "__init__.py").write_text("old", encoding="utf-8")

    code, output = double_click(package / "安装.cmd", home)

    assert code == 0, output
    assert "换成这一份" in output
    assert not (target / "left-over.py").exists()
    assert "def setup" in (target / "ati_demo" / "__init__.py").read_text(encoding="utf-8")


@windows_only
def test_double_click_uninstalls_and_keeps_the_saved_data(package: Path, tmp_path: Path) -> None:
    home = tmp_path / "home"
    assert double_click(package / "安装.cmd", home)[0] == 0
    (home / "data").mkdir()
    (home / "data" / "demo.json").write_text("{}", encoding="utf-8")
    (home / "addons" / "other").mkdir()

    code, output = double_click(package / "卸载.cmd", home)

    assert code == 0, output
    assert "卸掉了" in output
    assert not (home / "addons" / "demo").exists()
    assert (home / "addons" / "other").is_dir()
    assert (home / "data" / "demo.json").is_file()

    code, output = double_click(package / "卸载.cmd", home)
    assert code == 0, output
    assert "本来就没有装" in output


@windows_only
def test_running_it_without_unzipping_says_so(package: Path, tmp_path: Path) -> None:
    """在压缩包里直接双击时，Windows 只把那一个 .cmd 解出来运行：旁边什么都没有。"""
    alone = tmp_path / "alone"
    alone.mkdir()
    shutil.copy(package / "安装.cmd", alone)
    home = tmp_path / "home"

    code, output = double_click(alone / "安装.cmd", home)
    assert code == 1
    assert "解压" in output and "extract the whole zip" in output

    shutil.copy(package / "addon-setup.ps1", alone)
    code, output = double_click(alone / "安装.cmd", home)
    assert code == 1
    assert "没有找到附加包" in output
    assert not home.exists()


@windows_only
def test_an_addon_with_a_bad_id_is_not_installed(package: Path, tmp_path: Path) -> None:
    (package / "demo" / "addon.toml").write_text('id = "..\\\\evil"\ntitle = "坏的"\n', encoding="utf-8")
    home = tmp_path / "home"

    code, output = double_click(package / "安装.cmd", home)

    assert code == 1, output
    assert not home.exists()
    assert not (tmp_path / "evil").exists()
