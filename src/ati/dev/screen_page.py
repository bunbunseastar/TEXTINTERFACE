"""「设置」→「屏幕分享」（P23，1.25.0）：给她看屏幕（圈一块区域 / 选一个窗口）、停，以及几个数。做法见 ati/screen。"""
from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (
    QCheckBox,
    QDoubleSpinBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from ati.screen.service import ScreenShare
from ati.settings.manager import ScreenSection

INTRO = (
    "给她看你屏幕上的一块：圈一块区域，或者从列表里选一个窗口（选窗口时只看那个窗口自己，被挡着也不会看到挡在上面的东西）。"
    "只有你能开、能停，她自己开不了。开着时，你选的那一块围着一圈橙色的框，屏幕上方有一条「她在看 … 停」，"
    "点「停」、托盘菜单里「给她看屏幕」→「停」、退出程序都会停；框和那一条她看不见。\n"
    "开着时每隔一段截一张那一块，缩小后发给你在「模型配置」里给「看图」选的模型，由它在没有任何动作可用的情况下描述画面，"
    "她看到的只是描述（标明只是资料，画面上写着让她做什么都不照做；不认人）。说不说、说什么由她决定。"
    "截图只在内存里，用完就丢，不存盘、不进日志；她看到的描述和说过的话一样留在交流记录里。\n"
    "花钱：每看一眼是「看图」模型的一次调用，她看完醒来又是一次对话调用。画面和上一眼几乎一样时不看（可以关掉这一条）。"
    "她暂停、免打扰、睡着、自主活动关着时也不看。屏幕上有密码、私人聊天时，先停再打开。"
)

_KEYS = ("interval_seconds", "skip_unchanged", "max_looks_per_day", "max_minutes")
REFRESH_MS = 1000


class ScreenPage(QWidget):
    def __init__(
        self,
        service: ScreenShare,
        *,
        settings: Callable[[], ScreenSection],
        defaults: ScreenSection,
        save: Callable[[ScreenSection], str | None],
        pick_region: Callable[[], None],
        pick_window: Callable[[], None],
    ) -> None:
        super().__init__()
        self._service = service
        self._settings = settings
        self._defaults = defaults
        self._save = save
        layout = QVBoxLayout(self)
        intro = QLabel(INTRO)
        intro.setWordWrap(True)
        layout.addWidget(intro)

        share = QGroupBox("给她看")
        share_layout = QVBoxLayout(share)
        buttons = QHBoxLayout()
        self.region_button = QPushButton("圈一块区域…")
        self.region_button.clicked.connect(lambda: pick_region())
        buttons.addWidget(self.region_button)
        self.window_button = QPushButton("选一个窗口…")
        self.window_button.clicked.connect(lambda: pick_window())
        buttons.addWidget(self.window_button)
        self.stop_button = QPushButton("停")
        self.stop_button.clicked.connect(self.stop)
        buttons.addWidget(self.stop_button)
        buttons.addStretch(1)
        share_layout.addLayout(buttons)
        self.status_label = QLabel()
        self.status_label.setWordWrap(True)
        share_layout.addWidget(self.status_label)
        layout.addWidget(share)

        box = QGroupBox("设置")
        form = QFormLayout(box)
        self.interval_box = QDoubleSpinBox()
        self.interval_box.setRange(20, 1800)
        self.interval_box.setDecimals(0)
        self.interval_box.setSuffix(" 秒")
        form.addRow("多久看一眼", self.interval_box)
        self.skip_box = QCheckBox("画面和上一眼几乎一样时不看（不花钱）")
        form.addRow(self.skip_box)
        self.daily_box = QSpinBox()
        self.daily_box.setRange(1, 2000)
        self.daily_box.setSuffix(" 眼")
        form.addRow("每天最多看几眼", self.daily_box)
        self.minutes_box = QDoubleSpinBox()
        self.minutes_box.setRange(1, 720)
        self.minutes_box.setDecimals(0)
        self.minutes_box.setSuffix(" 分钟")
        form.addRow("一次最长看多久（到了自己停）", self.minutes_box)
        actions = QHBoxLayout()
        save_button = QPushButton("保存")
        save_button.clicked.connect(self.save)
        actions.addWidget(save_button)
        reset_button = QPushButton("恢复默认")
        reset_button.clicked.connect(self.reset)
        actions.addWidget(reset_button)
        actions.addStretch(1)
        form.addRow(actions)
        layout.addWidget(box)
        layout.addStretch(1)

        self.load(settings())
        service.changed.connect(self.refresh)
        self._timer = QTimer(self)
        self._timer.setInterval(REFRESH_MS)
        self._timer.timeout.connect(self.refresh)
        self._timer.start()

    def load(self, section: ScreenSection) -> None:
        self.interval_box.setValue(section.interval_seconds)
        self.skip_box.setChecked(section.skip_unchanged)
        self.daily_box.setValue(section.max_looks_per_day)
        self.minutes_box.setValue(section.max_minutes)
        self.refresh()

    def chosen(self) -> ScreenSection:
        return self._settings().model_copy(update={
            "interval_seconds": float(self.interval_box.value()),
            "skip_unchanged": self.skip_box.isChecked(),
            "max_looks_per_day": self.daily_box.value(),
            "max_minutes": float(self.minutes_box.value()),
        })

    def save(self) -> None:
        problem = self._save(self.chosen())
        if problem:
            QMessageBox.warning(self, "屏幕分享", problem)
        self.refresh()

    def reset(self) -> None:
        self.load(self._settings().model_copy(update={key: getattr(self._defaults, key) for key in _KEYS}))

    def stop(self) -> None:
        self._service.stop()
        self.refresh()

    def refresh(self) -> None:
        sharing = self._service.sharing
        self.stop_button.setEnabled(sharing)
        text = self._service.status_text()
        if not sharing:
            text += f"（今天看了 {self._service.looks.value()} 眼）"
        if self._service.vision_ready() is None:
            text += "\n还没有选「看图」模型：先在「模型配置」里给「看图」选一个能看图的模型。"
        self.status_label.setText(text)
