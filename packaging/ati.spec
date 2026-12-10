# PyInstaller 打包配置：生成一个文件夹（one-dir），里面是 Augustine.exe 和它需要的所有文件。
#
# 不要直接运行这个文件，双击项目里的「打包.cmd」（或 python tools/launcher.py build）。
# 打包脚本会先生成图标 build/ati.icon.ico 和 build/seed/source_project.txt，再调用 PyInstaller。
#
# 程序自带的「种子」（seed/）：默认的 config、characters、prompts 和 .env.example。
# 第一次运行时从这里（或打包时记下的项目文件夹）复制到用户数据文件夹，以后程序更新不再碰用户的数据。
# 不打包：data/（记忆、日志）、.env（密钥）、tests/、docs/。也不打包任何本地模型。
# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files

ROOT = Path(SPECPATH).resolve().parent
BUILD = ROOT / "build"
ICON = BUILD / "ati.icon.ico"

datas = [
    (str(ROOT / "config"), "seed/config"),
    (str(ROOT / "characters"), "seed/characters"),
    (str(ROOT / "prompts"), "seed/prompts"),
    (str(ROOT / ".env.example"), "seed"),
    # 程序内置的提示词和新建人设用的模板（跟着程序走，不是用户数据）
    (str(ROOT / "src" / "ati" / "builtin_prompts"), "ati/builtin_prompts"),
    (str(ROOT / "src" / "ati" / "persona_template"), "ati/persona_template"),
    # 1.29.2：托盘「使用教程」打开的图文教程（网页和图片）
    (str(ROOT / "src" / "ati" / "tutorial"), "ati/tutorial"),
]
# P17：python-docx、python-pptx 打开文件时要用到包里自带的模板和 XML 定义
datas += collect_data_files("docx") + collect_data_files("pptx")
record = BUILD / "seed" / "source_project.txt"
if record.is_file():
    datas.append((str(record), "seed"))

a = Analysis(
    [str(ROOT / "main.py")],
    pathex=[str(ROOT / "src")],
    binaries=[],
    datas=datas,
    # 读 PDF、Word、PPT 的库只在读文件时才导入
    hiddenimports=["pypdf", "docx", "pptx", "truststore"],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    # 用不到的大块头：测试框架、图形以外的 Qt 模块、tkinter
    excludes=["tkinter", "pytest", "_pytest", "PyInstaller"],
    noarchive=False,
)
# 去掉用不到的大文件：软件模拟的 OpenGL（20 MB，普通窗口程序用不到）和 Qt 自带的界面翻译（程序没有加载它们）
a.binaries = [item for item in a.binaries if not item[0].replace("\\", "/").lower().endswith("opengl32sw.dll")]
a.datas = [item for item in a.datas if "PySide6/translations/" not in item[0].replace("\\", "/")]
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="Augustine",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,  # 不弹黑色的控制台窗口
    icon=str(ICON) if ICON.is_file() else None,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="Augustine",
)
