"""双击启动器的实际逻辑，由 `启动ATI.cmd` 和 `运行测试.cmd` 调用。

    python tools/launcher.py start [传给 main.py 的参数...]
    python tools/launcher.py test
    python tools/launcher.py check-model     向模型后端发送一次连接测试
    python tools/launcher.py edit-env        用记事本打开保存密钥的 .env 文件
    python tools/launcher.py build           打包成可以直接双击的程序（dist/Augustine/Augustine.exe）

只使用标准库，因为第一次运行时虚拟环境还不存在。
cmd 文件里不写中文（cmd 读取 UTF-8 批处理文件时会偶发地切坏多字节字符），
所有提示文字都在这里。
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VENV = ROOT / ".venv"
VENV_PYTHON = VENV / "Scripts" / "python.exe"
VENV_PYTHONW = VENV / "Scripts" / "pythonw.exe"

# 用户数据文件夹（默认是「文档」里的 Augustine 文件夹，设置了 ATI_HOME 时用它）。这个模块只用标准库。
sys.path.insert(0, str(ROOT / "src"))
from ati.system.home import home_is_explicit, prepare_home, resolve_home  # noqa: E402

HOME = resolve_home()
# 程序把日志写在数据文件夹里，这里保持一致
LOG_FILE = HOME / "data" / "logs" / "ati.log"

#: 启动后观察这么久，确认程序没有立刻出错退出
STARTUP_WATCH_SECONDS = 2.0
#: 程序光是加载就要两秒多（1.15.0 时量的），出错退出可能正好晚于上面那两秒、启动器就以为成功了。
#: 所以过了两秒还要等到日志里出现「启动」那一行（配置读好了、真的跑起来了），最多等这么久
STARTUP_MAX_SECONDS = 8.0
STARTED_MARK = "启动，数据文件夹"


def say(text: str = "") -> None:
    print(text, flush=True)


def pause() -> None:
    """双击运行时停住窗口让用户看清提示；被其他程序调用时不等待。"""
    if sys.stdin is None or not sys.stdin.isatty():
        return
    try:
        input("\n  按回车键关闭这个窗口……")
    except EOFError:
        pass


#: 程序运行需要的组件（导入名）。pyproject.toml 的 dependencies 增加内容时要同步加在这里：
#: 已经装好环境的电脑靠它发现「少了新增的组件」并自动补装。
REQUIRED_MODULES = ("PySide6", "pydantic", "anthropic", "pypdf", "docx", "pptx", "truststore", "cryptography")


def missing_modules() -> list[str]:
    """虚拟环境里还没有安装的组件。检查本身出错时当作什么都不缺（让程序自己去报告问题）。"""
    script = (
        "import importlib.util, sys; "
        "print(','.join(m for m in sys.argv[1:] if importlib.util.find_spec(m) is None))"
    )
    try:
        result = subprocess.run(
            [str(VENV_PYTHON), "-c", script, *REQUIRED_MODULES],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=60,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if result.returncode != 0:
        return []
    return [name for name in result.stdout.strip().split(",") if name]


def install_missing(missing: list[str]) -> bool:
    say()
    say(f"  程序更新后需要补装新的组件（{'、'.join(missing)}）。")
    say("  需要联网，大约一两分钟，请不要关闭这个窗口……")
    say()
    if subprocess.run([str(VENV_PYTHON), "-m", "pip", "install", "-e", ".[dev]"], cwd=ROOT).returncode != 0:
        say()
        say("  [出错] 组件安装失败，多数情况是网络问题。")
        say("  请检查网络后再双击启动文件重试。")
        return False
    say()
    say("  组件安装完成。")
    say()
    return True


def ensure_environment() -> bool:
    """确保虚拟环境和依赖已安装。第一次运行时自动安装；以后发现缺少新增的组件时自动补装。"""
    if VENV_PYTHON.exists() and VENV_PYTHONW.exists():
        missing = missing_modules()
        return install_missing(missing) if missing else True

    if sys.version_info < (3, 12):
        say(f"  [出错] 需要 Python 3.12 或更高版本，当前是 {sys.version.split()[0]}。")
        return False

    say()
    say("  第一次运行，正在准备运行环境。")
    say("  需要下载约 100 MB，可能要几分钟，请不要关闭这个窗口……")
    say()
    steps = [
        [sys.executable, "-m", "venv", str(VENV)],
        [str(VENV_PYTHON), "-m", "pip", "install", "--upgrade", "pip", "--quiet"],
        [str(VENV_PYTHON), "-m", "pip", "install", "-e", ".[dev]"],
    ]
    for command in steps:
        if subprocess.run(command, cwd=ROOT).returncode != 0:
            say()
            say("  [出错] 运行环境安装失败，多数情况是网络问题。")
            say("  请检查网络后再双击启动文件重试。")
            return False
    say()
    say("  运行环境准备完成。")
    say()
    return True


def read_new_log_lines(offset: int, limit: int = 12) -> list[str]:
    """读取日志文件中从 offset 之后新写入的内容。"""
    try:
        with LOG_FILE.open("rb") as fh:
            fh.seek(offset)
            text = fh.read().decode("utf-8", errors="replace")
    except OSError:
        return []
    return text.splitlines()[-limit:]


def has_started(offset: int) -> bool:
    """这次启动之后，日志里有没有出现「启动」那一行。读不了日志时当作还没有。"""
    try:
        with LOG_FILE.open("rb") as handle:
            handle.seek(offset)
            return STARTED_MARK in handle.read().decode("utf-8", errors="replace")
    except OSError:
        return False


def start(extra_args: list[str]) -> int:
    if not ensure_environment():
        pause()
        return 1

    log_offset = LOG_FILE.stat().st_size if LOG_FILE.exists() else 0
    say("  正在启动 ATI……")
    process = subprocess.Popen(
        [str(VENV_PYTHONW), str(ROOT / "main.py"), *extra_args],
        cwd=ROOT,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        # 让程序脱离启动器的窗口独立运行，启动器窗口关闭后程序不受影响
        creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP,
    )

    begun = time.monotonic()
    while process.poll() is None:
        waited = time.monotonic() - begun
        if waited >= STARTUP_MAX_SECONDS or (waited >= STARTUP_WATCH_SECONDS and has_started(log_offset)):
            break
        time.sleep(0.1)

    code = process.poll()
    if code is None or code == 0:
        return 0  # 仍在运行，或已经正常退出

    say()
    say(f"  [出错] 程序没有成功启动（退出码 {code}）。")
    lines = read_new_log_lines(log_offset)
    if lines:
        say("  日志中记录的原因：")
        say()
        for line in lines:
            say(f"    {line}")
    say()
    say(f"  完整日志：{LOG_FILE}")
    say("  把上面的内容截图或复制给 Claude 就能定位问题。")
    pause()
    return 1


def run_tests() -> int:
    if not VENV_PYTHON.exists():
        say()
        say("  还没有准备运行环境。请先双击「启动ATI.cmd」，等它完成后再运行测试。")
        pause()
        return 1

    say()
    say("  正在运行测试，大约需要两三分钟……")
    say()
    code = subprocess.run([str(VENV_PYTHON), "-m", "pytest"], cwd=ROOT).returncode
    say()
    if code == 0:
        say("  结果：全部测试通过。")
    else:
        say("  结果：有测试没有通过。请把上面的内容截图或复制给 Claude。")
    pause()
    return code


def check_model(extra_args: list[str]) -> int:
    if not ensure_environment():
        pause()
        return 1
    say()
    code = subprocess.run(
        [str(VENV_PYTHON), str(ROOT / "main.py"), "--check-model", *extra_args],
        cwd=ROOT,
        env=dict(os.environ, PYTHONUTF8="1"),
    ).returncode
    say()
    if code != 0:
        say(f"  详细记录在日志里：{LOG_FILE}")
    pause()
    return code


def _variable_names(text: str) -> list[str]:
    """.env 格式的文字里出现的变量名（按出现顺序）。"""
    names = []
    for line in text.splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            names.append(line.split("=", 1)[0].removeprefix("export ").strip())
    return names


def add_missing_variables(env_text: str, example_text: str) -> tuple[str, list[str]]:
    """把样板里有、.env 里还没有的变量名（等号后面留空）加到 .env 末尾。已有的内容一个字都不动。"""
    present = set(_variable_names(env_text))
    missing = [name for name in _variable_names(example_text) if name not in present]
    if not missing:
        return env_text, []
    separator = "" if not env_text or env_text.endswith("\n") else "\n"
    added = "".join(f"{name}=\n" for name in missing)
    return f"{env_text}{separator}\n# 程序更新后新增的服务（用不到的留空即可）\n{added}", missing


def edit_env() -> int:
    """打开数据文件夹里保存密钥的 .env 文件。第一次使用时从 .env.example 复制一份。"""
    try:
        # 数据文件夹还没用过时，先把项目里已有的设置、记忆和 .env 复制过去，免得这里新建一个空的 .env
        if not home_is_explicit():
            prepare_home(HOME, ROOT)
    except OSError as exc:
        say(f"  [出错] 无法准备数据文件夹 {HOME}：{exc}")
        pause()
        return 1
    env_file = HOME / ".env"
    example = ROOT / ".env.example"
    try:
        example_text = example.read_text(encoding="utf-8") if example.exists() else ""
    except OSError:
        example_text = ""
    if not env_file.exists():
        try:
            env_file.write_text(example_text, encoding="utf-8")
        except OSError as exc:
            say(f"  [出错] 无法创建 {env_file}：{exc}")
            pause()
            return 1
        say("  已经为你创建了 .env 文件。")
    else:
        # 程序更新后支持了新的服务：把它们的变量名补进去，方便直接填写。已经填好的内容不会被改动。
        try:
            updated, added = add_missing_variables(env_file.read_text(encoding="utf-8"), example_text)
            if added:
                env_file.write_text(updated, encoding="utf-8")
                say(f"  已经在 .env 末尾加上了新支持的服务：{'、'.join(added)}")
        except (OSError, UnicodeError):
            pass  # 补不进去不影响使用：用户仍然可以自己加一行
    say()
    say("  马上会用记事本打开 .env。")
    say("  在里面找到要用的那一行，把等号后面换成你的密钥，保存后关闭记事本即可。")
    say("  这个文件只留在你的电脑上，不会进入版本库，也不会写进日志。")
    say()
    try:
        subprocess.Popen(["notepad.exe", str(env_file)])
    except OSError as exc:
        say(f"  [出错] 无法打开记事本：{exc}")
        say(f"  请手动用任意文本编辑器打开：{env_file}")
        pause()
        return 1
    return 0


DIST = ROOT / "dist" / "Augustine"
BUILD = ROOT / "build"
SPEC = ROOT / "packaging" / "ati.spec"
#: 打包好的程序里自带默认内容的地方（PyInstaller 6 的 one-dir 把文件放在 _internal 里）
BUNDLED_SEED = DIST / "_internal" / "seed"


def build() -> int:
    """打包成一个文件夹：dist/Augustine，里面的 Augustine.exe 双击就能用。打包后自己启动一次检查。"""
    if not ensure_environment():
        pause()
        return 1
    if subprocess.run([str(VENV_PYTHON), "-c", "import PyInstaller"], cwd=ROOT, capture_output=True).returncode != 0:
        say("  第一次打包：正在安装打包工具 PyInstaller……")
        if subprocess.run([str(VENV_PYTHON), "-m", "pip", "install", "-e", ".[build]"], cwd=ROOT).returncode != 0:
            say("  [出错] 打包工具安装失败，请检查网络后重试。")
            pause()
            return 1

    BUILD.mkdir(exist_ok=True)
    subprocess.run([str(VENV_PYTHON), str(ROOT / "tools" / "make_icon.py"), str(BUILD / "ati.icon.ico")], cwd=ROOT)
    # 记下项目文件夹：打包好的程序第一次运行时，从这里把设置、记忆和密钥复制到数据文件夹
    record = BUILD / "seed" / "source_project.txt"
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text(str(ROOT), encoding="utf-8")

    say("  正在打包，需要一两分钟……")
    code = subprocess.run(
        [str(VENV_PYTHON), "-m", "PyInstaller", str(SPEC), "--noconfirm", "--clean",
         "--distpath", str(ROOT / "dist"), "--workpath", str(BUILD / "pyinstaller")],
        cwd=ROOT,
    ).returncode
    if code != 0:
        say()
        say("  [出错] 打包没有成功。如果 dist 文件夹里的 Augustine.exe正开着，先把它退出再试。")
        pause()
        return 1

    say()
    say("  打包完成，正在启动一次检查能不能正常运行……")
    problem = check_build()
    say()
    if problem:
        say(f"  [出错] 打包好的程序没有通过检查：{problem}")
        pause()
        return 1
    say("  检查通过。")
    say(f"  程序在：{DIST}")
    say("  整个 Augustine 文件夹可以放到任何地方，双击里面的 Augustine.exe 就能用。")
    say(f"  你的设置、记忆和密钥放在：{HOME}（换新版本时不会被动到）")
    pause()
    return 0


def check_build(timeout: float = 90) -> str:
    """用一个临时数据文件夹启动打包好的程序（测试后端），自动退出。返回问题说明，没问题时为空。"""
    exe = DIST / "Augustine.exe"
    if not exe.is_file():
        return f"找不到 {exe}"
    home = Path(tempfile.mkdtemp(prefix="ati-build-check-"))
    try:
        for name in ("config", "characters", "prompts"):
            shutil.copytree(BUNDLED_SEED / name, home / name)
        env = dict(os.environ, ATI_HOME=str(home))
        try:
            code = subprocess.run([str(exe), "--smoke-test", "--provider", "mock"], env=env, timeout=timeout).returncode
        except subprocess.TimeoutExpired:
            return f"{timeout:.0f} 秒内没有自己退出"
        log_file = home / "data" / "logs" / "ati.log"
        log_text = log_file.read_text(encoding="utf-8", errors="replace") if log_file.exists() else ""
        if code != 0:
            tail = "\n".join(log_text.splitlines()[-8:])
            return f"退出码 {code}。日志最后几行：\n{tail}"
        if "程序正常退出" not in log_text:
            return "日志里没有「程序正常退出」"
        return ""
    finally:
        shutil.rmtree(home, ignore_errors=True)


def main(argv: list[str]) -> int:
    for stream in (sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")

    command = argv[0] if argv else "start"
    if command == "start":
        return start(argv[1:])
    if command == "test":
        return run_tests()
    if command == "check-model":
        return check_model(argv[1:])
    if command == "edit-env":
        return edit_env()
    if command == "build":
        return build()
    say(f"  未知命令：{command}（可用：start、test、check-model、edit-env、build）")
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
