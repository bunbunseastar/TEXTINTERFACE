"""「模型配置」页里的「去 AI 腔」（1.13.0）：对话现在用的模型开不开、门槛、重说、改标点。见 core/plain_talk.py。"""
from __future__ import annotations

from collections.abc import Callable

from PySide6.QtWidgets import QCheckBox, QDoubleSpinBox, QFormLayout, QGroupBox, QLabel, QMessageBox

from ati.core.plain_talk import is_domestic, model_key
from ati.settings.manager import PlainTalkSection

INTRO = (
    "有些模型（多是国产模型）说话有一股「AI 腔」：冒号、破折号、句子太工整、金句、对仗、括号里写动作、客服腔、"
    "书面词、播报自己在干什么、解释过头。开着的时候：系统提示词最后加上「说话的样子」（在「提示词」页可以改），"
    "程序在她的话显示之前查一遍，毛病多就把毛病告诉她、让她自己重说一次（多一次调用），两次里用毛病少的。"
    "好模型用不着，关掉就行。按模型分开记：没设过的，国产模型默认开，其他默认关。"
)


class PlainTalkBox(QGroupBox):
    def __init__(
        self,
        *,
        settings: Callable[[], PlainTalkSection],
        chat_model: Callable[[], tuple[str, str]],
        is_on: Callable[[str, str], bool],
        save: Callable[[PlainTalkSection], str | None],
    ) -> None:
        super().__init__("去 AI 腔（她说话的样子）")
        self._settings = settings
        self._chat_model = chat_model
        self._is_on = is_on
        self._save = save
        self._loading = False
        form = QFormLayout(self)
        intro = QLabel(INTRO)
        intro.setWordWrap(True)
        intro.setStyleSheet("color: gray")
        form.addRow(intro)
        self.model_label = QLabel()
        self.model_label.setWordWrap(True)
        form.addRow("对话现在用", self.model_label)
        self.on_box = QCheckBox("这个模型去 AI 腔")
        form.addRow(self.on_box)
        self.redo_box = QCheckBox("毛病多的时候让她重说一次（多一次调用）")
        form.addRow(self.redo_box)
        self.threshold_box = QDoubleSpinBox()
        self.threshold_box.setRange(0.5, 50.0)
        self.threshold_box.setSingleStep(0.5)
        self.threshold_box.setToolTip("冒号 1 分、破折号 1.5 分、「不是…是…」2 分、括号里的动作 1.5 分、客服腔 2 分……加起来到这个数就让她重说")
        form.addRow("到多少分让她重说", self.threshold_box)
        self.punct_box = QCheckBox("显示之前把破折号换成逗号（只改标点）")
        form.addRow(self.punct_box)
        self.others_label = QLabel()
        self.others_label.setWordWrap(True)
        self.others_label.setStyleSheet("color: gray")
        form.addRow(self.others_label)
        self.on_box.toggled.connect(lambda _on: self.store())
        self.redo_box.toggled.connect(lambda _on: self.store())
        self.punct_box.toggled.connect(lambda _on: self.store())
        self.threshold_box.editingFinished.connect(self.store)
        self.refresh()

    def refresh(self) -> None:
        self._loading = True
        try:
            settings = self._settings()
            provider, model = self._chat_model()
            key = model_key(provider, model)
            default = "国产模型，默认开" if is_domestic(provider, model) else "默认关"
            set_by_user = key in settings.models
            self.model_label.setText(f"{key}（{'你设过' if set_by_user else default}）")
            self.on_box.setEnabled(provider != "mock")
            self.on_box.setChecked(self._is_on(provider, model))
            self.redo_box.setChecked(settings.redo)
            self.threshold_box.setValue(settings.threshold)
            self.punct_box.setChecked(settings.fix_punctuation)
            others = [f"{name}：{'开' if on else '关'}" for name, on in sorted(settings.models.items()) if name != key]
            self.others_label.setText("别的模型你设过的：" + "；".join(others) if others else "")
        finally:
            self._loading = False

    def chosen(self) -> PlainTalkSection:
        settings = self._settings()
        provider, model = self._chat_model()
        models = dict(settings.models)
        key = model_key(provider, model)
        on = self.on_box.isChecked()
        # 只改了门槛之类、开关还是默认的：不把这个模型记成「你设过」
        if key in models or on != (provider != "mock" and is_domestic(provider, model)):
            models[key] = on
        return settings.model_copy(update={
            "models": models, "redo": self.redo_box.isChecked(), "threshold": self.threshold_box.value(),
            "fix_punctuation": self.punct_box.isChecked(),
        })

    def store(self) -> None:
        if self._loading:
            return
        problem = self._save(self.chosen())
        if problem:
            QMessageBox.warning(self, "去 AI 腔", problem)
        self.refresh()

    def showEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().showEvent(event)
        self.refresh()
