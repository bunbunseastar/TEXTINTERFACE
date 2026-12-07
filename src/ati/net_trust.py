"""联网时用操作系统自己的证书校验（1.14.1）。

用户 2026-12-07：她读 citeseerx.ist.psu.edu 时报「证书校验失败（unable to get issuer certificate）」。
Windows 只预装一部分根证书，其余的在用到时才从网上下载；浏览器用 Windows 自己的校验，缺了会去下；
Python 只读 Windows 里已经存好的证书，缺了就报错。truststore 让 Python 改用系统的校验
（Windows 的 CryptoAPI、macOS 的 Security 框架、Linux 的系统证书），和浏览器一样。

在程序启动时调用一次，之后所有 HTTPS（模型、上网、学习）都走系统的校验。
不会关掉校验：校验不过照样报错。
"""
from __future__ import annotations

import logging

log = logging.getLogger("ati.net")

_used = False


def use_system_certificates() -> bool:
    """让 Python 的 HTTPS 改用操作系统的证书校验。成功返回 True；没装 truststore 时照旧，返回 False。"""
    global _used
    if _used:
        return True
    try:
        import truststore
    except ImportError:
        log.warning("没有安装 truststore：HTTPS 照旧只用 Python 读到的证书（个别网站可能报证书错误）")
        return False
    try:
        truststore.inject_into_ssl()
    except Exception as exc:  # noqa: BLE001 - 用不了就照旧，不影响启动
        log.warning("改用系统证书校验没有成功，照旧：%s", exc)
        return False
    _used = True
    log.info("HTTPS 使用操作系统的证书校验（truststore）")
    return True
