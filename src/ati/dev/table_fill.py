"""一次填满一张表格（1.19.3）。

「设置」里的表格，列宽大多设成「按内容」（ResizeToContents）。这样设的列，每放进一格，Qt 都要把整列重新量一遍：
几百行的表一填就是几十万次测量，表格在屏幕上显示着时尤其慢（几百条记忆能卡上两分钟）。
填之前先把列宽定住、暂停重画，填完再改回去：整张表只量一遍。

1.28.1：恢复重画时看的是「表格自己有没有被设成暂停」（WA_ForceUpdatesDisabled），不是 updatesEnabled()。
切换「设置」的页时 Qt 会暂停整页的重画、在这期间显示新的一页；页面在显示时填表格，updatesEnabled() 读到的是
这个暂时的「暂停」，以前照着它设回去，表格就再也不重画，留着上一页的样子（「她的变化」，用户报告）。

1.32.0：定列宽时只量前 MEASURED_ROWS 行。五百条记忆整张量一遍要 0.1 秒以上，窗口每变一次大小又量一遍。
"""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QHeaderView, QTableWidget


#: 按内容定列宽时最多量多少行
MEASURED_ROWS = 100


@contextmanager
def filling(table: QTableWidget) -> Iterator[QTableWidget]:
    """with filling(table): 里面照常 setRowCount、setItem。出了 with，列宽、排序、重画都恢复原样。"""
    header = table.horizontalHeader()
    header.setResizeContentsPrecision(MEASURED_ROWS)
    modes = [header.sectionResizeMode(column) for column in range(header.count())]
    sorting = table.isSortingEnabled()
    # 表格自己被设成暂停重画了没有（不算从上一层带下来的暂时暂停）
    paused = table.testAttribute(Qt.WidgetAttribute.WA_ForceUpdatesDisabled)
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
        table.setUpdatesEnabled(not paused)
