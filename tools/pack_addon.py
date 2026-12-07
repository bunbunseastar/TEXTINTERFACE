"""把一个附加包打成「解压以后双击就能装」的压缩包。

    python tools/pack_addon.py <附加包文件夹> <放压缩包的文件夹>

附加包文件夹就是里面有 addon.toml 的那个（写法见 docs/DEVELOPER_GUIDE.md 的「附加包」）。
打出来的压缩包叫 `ATI-addon-<id>-<版本>.zip`，解压出来是：

    ATI-addon-<id>-<版本>/
      先看这里.txt       怎么装、怎么卸（按这个附加包的名字填好）
      安装.cmd           双击安装
      卸载.cmd           双击卸载
      addon-setup.ps1    安装和卸载实际做的事（Windows 自带的 PowerShell，不需要 Python）
      <id>/              附加包本身

安装用的几个文件在 tools/addon_installer 里，对所有附加包都一样。只用标准库。
"""
from __future__ import annotations

import argparse
import re
import sys
import tomllib
import zipfile
from pathlib import Path

INSTALLER = Path(__file__).resolve().parent / "addon_installer"
#: 原样放进压缩包的脚本
SCRIPTS = ("安装.cmd", "卸载.cmd", "addon-setup.ps1")
#: 按附加包填好再放进去的说明
GUIDE = "先看这里.txt"
#: 附加包接口的每一版是主程序的哪个版本开始有的（写进说明里）
API_SINCE = {1: "1.19.0"}
#: 和主程序 src/ati/addons.py 要求的一样
ID = re.compile(r"[a-z][a-z0-9_]{0,39}")
VERSION = re.compile(r"[0-9A-Za-z][0-9A-Za-z.+_-]{0,39}")
SKIP_PARTS = {"__pycache__", ".git"}
BOM = bytes([0xEF, 0xBB, 0xBF])
CR, LF = bytes([13]), bytes([10])


class PackError(Exception):
    pass


def windows_text(data: bytes, *, bom: bool) -> bytes:
    """换成 Windows 的换行（批处理文件必须）；bom=True 时开头带上 BOM（PowerShell 5.1 和旧记事本靠它认 UTF-8）。"""
    if data.startswith(BOM):
        data = data[len(BOM):]
    data = data.replace(CR + LF, LF).replace(LF, CR + LF)
    return BOM + data if bom else data


def read_manifest(source: Path) -> dict[str, str]:
    """读 addon.toml 里打包要用的几项：id、title、version、needs（需要主程序的哪个版本）。"""
    path = source / "addon.toml"
    try:
        with path.open("rb") as fh:
            data = tomllib.load(fh)
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise PackError(f"{path} 读不了：{exc}") from exc
    addon_id, version, api = data.get("id"), data.get("version"), data.get("api")
    if not isinstance(addon_id, str) or not ID.fullmatch(addon_id):
        raise PackError(f"{path}：id 要是小写字母开头的小写字母、数字、下划线")
    if not isinstance(version, str) or not VERSION.fullmatch(version):
        raise PackError(f"{path}：version 要写上（例如 \"1.0.0\"），压缩包的名字要用它")
    if isinstance(api, bool) or not isinstance(api, int) or api not in API_SINCE:
        raise PackError(f"{path}：api 要是 {sorted(API_SINCE)} 里的一个")
    return {"id": addon_id, "title": str(data.get("title", addon_id)), "version": version, "needs": API_SINCE[api]}


def package_name(manifest: dict[str, str]) -> str:
    return f"ATI-addon-{manifest['id']}-{manifest['version']}"


def guide_text(manifest: dict[str, str], installer: Path = INSTALLER) -> str:
    return (installer / GUIDE).read_text(encoding="utf-8-sig").format(**manifest)


def pack(source: Path, folder: Path, installer: Path = INSTALLER) -> Path:
    """把 source 这个附加包打成压缩包放进 folder，返回压缩包的路径。"""
    source = Path(source)
    manifest = read_manifest(source)
    top = package_name(manifest)
    zip_path = Path(folder) / f"{top}.zip"
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(f"{top}/{GUIDE}", windows_text(guide_text(manifest, installer).encode("utf-8"), bom=True))
        for name in SCRIPTS:
            data = (installer / name).read_bytes()
            archive.writestr(f"{top}/{name}", windows_text(data, bom=name.endswith(".ps1")))
        for path in sorted(source.rglob("*")):
            relative = path.relative_to(source)
            if path.is_file() and not SKIP_PARTS.intersection(relative.parts):
                archive.write(path, f"{top}/{manifest['id']}/{relative.as_posix()}")
    return zip_path


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("source", type=Path, help="附加包文件夹（里面有 addon.toml）")
    parser.add_argument("folder", type=Path, help="压缩包放到哪个文件夹")
    args = parser.parse_args()
    try:
        zip_path = pack(args.source.resolve(), args.folder.resolve())
    except PackError as exc:
        print(f"没有打成：{exc}", file=sys.stderr)
        return 1
    print(f"附加包压缩包：{zip_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
