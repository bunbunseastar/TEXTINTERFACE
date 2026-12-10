"""「设置」→「陪听歌」（P22，1.20.0）：总开关、几个数，现在在放什么、她晃没晃，以及「让她停下来」。做法见 ati/music。"""
from __future__ import annotations

from collections.abc import Callable

from pydantic import ValidationError
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (
    QCheckBox,
    QDoubleSpinBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from ati.music.service import MusicService
from ati.settings.manager import MusicSection

INTRO = (
    "打开以后，你用网易云音乐、QQ音乐或 Spotify 放歌时，她会知道在放什么（歌名、歌手），"
    "跟不跟着晃、怎么晃、说不说话由她自己决定，不是一放歌就动。\n"
    "读什么：Windows「媒体控制」里这三家报的歌名、歌手、在放还是暂停（锁屏和音量浮窗上显示歌名的那个）。"
    "别的软件（浏览器、视频网站……）报的不读；不替你切歌、暂停。"
    "有的版本（比如网易云 3.1）不往那里报，这时只读这三家自己程序的窗口标题（「歌名 - 歌手」），"
    "别的软件的窗口一概不看；窗口标题看不出在放还是暂停。"
    "她跟着晃的时候，还会读系统音量表的起伏（音量合成器里那根绿条，只是「现在有多响」，不录声音）来对拍子。"
    "这些都不存盘、不进日志。\n"
    "换歌时叫醒她一次算一次调用。她晃的时候你按住标题栏或边框就停；暂停、免打扰、她睡着时不晃。"
)
HEAR_INTRO = (
    "让她真的听（默认关）：有歌在放时，只录这三家播放器程序自己放出的声音——别的程序（语音通话、视频、游戏）"
    "和麦克风都录不到。声音只在内存里留最近 40 秒，不存文件、不进日志。用处：① 拍子改用真实的声音来对；"
    "② 在「模型配置」里给「听歌」选了能听声音的模型（比如 Gemini）时，一首歌听几段（每段几秒），"
    "这一小段声音会发给那个模型的服务，它写下听到了什么（曲风、速度、乐器、人声、听清的词），她看到的是它写的。"
    "每听一段是「听歌」模型的一次调用。要 Windows 10 2004 以后的版本。"
)
LOOK_UP_INTRO = (
    "查歌词和热评（默认关）：她想看时（look_up_song），把正在放的歌名、歌手发给网易云的网站，"
    "查这一首的歌词（有中文翻译的一起）和热评（只留内容和点赞数，不留评论人的名字）。不登录。"
    "歌名、歌手对得上才算找到；网易云上没有的歌（比如没版权、只有翻唱）会直说没找到。"
)

REFRESH_MS = 1000

CONTROL_INTRO = (
    "替你切歌、暂停（默认关）：只有她回你发来的话的那一轮能用（你叫她「切下一首」「先停一下」），她自己醒来时不行；"
    "你说一次话她最多按几下。现在只会切网易云音乐，按的是网易云自己的全局快捷键——"
    "网易云「设置」→「快捷键」里要勾着「启用全局快捷键」，键改过就把下面也改成一样的。"
    "按之前程序会查这个键确实有程序登记着（没开全局快捷键时不按，免得按到别的程序里），你正按着 Ctrl、Alt 这些键时也不按。"
)

_KEYS = (
    "enabled", "wake_on_change", "settle_seconds", "max_sway_px", "stop_after_pause_seconds",
    "hear", "listen_seconds", "listens_per_song", "max_listens_per_day", "look_up", "max_lookups_per_day",
    "control", "netease_next_key", "netease_previous_key", "netease_play_pause_key", "max_controls_per_message",
)


class MusicPage(QWidget):
    def __init__(
        self,
        service: MusicService,
        *,
        settings: Callable[[], MusicSection],
        defaults: MusicSection,
        save: Callable[[MusicSection], str | None],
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

        group = QGroupBox("设置")
        form = QFormLayout(group)
        self.enabled_box = QCheckBox("陪听歌（读这三家在放的歌名；她跟着晃时读音量起伏）")
        form.addRow(self.enabled_box)
        self.wake_box = QCheckBox("换歌时叫醒她一次（关掉就等她下次醒来时再看到在放什么）")
        form.addRow(self.wake_box)
        self.settle_box = QDoubleSpinBox()
        self.settle_box.setRange(0.0, 120.0)
        self.settle_box.setDecimals(0)
        self.settle_box.setSingleStep(5.0)
        self.settle_box.setSuffix(" 秒")
        form.addRow("一首歌放了多久才告诉她", self.settle_box)
        self.amplitude_box = QSpinBox()
        self.amplitude_box.setRange(4, 60)
        self.amplitude_box.setSuffix(" 像素")
        form.addRow("她晃的幅度最多", self.amplitude_box)
        self.pause_box = QDoubleSpinBox()
        self.pause_box.setRange(0.0, 60.0)
        self.pause_box.setDecimals(0)
        self.pause_box.setSuffix(" 秒")
        form.addRow("歌暂停了多久她就停下来", self.pause_box)
        hear_intro = QLabel(HEAR_INTRO)
        hear_intro.setWordWrap(True)
        form.addRow(hear_intro)
        self.hear_box = QCheckBox("让她真的听（录这三家播放器的声音，只在内存里）")
        form.addRow(self.hear_box)
        self.listen_seconds_box = QDoubleSpinBox()
        self.listen_seconds_box.setRange(5.0, 30.0)
        self.listen_seconds_box.setDecimals(0)
        self.listen_seconds_box.setSuffix(" 秒")
        form.addRow("每次听多久", self.listen_seconds_box)
        self.listens_box = QSpinBox()
        self.listens_box.setRange(0, 4)
        self.listens_box.setSuffix(" 段")
        self.listens_box.setToolTip("开头一段，以后大约每隔一分多钟一段。0 是只用声音对拍子，不交给模型听。")
        form.addRow("一首歌听几段（0 只对拍子）", self.listens_box)
        self.daily_box = QSpinBox()
        self.daily_box.setRange(0, 1000)
        self.daily_box.setSingleStep(10)
        self.daily_box.setSuffix(" 段")
        form.addRow("一天最多听几段", self.daily_box)
        look_up_intro = QLabel(LOOK_UP_INTRO)
        look_up_intro.setWordWrap(True)
        form.addRow(look_up_intro)
        self.look_up_box = QCheckBox("查歌词和热评（把在放的歌名、歌手发给网易云的网站）")
        form.addRow(self.look_up_box)
        self.lookups_box = QSpinBox()
        self.lookups_box.setRange(0, 500)
        self.lookups_box.setSuffix(" 次")
        form.addRow("一天最多查几次", self.lookups_box)
        control_intro = QLabel(CONTROL_INTRO)
        control_intro.setWordWrap(True)
        form.addRow(control_intro)
        self.control_box = QCheckBox("替你切歌、暂停（只在你叫她时；按网易云的全局快捷键）")
        form.addRow(self.control_box)
        self.next_key = QLineEdit()
        form.addRow("网易云「下一首」的键", self.next_key)
        self.previous_key = QLineEdit()
        form.addRow("网易云「上一首」的键", self.previous_key)
        self.play_pause_key = QLineEdit()
        form.addRow("网易云「播放/暂停」的键", self.play_pause_key)
        self.controls_box = QSpinBox()
        self.controls_box.setRange(1, 10)
        self.controls_box.setSuffix(" 下")
        form.addRow("你说一次话她最多按几下", self.controls_box)
        buttons = QHBoxLayout()
        self.save_button = QPushButton("保存")
        self.save_button.clicked.connect(self.save)
        self.reset_button = QPushButton("恢复 app.toml 里的设置")
        self.reset_button.clicked.connect(self.reset)
        buttons.addWidget(self.save_button)
        buttons.addWidget(self.reset_button)
        buttons.addStretch(1)
        form.addRow(buttons)
        layout.addWidget(group)

        now = QGroupBox("现在")
        now_layout = QVBoxLayout(now)
        self.now_label = QLabel()
        self.now_label.setWordWrap(True)
        now_layout.addWidget(self.now_label)
        stop_row = QHBoxLayout()
        self.stop_button = QPushButton("让她停下来（不晃了）")
        self.stop_button.clicked.connect(self.stop_swaying)
        stop_row.addWidget(self.stop_button)
        stop_row.addStretch(1)
        now_layout.addLayout(stop_row)
        layout.addWidget(now)

        taste = QGroupBox("她对歌的看法（她自己记的）")
        taste_layout = QVBoxLayout(taste)
        self.taste_label = QLabel()
        self.taste_label.setWordWrap(True)
        taste_layout.addWidget(self.taste_label)
        layout.addWidget(taste)
        layout.addStretch(1)

        self.load(settings())
        # 只在这一页显示着时跟着刷新（1.29.0：页面藏着、程序已经退出时不再去读已经关上的记忆库）
        service.changed.connect(self._refresh_if_shown)
        self._timer = QTimer(self)
        self._timer.setInterval(REFRESH_MS)
        self._timer.timeout.connect(self._refresh_if_shown)
        self._timer.start()

    def load(self, section: MusicSection) -> None:
        self.enabled_box.setChecked(section.enabled)
        self.wake_box.setChecked(section.wake_on_change)
        self.settle_box.setValue(section.settle_seconds)
        self.amplitude_box.setValue(section.max_sway_px)
        self.pause_box.setValue(section.stop_after_pause_seconds)
        self.hear_box.setChecked(section.hear)
        self.listen_seconds_box.setValue(section.listen_seconds)
        self.listens_box.setValue(section.listens_per_song)
        self.daily_box.setValue(section.max_listens_per_day)
        self.look_up_box.setChecked(section.look_up)
        self.lookups_box.setValue(section.max_lookups_per_day)
        self.control_box.setChecked(section.control)
        self.next_key.setText(section.netease_next_key)
        self.previous_key.setText(section.netease_previous_key)
        self.play_pause_key.setText(section.netease_play_pause_key)
        self.controls_box.setValue(section.max_controls_per_message)
        self.refresh()

    def chosen(self) -> MusicSection:
        """页面上选的。快捷键写得不对时抛 ValueError（说明哪里不对）。"""
        current = self._settings()
        update = {
            "enabled": self.enabled_box.isChecked(),
            "wake_on_change": self.wake_box.isChecked(),
            "settle_seconds": float(self.settle_box.value()),
            "max_sway_px": self.amplitude_box.value(),
            "stop_after_pause_seconds": float(self.pause_box.value()),
            "hear": self.hear_box.isChecked(),
            "listen_seconds": float(self.listen_seconds_box.value()),
            "listens_per_song": self.listens_box.value(),
            "max_listens_per_day": self.daily_box.value(),
            "look_up": self.look_up_box.isChecked(),
            "max_lookups_per_day": self.lookups_box.value(),
            "control": self.control_box.isChecked(),
            "netease_next_key": self.next_key.text().strip(),
            "netease_previous_key": self.previous_key.text().strip(),
            "netease_play_pause_key": self.play_pause_key.text().strip(),
            "max_controls_per_message": self.controls_box.value(),
        }
        try:
            return MusicSection.model_validate({**current.model_dump(), **update})
        except ValidationError as exc:
            messages = [str(error.get("msg", "")).removeprefix("Value error, ") for error in exc.errors()]
            raise ValueError("；".join(messages)) from None

    def save(self) -> None:
        try:
            chosen = self.chosen()
        except ValueError as exc:
            QMessageBox.warning(self, "陪听歌", f"没保存：{exc}")
            return
        problem = self._save(chosen)
        if problem:
            QMessageBox.warning(self, "陪听歌", problem)
        self.refresh()

    def reset(self) -> None:
        self.load(self._settings().model_copy(update={key: getattr(self._defaults, key) for key in _KEYS}))

    def stop_swaying(self) -> None:
        self._service.user_stop_swaying()
        self.refresh()

    def _refresh_if_shown(self) -> None:
        if self.isVisible():
            self.refresh()

    def showEvent(self, event) -> None:  # noqa: N802 - Qt 的名字
        """切到这一页时读一遍最新的。"""
        super().showEvent(event)
        self.refresh()

    def refresh(self) -> None:
        self.now_label.setText(self._service.describe_for_user())
        self.stop_button.setEnabled(self._service.stage.is_swaying)
        self.taste_label.setText(self._service.taste_for_user())
