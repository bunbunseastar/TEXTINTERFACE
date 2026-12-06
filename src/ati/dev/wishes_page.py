"""「设置」窗口里的「她想要的」页（P16）：她要过的东西、给了没有、收到了什么；打开工作区的文件夹；不给。"""
from __future__ import annotations

import datetime as dt

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ati.wishes.service import RECEIVED, STATUS_TEXT, WishService, human_size

COLUMNS = ("编号", "什么时候", "想要什么", "为什么", "现在", "收到的 / 原因")


def intro_text(service: WishService) -> str:
    return (
        f"她用「向用户要东西」说想要什么，就记在这里，程序在工作区「{RECEIVED}」文件夹里给每一件建一个文件夹"
        f"（例如「{RECEIVED}\\3 一张猫的照片」）。把东西（文件）放进那个文件夹，就算给了她，程序会叫醒她，告诉她收到了什么。"
        "不想给，选中那一件点「不给…」，可以写一句原因，她同样会知道。"
        f"直接放在「{RECEIVED}」里的文件，也会告诉她。她现在还打不开文件看内容（以后开放工作区时才能看）。"
        f"\n工作区：{service.workspace}"
    )


class WishesPage(QWidget):
    def __init__(self, service: WishService, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.service = service
        layout = QVBoxLayout(self)
        self.intro = QLabel(intro_text(service))
        self.intro.setWordWrap(True)
        self.intro.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.intro)
        if service.problem:
            problem = QLabel(service.problem)
            problem.setWordWrap(True)
            problem.setStyleSheet("color: #c04040;")
            layout.addWidget(problem)

        buttons = QHBoxLayout()
        self.open_received_button = QPushButton(f"打开「{RECEIVED}」文件夹")
        self.open_received_button.clicked.connect(lambda: self._open(self.service.received_dir))
        buttons.addWidget(self.open_received_button)
        self.open_wish_button = QPushButton("打开这一件的文件夹")
        self.open_wish_button.clicked.connect(lambda: self.open_selected_folder())
        buttons.addWidget(self.open_wish_button)
        self.decline_button = QPushButton("不给…")
        self.decline_button.clicked.connect(lambda: self.decline_selected())
        buttons.addWidget(self.decline_button)
        self.check_button = QPushButton("现在看一下有没有新文件")
        self.check_button.setToolTip("程序会自己发现放进来的文件；想马上让她知道可以点这个")
        self.check_button.clicked.connect(lambda: self.service.scan())
        buttons.addWidget(self.check_button)
        buttons.addStretch(1)
        layout.addLayout(buttons)

        self.table = QTableWidget(0, len(COLUMNS))
        self.table.setHorizontalHeaderLabels(COLUMNS)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.verticalHeader().setVisible(False)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.table.setMinimumHeight(260)
        self.table.itemSelectionChanged.connect(self._update_buttons)
        self.table.cellDoubleClicked.connect(lambda _row, _column: self.open_selected_folder())
        layout.addWidget(self.table, 1)

        service.changed.connect(self.refresh)
        self.refresh()

    def refresh(self) -> None:
        rows = self.service.wishes()
        self.table.setRowCount(len(rows))
        for index, row in enumerate(rows):
            if row["status"] == "given":
                answer = "、".join(f"{f['path'].partition('/')[2]}（{human_size(f['size'])}）" for f in row["files"])
            else:
                answer = row["answer"]
            values = (
                str(row["id"]),
                dt.datetime.fromtimestamp(row["at"]).strftime("%m-%d %H:%M"),
                row["item"],
                row["why"],
                STATUS_TEXT.get(row["status"], row["status"]),
                answer,
            )
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setData(Qt.ItemDataRole.UserRole, row["id"])
                if column in (2, 3, 5):
                    item.setToolTip(value)
                self.table.setItem(index, column, item)
        self._update_buttons()

    def selected_id(self) -> int | None:
        rows = self.table.selectionModel().selectedRows()
        if not rows:
            return None
        item = self.table.item(rows[0].row(), 0)
        return int(item.data(Qt.ItemDataRole.UserRole)) if item is not None else None

    def _update_buttons(self) -> None:
        wish_id = self.selected_id()
        wish = self.service.get(wish_id) if wish_id is not None else None
        self.open_wish_button.setEnabled(wish is not None)
        self.decline_button.setEnabled(wish is not None and wish["status"] == "open")

    def open_selected_folder(self) -> None:
        wish_id = self.selected_id()
        folder = self.service.folder_of(wish_id) if wish_id is not None else None
        if folder is not None:
            folder.mkdir(parents=True, exist_ok=True)
            self._open(folder)

    def decline_selected(self, *, reason: str | None = None) -> None:
        wish_id = self.selected_id()
        if wish_id is None:
            return
        wish = self.service.get(wish_id)
        if wish is None or wish["status"] != "open":
            return
        if reason is None:
            text, ok = QInputDialog.getText(
                self, "不给", f"不给她「{wish['item']}」。想说一句原因吗？（可以不写，她会知道你说不给）"
            )
            if not ok:
                return
            reason = text
        self.service.decline(wish_id, reason)

    @staticmethod
    def _open(path) -> None:
        path.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))
