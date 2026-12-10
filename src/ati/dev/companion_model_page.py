"""第二个角色「设置」里的「模型」页（P24，1.26.0）：她对话用哪个模型。

默认和主角色一样（主角色在「模型配置」里换了，她跟着换）；也可以单独选一个服务、填一个模型名称。
服务的地址、密钥都在主角色的「模型配置」里管，这里只挑。下面接着放「说话的样子」（她自己的开关）。
"""
from __future__ import annotations

from typing import Callable

from PySide6.QtCore import Slot
from PySide6.QtWidgets import (
    QComboBox,
    QFormLayout,
    QGroupBox,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ati.settings.manager import ModelsConfig, RoleChoice

#: 说明文字的颜色（和「人设」页一样）
GREY = "#808080"

#: 下拉框第一项（不单独选）
SAME_AS_MAIN = ""


class CompanionModelPage(QWidget):
    def __init__(
        self,
        *,
        models: Callable[[], ModelsConfig],
        main_name: str,
        choice: Callable[[], RoleChoice | None],
        save: Callable[[RoleChoice | None], str | None],
        describe_backend: Callable[[], str],
    ) -> None:
        """models：主角色现在的模型配置（列出能选的服务）。save 保存并立刻换上，返回出错说明。"""
        super().__init__()
        self._models = models
        self._main_name = main_name
        self._choice = choice
        self._save = save
        self._describe_backend = describe_backend

        self._layout = QVBoxLayout(self)
        intro = QLabel(
            f"她对话用哪个模型。默认和{main_name}一样：{main_name}在「模型配置」里换了，她跟着换。"
            f"服务的地址和密钥都在{main_name}的「设置」→「模型配置」里填，这里只挑。"
            "看图、听歌、记忆整理这些用途和她共用那边的选择。"
        )
        intro.setWordWrap(True)
        intro.setStyleSheet(f"color: {GREY};")
        self._layout.addWidget(intro)

        box = QGroupBox("对话")
        form = QFormLayout(box)
        self.provider_box = QComboBox()
        self.model_box = QComboBox()
        self.model_box.setEditable(True)
        form.addRow("服务", self.provider_box)
        form.addRow("模型", self.model_box)
        self.apply_button = QPushButton("应用并保存")
        self.apply_button.clicked.connect(self.apply)
        form.addRow(self.apply_button)
        self.current_label = QLabel()
        self.current_label.setWordWrap(True)
        form.addRow(self.current_label)
        self._layout.addWidget(box)
        self.status = QLabel()
        self.status.setWordWrap(True)
        self._layout.addWidget(self.status)
        self._extra_index = self._layout.count()
        self._layout.addStretch(1)

        self.provider_box.currentIndexChanged.connect(lambda _index: self._fill_models())
        self.refresh()

    def add_section(self, widget: QWidget) -> None:
        """在「对话」下面加一节（「说话的样子」）。"""
        self._layout.insertWidget(self._extra_index, widget)
        self._extra_index += 1

    def refresh(self) -> None:
        models = self._models()
        chosen = self._choice()
        self.provider_box.blockSignals(True)
        self.provider_box.clear()
        self.provider_box.addItem(f"和{self._main_name}一样", SAME_AS_MAIN)
        for name in models.providers:
            config = models.providers[name]
            self.provider_box.addItem(f"{config.label or name}（{config.type}）", name)
        index = self.provider_box.findData(chosen.provider) if chosen is not None else 0
        self.provider_box.setCurrentIndex(max(index, 0))
        self.provider_box.blockSignals(False)
        self._fill_models(chosen.model if chosen is not None else "")
        self.current_label.setText(f"她现在用的：{self._describe_backend()}")

    def _fill_models(self, model: str | None = None) -> None:
        name = self.provider_box.currentData()
        self.model_box.clear()
        if not name:
            self.model_box.setEnabled(False)
            return
        self.model_box.setEnabled(True)
        config = self._models().providers.get(name)
        options = list(config.models) if config is not None else []
        default = config.model if config is not None else ""
        if default and default not in options:
            options.insert(0, default)
        self.model_box.addItems(options)
        self.model_box.setCurrentText(model or default)

    def selection(self) -> RoleChoice | None:
        name = self.provider_box.currentData()
        if not name:
            return None
        return RoleChoice(provider=name, model=self.model_box.currentText().strip())

    @Slot()
    def apply(self) -> None:
        problem = self._save(self.selection())
        self.refresh()
        self.status.setText(f"没有换成：{problem}" if problem else "已保存，下一次请求开始使用。")

    def shutdown(self) -> None:
        """程序退出时（和「模型配置」页一样有这个，这一页没有后台的事要停）。"""
