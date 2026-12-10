"""一次填满一张表格（1.19.3）。

「设置」里的表格，列宽大多设成「按内容」（ResizeToContents）。这样设的列，每放进一格，Qt 都要把整列重新量一遍：
几百行的表一填就是几十万次测量，表格在屏幕上显示着时尤其慢（几百条记忆能卡上两分钟）。
填之前先把列宽定住、暂停重画，填完再改回去：整张表只量一遍。
"""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from PySide6.QtWidgets import QHeaderView, QTableWidget


@contextmanager
def filling(table: QTableWidget) -> Iterator[QTableWidget]:
    """with filling(table): 里面照常 setRowCount、setItem。出了 with，列宽、排序、重画都恢复原样。"""
    header = table.horizontalHeader()
    modes = [header.sectionResizeMode(column) for column in range(header.count())]
    sorting = table.isSortingEnabled()
    updates = table.updatesEnabled()
    table.setUpdatesEnabled(False)
    table.setSortingEnabled(False)
    for column, mode in enumerate(modes):
        if mode == QHeaderView.ResizeMode.ResizeToContents:
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.Fixed)
    try:
        yield table
    finally:
        for column, mode in enumerate(modes):
            if mode == QHeaderView.ResizeMode.ResizeToContents:
                header.setSectionResizeMode(column, mode)
        table.setSortingEnabled(sorting)
        table.setUpdatesEnabled(updates)
