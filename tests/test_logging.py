"""日志系统。"""
from __future__ import annotations

import logging
import sys
import threading
from pathlib import Path

import pytest

from ati.logging_setup import install_excepthook, setup_logging, shutdown_logging
from ati.settings import LoggingSection


def read_log(path: Path) -> str:
    shutdown_logging()  # 关闭处理器以确保内容已写入磁盘
    return path.read_text(encoding="utf-8")


def test_creates_directory_and_writes_utf8(tmp_path: Path):
    log_dir = tmp_path / "nested" / "logs"
    path = setup_logging(LoggingSection(console=False), log_dir)

    logging.getLogger("ati.test").info("中文日志 ✓ (｡･ω･｡)")

    assert path == log_dir / "ati.log"
    text = read_log(path)
    assert "中文日志 ✓ (｡･ω･｡)" in text
    assert "INFO" in text and "ati.test" in text


def test_errors_are_recorded_with_traceback(tmp_path: Path):
    path = setup_logging(LoggingSection(console=False), tmp_path)

    try:
        raise ValueError("故意制造的错误")
    except ValueError:
        logging.getLogger("ati.test").exception("捕获到错误")

    text = read_log(path)
    assert "捕获到错误" in text
    assert "Traceback" in text
    assert "ValueError: 故意制造的错误" in text


def test_level_filtering(tmp_path: Path):
    path = setup_logging(LoggingSection(level="WARNING", console=False), tmp_path)
    logger = logging.getLogger("ati.test")

    logger.info("不应出现")
    logger.warning("应该出现")

    text = read_log(path)
    assert "不应出现" not in text
    assert "应该出现" in text


def test_setup_is_idempotent(tmp_path: Path):
    setup_logging(LoggingSection(console=False), tmp_path)
    path = setup_logging(LoggingSection(console=False), tmp_path)

    assert len(logging.getLogger("ati").handlers) == 1
    logging.getLogger("ati.test").info("只写一次")
    assert read_log(path).count("只写一次") == 1


def test_uncaught_exception_is_logged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(sys, "excepthook", sys.excepthook)
    monkeypatch.setattr(threading, "excepthook", threading.excepthook)
    path = setup_logging(LoggingSection(console=False), tmp_path)
    install_excepthook()

    try:
        raise RuntimeError("主线程崩溃")
    except RuntimeError:
        sys.excepthook(*sys.exc_info())

    def boom() -> None:
        raise RuntimeError("子线程崩溃")

    thread = threading.Thread(target=boom, name="worker-1")
    thread.start()
    thread.join()

    text = read_log(path)
    assert "CRITICAL" in text
    assert "RuntimeError: 主线程崩溃" in text
    assert "worker-1" in text and "RuntimeError: 子线程崩溃" in text
