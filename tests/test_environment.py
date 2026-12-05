"""基础环境检查：确认技术栈中的依赖在本机可用。"""
from __future__ import annotations

import sqlite3
import sys


def test_python_version():
    assert sys.version_info >= (3, 12)


def test_pyside6_importable():
    from PySide6 import QtCore, QtGui, QtWidgets  # noqa: F401

    assert QtCore.qVersion().startswith("6.")


def test_pydantic_v2():
    import pydantic

    assert pydantic.VERSION.startswith("2.")


def test_sqlite_with_fts5():
    """Phase 5 的全文检索依赖 SQLite FTS5，提前确认本机可用。"""
    conn = sqlite3.connect(":memory:")
    try:
        conn.execute("CREATE VIRTUAL TABLE t USING fts5(content)")
        conn.execute("INSERT INTO t(content) VALUES ('hello world')")
        rows = conn.execute("SELECT content FROM t WHERE t MATCH 'hello'").fetchall()
    finally:
        conn.close()
    assert rows == [("hello world",)]
