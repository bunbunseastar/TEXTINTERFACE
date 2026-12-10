"""填表格的工具（1.19.3 起）：填完表格要能照常重画。

1.28.1：「她的变化」页在显示出来时刷新表格；切换「设置」的页时 Qt 正暂停着整页的重画，
填表格的工具把这个「暂停」当成表格原来的样子记下、填完又设回去，表格从此不再重画，留着上一页的样子（用户报告）。
"""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLabel, QTableWidget, QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget

from ati.dev.table_fill import filling


class FillsWhenShown(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.table = QTableWidget(0, 2)
        QVBoxLayout(self).addWidget(self.table)
        self.paused_while_filling = None

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self.paused_while_filling = not self.table.updatesEnabled()
        with filling(self.table):
            self.table.setRowCount(1)
            self.table.setItem(0, 0, QTableWidgetItem("一"))


def test_table_still_repaints_after_filling_while_the_tab_switches(qapp):
    tabs = QTabWidget()
    tabs.addTab(QLabel("前一页"), "前一页")
    page = FillsWhenShown()
    tabs.addTab(page, "她的变化")
    tabs.show()
    qapp.processEvents()
    tabs.setCurrentIndex(1)
    qapp.processEvents()
    assert page.paused_while_filling  # 切页时 Qt 确实暂停着重画（这就是出问题的条件）
    assert page.table.updatesEnabled()
    assert not page.table.testAttribute(Qt.WidgetAttribute.WA_ForceUpdatesDisabled)
    tabs.close()


def test_filling_keeps_a_table_the_program_paused_itself(qapp):
    table = QTableWidget(0, 1)
    table.setUpdatesEnabled(False)
    with filling(table):
        table.setRowCount(2)
    assert not table.updatesEnabled()
    table.setUpdatesEnabled(True)
    with filling(table):
        table.setRowCount(3)
    assert table.updatesEnabled()
