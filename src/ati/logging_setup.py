"""日志系统。

所有模块通过 `logging.getLogger("ati.<模块>")` 记录日志。日志写入轮转文件
（UTF-8），可选同时输出到控制台。未捕获的异常（主线程和子线程）也会被记录。

注意：不得把 API Key 等机密写入日志。
"""
from __future__ import annotations

import logging
import sys
import threading
from logging.handlers import RotatingFileHandler
from pathlib import Path

from ati.settings.manager import LoggingSection

LOGGER_NAME = "ati"
_FORMAT = "%(asctime)s %(levelname)-8s %(name)s | %(message)s"
_DATE_FORMAT = "%Y-%m-%d %H:%M:%S"


def setup_logging(config: LoggingSection, log_dir: Path) -> Path:
    """配置 "ati" 日志器并返回日志文件路径。重复调用会替换之前的处理器。"""
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / config.filename

    shutdown_logging()
    logger = logging.getLogger(LOGGER_NAME)
    logger.setLevel(config.level)
    logger.propagate = False

    formatter = logging.Formatter(_FORMAT, _DATE_FORMAT)

    file_handler = RotatingFileHandler(
        log_path,
        maxBytes=config.max_bytes,
        backupCount=config.backup_count,
        encoding="utf-8",
    )
    file_handler.setFormatter(formatter)
    logger.addHandler(file_handler)

    # 打包为无控制台程序时 sys.stderr 为 None
    if config.console and sys.stderr is not None:
        console_handler = logging.StreamHandler(sys.stderr)
        console_handler.setFormatter(formatter)
        logger.addHandler(console_handler)

    return log_path


def shutdown_logging() -> None:
    """关闭并移除 "ati" 日志器的所有处理器（释放日志文件）。"""
    logger = logging.getLogger(LOGGER_NAME)
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        try:
            handler.close()
        except Exception:  # noqa: BLE001 - 关闭日志失败不应影响退出
            pass


def install_excepthook() -> None:
    """把未捕获的异常写入日志，包括子线程中的异常。"""
    logger = logging.getLogger(LOGGER_NAME + ".crash")

    def _hook(exc_type, exc_value, exc_tb) -> None:
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc_value, exc_tb)
            return
        logger.critical("未捕获的异常", exc_info=(exc_type, exc_value, exc_tb))

    def _thread_hook(args: threading.ExceptHookArgs) -> None:
        if args.exc_type is SystemExit:
            return
        thread_name = args.thread.name if args.thread else "?"
        logger.critical(
            "线程 %s 中未捕获的异常",
            thread_name,
            exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
        )

    sys.excepthook = _hook
    threading.excepthook = _thread_hook
