"""「设置」→「运动感知」（P18，1.14.0）：开关、几个参数，以及她现在身上的感觉。做法见 body/sensation.py。"""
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

from ati.settings.manager import MotionSection

INTRO = (
    "窗口被按、被拖、被晃、被甩之后，她身上会留下感觉：按住的地方压感慢慢往上涨，往旁边扩散，松开后慢慢退；"
    "被晃会晕一阵，被拖会有余劲。她每次想事情时看到的是「你身上的感觉」这样一段话，不是坐标和数字。"
    "按住窗口某处一会儿再松开，会叫醒她一次（算一次调用）。标题栏和边框上的按住只在 Windows 上读得到。"
)

REFRESH_MS = 1000

_KEYS = ("enabled", "glide", "heavy_drag", "glow", "wake_mid_drag", "long_press_seconds", "mid_drag_seconds",
         "pressure_half_life", "dizzy_half_life", "glide_max_px", "drag_weight")


class MotionPage(QWidget):
    def __init__(
        self,
        *,
        settings: Callable[[], MotionSection],
        defaults: MotionSection,
        save: Callable[[MotionSection], str | None],
        describe: Callable[[], str],
    ) -> None:
        super().__init__()
        self._settings = settings
        self._defaults = defaults
        self._save = save
        self._describe = describe

        layout = QVBoxLayout(self)
        intro = QLabel(INTRO)
        intro.setWordWrap(True)
        layout.addWidget(intro)

        group = QGroupBox("开关")
        form = QFormLayout(group)
        self.enabled_box = QCheckBox("运动感知（关掉就只有原来的挪了、晃了、缩放了、连点了）")
        self.glide_box = QCheckBox("甩出去会滑：快速拖着标题栏松手，窗口顺着滑一段再停")
        self.heavy_box = QCheckBox("拖着有分量：拖动时窗口稍微落后于鼠标（Windows）")
        self.glow_box = QCheckBox("按住的地方发光")
        self.mid_drag_box = QCheckBox("拖到一半就叫醒她一次（每次拖动最多一次，多花调用）")
        for box in (self.enabled_box, self.glide_box, self.heavy_box, self.glow_box, self.mid_drag_box):
            form.addRow(box)
        layout.addWidget(group)

        numbers = QGroupBox("参数")
        grid = QFormLayout(numbers)
        self.long_press_box = _double(0.5, 30.0, 0.5, " 秒")
        grid.addRow("按住多久松开才叫醒她", self.long_press_box)
        self.mid_drag_seconds_box = _double(1.0, 60.0, 1.0, " 秒")
        grid.addRow("拖多久算「拖到一半」", self.mid_drag_seconds_box)
        self.pressure_box = _double(2.0, 600.0, 5.0, " 秒")
        grid.addRow("压感减半要多久", self.pressure_box)
        self.dizzy_box = _double(2.0, 600.0, 5.0, " 秒")
        grid.addRow("晕减半要多久", self.dizzy_box)
        self.glide_max_box = QSpinBox()
        self.glide_max_box.setRange(0, 2000)
        self.glide_max_box.setSingleStep(50)
        self.glide_max_box.setSuffix(" 像素")
        grid.addRow("最多滑多远", self.glide_max_box)
        self.weight_box = _double(0.0, 0.8, 0.05, "")
        self.weight_box.setToolTip("0 是跟手，越大越沉")
        grid.addRow("拖着的分量", self.weight_box)
        buttons = QHBoxLayout()
        self.save_button = QPushButton("保存")
        self.save_button.clicked.connect(self.save)
        self.reset_button = QPushButton("恢复 app.toml 里的设置")
        self.reset_button.clicked.connect(self.reset)
        buttons.addWidget(self.save_button)
        buttons.addWidget(self.reset_button)
        buttons.addStretch(1)
        grid.addRow(buttons)
        layout.addWidget(numbers)

        now = QGroupBox("她现在身上的感觉（她下次想事情时看到的）")
        now_layout = QVBoxLayout(now)
        self.feel_label = QLabel()
        self.feel_label.setWordWrap(True)
        now_layout.addWidget(self.feel_label)
        layout.addWidget(now, 1)

        self.load(settings())
        self._timer = QTimer(self)
        self._timer.setInterval(REFRESH_MS)
        self._timer.timeout.connect(self.refresh)

    def showEvent(self, event) -> None:  # noqa: N802 - Qt 的名字
        super().showEvent(event)
        self.refresh()
        self._timer.start()  # 看得见时才定时刷新

    def hideEvent(self, event) -> None:  # noqa: N802
        super().hideEvent(event)
        self._timer.stop()

    def load(self, section: MotionSection) -> None:
        self.enabled_box.setChecked(section.enabled)
        self.glide_box.setChecked(section.glide)
        self.heavy_box.setChecked(section.heavy_drag)
        self.glow_box.setChecked(section.glow)
        self.mid_drag_box.setChecked(section.wake_mid_drag)
        self.long_press_box.setValue(section.long_press_seconds)
        self.mid_drag_seconds_box.setValue(section.mid_drag_seconds)
        self.pressure_box.setValue(section.pressure_half_life)
        self.dizzy_box.setValue(section.dizzy_half_life)
        self.glide_max_box.setValue(section.glide_max_px)
        self.weight_box.setValue(section.drag_weight)
        self.refresh()

    def chosen(self) -> MotionSection:
        return self._settings().model_copy(update={
            "enabled": self.enabled_box.isChecked(),
            "glide": self.glide_box.isChecked(),
            "heavy_drag": self.heavy_box.isChecked(),
            "glow": self.glow_box.isChecked(),
            "wake_mid_drag": self.mid_drag_box.isChecked(),
            "long_press_seconds": self.long_press_box.value(),
            "mid_drag_seconds": self.mid_drag_seconds_box.value(),
            "pressure_half_life": self.pressure_box.value(),
            "dizzy_half_life": self.dizzy_box.value(),
            "glide_max_px": self.glide_max_box.value(),
            "drag_weight": round(self.weight_box.value(), 2),
        })

    def save(self) -> None:
        problem = self._save(self.chosen())
        if problem:
            QMessageBox.warning(self, "运动感知", problem)
        self.refresh()

    def reset(self) -> None:
        self.load(self._settings().model_copy(update={key: getattr(self._defaults, key) for key in _KEYS}))

    def refresh(self) -> None:
        if not self._settings().enabled:
            self.feel_label.setText("运动感知关着。")
            return
        self.feel_label.setText(self._describe() or "现在没什么感觉。")


def _double(low: float, high: float, step: float, suffix: str) -> QDoubleSpinBox:
    box = QDoubleSpinBox()
    box.setRange(low, high)
    box.setSingleStep(step)
    box.setDecimals(2 if high <= 1 else 1)
    box.setSuffix(suffix)
    return box
