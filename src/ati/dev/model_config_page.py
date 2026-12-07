"""「模型配置」界面：填密钥，给程序里每一项需要模型的用途分别选择服务和模型。

这是给用户用的工具，不是角色的一部分，角色碰不到这里的任何东西。

保存在哪里：
- 密钥只写进数据文件夹（默认是「文档」里的 Augustine 文件夹）中的 .env（不进版本库，不进日志，界面上也只显示最后 4 位）；
- 每项用途的选择和改过的接口地址写进 <数据目录>/model_choices.toml；
- config/models.toml 不会被改动。

「获取列表」和「测试」会真的向所选的服务发送请求（测试会产生极少量的调用费用），
所以只在用户点击按钮时进行，并且放在后台线程里，不会卡住界面。

「记忆库向量」的「测试」会算三句话的向量，告诉你向量有多长、意思相近的两句是不是比不相干的更接近。
"""
from __future__ import annotations

import logging
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any

from PySide6.QtCore import Qt, Signal, Slot
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QCompleter,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ati.dev.check_model import ADVICE, check_embedding, check_models_config
from ati.dev.text_viewer import view_button
from ati.llm import (
    CancelToken,
    LLMProviderError,
    base_url_of,
    create_provider,
    key_variable,
    list_models,
)
from ati.llm.http_provider import check_base_url
from ati.settings.manager import (
    EMBEDDING_PROVIDER_TYPES,
    MODEL_ROLES,
    ConfigError,
    ModelRole,
    ModelsConfig,
    ProviderConfig,
)
from ati.settings.model_choices import ModelChoices, ModelChoiceStore, apply_choices
from ati.settings.secrets import SecretError, SecretStore, mask_secret

log = logging.getLogger("ati.modelconfig")

INTRO = (
    "在这里填密钥，并给每一项用途分别选择服务和模型。先在下面「服务与密钥」里保存密钥，"
    "再在上面选好，最后点「应用并保存」。"
)
NOT_SET = "（不设置）"
TYPE_LABELS = {
    "mock": "测试后端（不是真实模型）",
    "ollama": "本机模型（Ollama）",
    "api": "在线服务（OpenAI 兼容接口）",
    "anthropic": "Claude 官方接口",
}
UNSAVED_HINT = "有修改还没有保存。点「应用并保存」才会生效。"
OUTPUT_MAX_LINES = 500


def role_problem(models: ModelsConfig, role: ModelRole, secrets: Callable[[str], str | None]) -> str | None:
    """这项用途现在的选择能不能用。能用返回 None，否则返回原因。不联网。"""
    name = models.role_provider(role.key)
    if name is None:
        return None
    config = models.providers[name]
    variable = key_variable(config)
    if variable and not secrets(variable):
        return (
            f"「{role.label}」选的「{config.label or name}」还没有填密钥。"
            "请先在下面「服务与密钥」里选它，保存密钥。"
        )
    if role.kind == "chat":
        try:
            create_provider(models, name, secrets=secrets, role=role.key)
        except LLMProviderError as exc:
            return f"「{role.label}」选的「{config.label or name}」用不了：{exc}"
        return None
    if not models.role_model(role.key):
        return f"「{role.label}」还没有填模型名称"
    return None


@dataclass
class RoleRow:
    role: ModelRole
    service_box: QComboBox
    model_box: QComboBox
    fetch_button: QPushButton
    test_button: QPushButton
    note_label: QLabel
    #: 这一行现在选中的服务（用来在换服务时记住刚才填的模型名称）
    current: str | None = None


class ModelConfigPage(QWidget):
    #: 后台任务输出了一行文字：(任务编号, 文字)
    _job_line = Signal(int, str)
    #: 后台任务结束：(任务编号, 结果或异常)
    _job_done = Signal(int, object)

    def __init__(
        self,
        base_models: ModelsConfig,
        store: ModelChoiceStore,
        secrets: SecretStore,
        *,
        apply: Callable[[], str | None] | None = None,
        describe_backend: Callable[[], str] | None = None,
        problem: Callable[[], str] | None = None,
        confirm: Callable[[str, str], bool] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        """apply：选择保存之后调用，让程序立刻用上新的配置；返回 None 表示成功，否则是失败原因。
        describe_backend：返回「对话现在实际使用的后端」的说明。problem：返回启动时遇到的问题（没有则为空）。
        confirm：需要用户确认时调用（标题, 内容）→ 是否继续；不传就弹出确认框。"""
        super().__init__(parent)
        self._base = base_models
        self._store = store
        self._secrets = secrets
        self._apply = apply
        self._describe_backend = describe_backend
        self._problem = problem
        self._confirm = confirm or self._ask
        self._closed = False

        try:
            self._choices = store.read()
            self._models = apply_choices(base_models, self._choices, source=store.path)
            load_error = ""
        except ConfigError as exc:
            self._choices = ModelChoices()
            self._models = base_models
            load_error = str(exc)

        #: 从各个服务取回的模型列表（只在本次运行期间保留）
        self._fetched: dict[str, list[str]] = {}
        #: 用户在某一行、某个服务下填过的模型名称（换服务再换回来时恢复）
        self._typed: dict[tuple[str, str], str] = {}
        self._loading = False

        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ati-model-config")
        self._job_id = 0
        self._job_cancel: CancelToken | None = None
        self._job_finish: Callable[[Any], None] | None = None
        self._job_line.connect(self._on_job_line, Qt.ConnectionType.QueuedConnection)
        self._job_done.connect(self._on_job_done, Qt.ConnectionType.QueuedConnection)

        # 内容比较多：放进可以滚动的区域，屏幕不够高时面板也不会超出屏幕
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        outer.addWidget(scroll)
        content = QWidget()
        scroll.setWidget(content)
        layout = QVBoxLayout(content)

        intro = QLabel(INTRO)
        intro.setWordWrap(True)
        layout.addWidget(intro)

        self.current_label = QLabel()
        self.current_label.setWordWrap(True)
        self.current_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.current_label)

        # ---- 各项用途 ----
        roles_group = QGroupBox("各项用途使用的模型")
        grid = QGridLayout(roles_group)
        grid.setColumnStretch(2, 1)
        for column, title in enumerate(("用途", "服务", "模型")):
            grid.addWidget(QLabel(title), 0, column)
        self.rows: dict[str, RoleRow] = {}
        for index, role in enumerate(MODEL_ROLES):
            line = 1 + index * 2
            title = QLabel(role.label + ("" if role.in_use else "\n（尚未启用）"))
            title.setToolTip(role.note)
            grid.addWidget(title, line, 0)

            service_box = QComboBox()
            service_box.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            service_box.setMinimumContentsLength(15)
            grid.addWidget(service_box, line, 1)

            model_box = QComboBox()
            model_box.setEditable(True)
            model_box.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
            model_box.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            model_box.setMinimumContentsLength(14)
            model_box.setMaxVisibleItems(20)
            completer = model_box.completer()
            if completer is not None:
                # 列表可能有几百项（例如 OpenRouter）：输入名称里的任何一段都能筛出来
                completer.setCompletionMode(QCompleter.CompletionMode.PopupCompletion)
                completer.setFilterMode(Qt.MatchFlag.MatchContains)
                completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
            grid.addWidget(model_box, line, 2)

            fetch_button = QPushButton("获取列表")
            fetch_button.setToolTip("向这个服务询问现在可以使用哪些模型（需要已经保存密钥）")
            grid.addWidget(fetch_button, line, 3)

            test_button = QPushButton("测试")
            if role.kind == "chat":
                test_button.setToolTip("用上面选的服务和模型发送一次很短的测试请求（在线服务会产生极少量费用）")
            else:
                test_button.setToolTip("用上面选的服务和模型算三句话的向量（在线服务会产生极少量费用）")
            grid.addWidget(test_button, line, 4)

            note_label = QLabel()
            note_label.setWordWrap(True)
            note_label.setStyleSheet("color: gray")
            grid.addWidget(note_label, line + 1, 1, 1, 4)

            row = RoleRow(role, service_box, model_box, fetch_button, test_button, note_label)
            self.rows[role.key] = row
            service_box.currentIndexChanged.connect(lambda _index, key=role.key: self._on_service_changed(key))
            model_box.editTextChanged.connect(lambda _text, key=role.key: self._on_model_edited(key))
            fetch_button.clicked.connect(lambda _checked=False, key=role.key: self.fetch_models(key))
            test_button.clicked.connect(lambda _checked=False, key=role.key: self.test_role(key))
        layout.addWidget(roles_group)

        action_row = QHBoxLayout()
        self.apply_button = QPushButton("应用并保存")
        self.apply_button.clicked.connect(lambda _checked=False: self.apply_changes())
        action_row.addWidget(self.apply_button)
        self.discard_button = QPushButton("放弃修改")
        self.discard_button.clicked.connect(lambda _checked=False: self.reload())
        action_row.addWidget(self.discard_button)
        self.status_label = QLabel()
        self.status_label.setWordWrap(True)
        action_row.addWidget(self.status_label, 1)
        layout.addLayout(action_row)
        #: 别处加进来的一节（例如「去 AI 腔」）放在这里，「服务与密钥」上面
        self._content_layout = layout
        self._extra_index = layout.count()

        # ---- 服务与密钥 ----
        service_group = QGroupBox("服务与密钥")
        form = QGridLayout(service_group)
        form.setColumnStretch(1, 1)
        form.addWidget(QLabel("服务"), 0, 0)
        self.service_box = QComboBox()
        self.service_box.currentIndexChanged.connect(lambda _index: self._refresh_service_section())
        form.addWidget(self.service_box, 0, 1, 1, 3)

        self.service_info = QLabel()
        self.service_info.setWordWrap(True)
        self.service_info.setStyleSheet("color: gray")
        form.addWidget(self.service_info, 1, 1, 1, 3)

        form.addWidget(QLabel("接口地址"), 2, 0)
        self.address_edit = QLineEdit()
        form.addWidget(self.address_edit, 2, 1)
        self.address_save_button = QPushButton("保存地址")
        self.address_save_button.clicked.connect(lambda _checked=False: self.save_address())
        form.addWidget(self.address_save_button, 2, 2)
        self.address_reset_button = QPushButton("恢复默认")
        self.address_reset_button.clicked.connect(lambda _checked=False: self.reset_address())
        form.addWidget(self.address_reset_button, 2, 3)

        form.addWidget(QLabel("密钥"), 3, 0)
        self.key_status = QLabel()
        self.key_status.setWordWrap(True)
        form.addWidget(self.key_status, 3, 1, 1, 3)

        form.addWidget(QLabel("新密钥"), 4, 0)
        self.key_edit = QLineEdit()
        self.key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.key_edit.setPlaceholderText("把密钥粘贴在这里，然后点「保存密钥」")
        self.key_edit.returnPressed.connect(self.save_key)
        form.addWidget(self.key_edit, 4, 1)
        self.key_save_button = QPushButton("保存密钥")
        self.key_save_button.clicked.connect(lambda _checked=False: self.save_key())
        form.addWidget(self.key_save_button, 4, 2)
        self.key_clear_button = QPushButton("清除密钥")
        self.key_clear_button.clicked.connect(lambda _checked=False: self.clear_key())
        form.addWidget(self.key_clear_button, 4, 3)

        self.key_show_box = QCheckBox("显示正在输入的密钥")
        self.key_show_box.toggled.connect(
            lambda shown: self.key_edit.setEchoMode(
                QLineEdit.EchoMode.Normal if shown else QLineEdit.EchoMode.Password
            )
        )
        form.addWidget(self.key_show_box, 5, 1)
        key_hint = QLabel("密钥只保存在这台电脑的 .env 文件里，不会写进日志，也不会进入版本库。")
        key_hint.setWordWrap(True)
        key_hint.setStyleSheet("color: gray")
        form.addWidget(key_hint, 6, 1, 1, 3)
        layout.addWidget(service_group)

        # ---- 结果 ----
        result_row = QHBoxLayout()
        result_row.addWidget(QLabel("结果"))
        result_row.addStretch(1)
        self.stop_button = QPushButton("停止")
        self.stop_button.setEnabled(False)
        self.stop_button.clicked.connect(lambda _checked=False: self.stop_job())
        result_row.addWidget(self.stop_button)
        layout.addLayout(result_row)
        self.output = QPlainTextEdit()
        self.output.setReadOnly(True)
        self.output.setMaximumBlockCount(OUTPUT_MAX_LINES)
        self.output.setMinimumHeight(150)
        layout.addWidget(self.output, 1)
        self.output_view_button = view_button(self, self.output, "检查和测试的结果")
        result_row.insertWidget(result_row.indexOf(self.stop_button), self.output_view_button)

        self._fill_service_box()
        # 「服务与密钥」先停在对话用的那个服务上：多半就是接下来要填密钥的那一个
        self.service_box.setCurrentIndex(max(0, self.service_box.findData(self._models.chat_provider)))
        self.reload()
        # 只上下滚动，不左右滚动：面板至少要和内容一样宽
        scroll.setMinimumWidth(content.minimumSizeHint().width() + scroll.verticalScrollBar().sizeHint().width() + 4)
        if load_error:
            self._say(f"[错误] {load_error}")
            self.status_label.setText("保存的选择读不出来，现在显示的是 models.toml 里的设置。")

    # ---- 读取与显示 ----

    def add_section(self, widget: QWidget) -> None:
        """在「应用并保存」下面、「服务与密钥」上面加一节。"""
        self._content_layout.insertWidget(self._extra_index, widget)
        self._extra_index += 1

    @property
    def models(self) -> ModelsConfig:
        """已经保存并生效的模型配置。"""
        return self._models

    @property
    def is_busy(self) -> bool:
        return self._job_cancel is not None

    def provider_title(self, name: str) -> str:
        config = self._models.providers[name]
        return config.label or name

    def _provider_names(self, role: ModelRole) -> list[str]:
        names = []
        for name, config in self._models.providers.items():
            if role.kind == "embedding" and config.type not in EMBEDDING_PROVIDER_TYPES:
                continue
            names.append(name)
        return names

    def _service_text(self, name: str) -> str:
        config = self._models.providers[name]
        variable = key_variable(config)
        missing = bool(variable) and not self._secrets(variable)
        return self.provider_title(name) + ("　· 未填密钥" if missing else "")

    def reload(self) -> None:
        """丢掉界面上没有保存的修改，按已经保存的内容重新显示。"""
        self._loading = True
        try:
            self._typed.clear()
            for row in self.rows.values():
                self._fill_role_services(row, self._models.role_provider(row.role.key))
                row.current = row.service_box.currentData()
                self._fill_models(row, self._saved_model(row.role, row.current))
                self._refresh_note(row)
        finally:
            self._loading = False
        self._refresh_service_section()
        self._refresh_current()
        self.status_label.setText("")

    def _fill_role_services(self, row: RoleRow, selected: str | None) -> None:
        box = row.service_box
        box.blockSignals(True)
        box.clear()
        if row.role.key != "chat":
            box.addItem(NOT_SET, None)
        for name in self._provider_names(row.role):
            box.addItem(self._service_text(name), name)
        index = box.findData(selected)
        box.setCurrentIndex(index if index >= 0 else 0)
        box.blockSignals(False)

    def _saved_model(self, role: ModelRole, name: str | None) -> str:
        """已经保存的配置里，这项用途在这个服务下使用的模型名称。"""
        if name is None:
            return ""
        choice = self._models.roles.get(role.key)
        if choice is not None and choice.provider == name and choice.model:
            return choice.model
        return self._models.providers[name].model if role.kind == "chat" else ""

    def _suggestions(self, role: ModelRole, name: str | None) -> list[str]:
        if name is None:
            return []
        config = self._models.providers[name]
        candidates: list[str] = []
        if role.kind == "chat":
            candidates += [config.model, *config.models]
        candidates += [self._saved_model(role, name), *self._fetched.get(name, [])]
        result: list[str] = []
        for item in candidates:
            if item and item not in result:
                result.append(item)
        return result

    def _fill_models(self, row: RoleRow, text: str) -> None:
        box = row.model_box
        name = row.service_box.currentData()
        box.blockSignals(True)
        box.clear()
        box.addItems(self._suggestions(row.role, name))
        box.setEditText(text)
        box.blockSignals(False)
        box.setEnabled(name is not None)
        line_edit = box.lineEdit()
        if line_edit is not None:
            line_edit.setPlaceholderText(
                "" if name is None else ("填写向量模型的名称，或点「获取列表」" if row.role.kind == "embedding" else "模型名称")
            )
        row.fetch_button.setEnabled(name is not None and not self.is_busy)
        if row.role.kind == "chat":
            row.test_button.setEnabled(name is not None and not self.is_busy)

    def _refresh_note(self, row: RoleRow) -> None:
        name = row.service_box.currentData()
        parts = [row.role.note]
        if name is not None:
            config = self._models.providers[name]
            variable = key_variable(config)
            if variable and not self._secrets(variable):
                parts.append("这个服务还没有填密钥：在下面「服务与密钥」里选它，保存密钥。")
        row.note_label.setText(" ".join(parts))

    def _refresh_current(self) -> None:
        lines = []
        if self._describe_backend is not None:
            lines.append(f"对话现在使用：{self._describe_backend()}")
        problem = self._problem() if self._problem is not None else ""
        if problem:
            lines.append(f"注意：{problem}")
        self.current_label.setText("\n".join(lines))
        self.current_label.setVisible(bool(lines))

    def _fill_service_box(self) -> None:
        box = self.service_box
        selected = box.currentData()
        box.blockSignals(True)
        box.clear()
        for name in self._models.providers:
            box.addItem(self._service_text(name), name)
        index = box.findData(selected)
        box.setCurrentIndex(index if index >= 0 else 0)
        box.blockSignals(False)

    def _refresh_service_section(self) -> None:
        name = self.service_box.currentData()
        if name is None:
            return
        config = self._models.providers[name]
        kind = TYPE_LABELS.get(config.type, config.type)
        default_model = f"　默认模型：{config.model}" if config.model else ""
        self.service_info.setText(f"{kind}　配置里的名称：{name}{default_model}")

        address = base_url_of(config)
        has_address = config.type != "mock"
        self.address_edit.setText(address)
        self.address_edit.setEnabled(has_address)
        self.address_save_button.setEnabled(has_address)
        self.address_reset_button.setEnabled("base_url" in self._choices.providers.get(name, {}))

        variable = key_variable(config)
        self.key_edit.clear()
        for widget in (self.key_edit, self.key_save_button, self.key_show_box):
            widget.setEnabled(bool(variable))
        if not variable:
            self.key_status.setText("这个服务不需要密钥。")
            self.key_clear_button.setEnabled(False)
            return
        source = self._secrets.source(variable)
        if source == "env":
            self.key_status.setText(
                f"已设置（来自系统环境变量 {variable}，它优先于这里保存的密钥；要换密钥请修改系统环境变量）"
            )
        elif source == "file":
            value = self._secrets(variable) or ""
            self.key_status.setText(f"已保存 {mask_secret(value)}（变量名 {variable}）")
        else:
            self.key_status.setText(f"还没有填（变量名 {variable}）")
        self.key_clear_button.setEnabled(source == "file")

    # ---- 界面上的修改 ----

    def selection(self, role_key: str) -> tuple[str | None, str]:
        """界面上这一行现在选的（服务名称, 模型名称）。"""
        row = self.rows[role_key]
        return row.service_box.currentData(), row.model_box.currentText().strip()

    def select_service(self, role_key: str, name: str | None) -> None:
        """在某一行里选择服务（和用户在下拉框里点选的效果相同）。"""
        row = self.rows[role_key]
        index = row.service_box.findData(name)
        if index < 0:
            raise ValueError(f"「{row.role.label}」不能使用服务 {name!r}")
        row.service_box.setCurrentIndex(index)

    def set_model(self, role_key: str, text: str) -> None:
        self.rows[role_key].model_box.setEditText(text)

    def _on_service_changed(self, role_key: str) -> None:
        if self._loading:
            return
        row = self.rows[role_key]
        if row.current is not None:
            self._typed[(role_key, row.current)] = row.model_box.currentText().strip()
        name = row.service_box.currentData()
        row.current = name
        remembered = self._typed.get((role_key, name)) if name is not None else None
        self._fill_models(row, remembered if remembered is not None else self._saved_model(row.role, name))
        self._refresh_note(row)
        self._mark_unsaved()

    def _on_model_edited(self, role_key: str) -> None:
        if not self._loading:
            self._mark_unsaved()

    def has_unsaved_changes(self) -> bool:
        for row in self.rows.values():
            name, model = self.selection(row.role.key)
            if name != self._models.role_provider(row.role.key) or model != self._saved_model(row.role, name):
                return True
        return False

    def _mark_unsaved(self) -> None:
        self.status_label.setText(UNSAVED_HINT if self.has_unsaved_changes() else "")

    # ---- 应用并保存 ----

    def apply_changes(self) -> bool:
        """检查界面上的选择，没有问题就保存并让程序立刻用上。返回是否保存成功。"""
        choices = self._choices
        for row in self.rows.values():
            role = row.role
            name, model = self.selection(role.key)
            if name is None:
                choices = choices.without_role(role.key)
                continue
            default = self._models.providers[name].model if role.kind == "chat" else ""
            if not (model or default):
                return self._refuse(f"「{role.label}」还没有填模型名称。")
            # 和这个服务自己的默认模型相同时不单独记录，这样以后 models.toml 里改了默认值也能跟着变
            choices = choices.with_role(role.key, name, "" if model == default else model)
        try:
            models = apply_choices(self._base, choices, source=self._store.path)
        except ConfigError as exc:
            return self._refuse(str(exc))
        for row in self.rows.values():
            problem = role_problem(models, row.role, self._secrets)
            if problem:
                return self._refuse(problem)
        try:
            self._store.write(choices)
        except ConfigError as exc:
            return self._refuse(str(exc))
        self._choices, self._models = choices, models
        log.info(
            "模型选择已保存：%s",
            "；".join(
                f"{row.role.key} = {models.role_provider(row.role.key) or '未设置'}"
                f"{' / ' + models.role_model(row.role.key) if models.role_provider(row.role.key) else ''}"
                for row in self.rows.values()
            ),
        )
        error = self._run_apply()
        self.reload()
        if error:
            self.status_label.setText(f"已保存，但没有生效：{error}")
            self._say(f"[错误] 已保存，但没有生效：{error}")
            return False
        self.status_label.setText("已保存并生效。")
        self._say("—— 已保存并生效 ——")
        for row in self.rows.values():
            name = models.role_provider(row.role.key)
            if name is None:
                continue
            suffix = "" if row.role.in_use else "（尚未启用，只是先保存）"
            self._say(f"　{row.role.label}：{self.provider_title(name)} / {models.role_model(row.role.key)}{suffix}")
        return True

    def _refuse(self, reason: str) -> bool:
        self.status_label.setText(f"没有保存：{reason}")
        self._say(f"[没有保存] {reason}")
        return False

    def _run_apply(self) -> str | None:
        if self._apply is None:
            return None
        try:
            return self._apply()
        except Exception as exc:  # noqa: BLE001 - 界面不能因为这里出错而崩溃
            log.exception("让模型配置生效时出错")
            return f"{type(exc).__name__}: {exc}"

    # ---- 服务：地址和密钥 ----

    def select_provider(self, name: str) -> None:
        """在「服务与密钥」里选择一个服务。"""
        index = self.service_box.findData(name)
        if index < 0:
            raise ValueError(f"没有名为 {name!r} 的服务")
        self.service_box.setCurrentIndex(index)
        self._refresh_service_section()

    def save_address(self) -> bool:
        name = self.service_box.currentData()
        if name is None or self._models.providers[name].type == "mock":
            return False
        address = self.address_edit.text().strip().rstrip("/")
        try:
            check_base_url(address)
        except ValueError:
            self._say("[没有保存] 接口地址必须以 http:// 或 https:// 开头。")
            return False
        return self._store_provider_choice(
            self._choices.with_provider_option(name, "base_url", address),
            f"「{self.provider_title(name)}」的接口地址已保存：{address}",
        )

    def reset_address(self) -> bool:
        name = self.service_box.currentData()
        if name is None:
            return False
        return self._store_provider_choice(
            self._choices.without_provider_option(name, "base_url"),
            f"「{self.provider_title(name)}」的接口地址已恢复为 models.toml 里的设置。",
        )

    def _store_provider_choice(self, choices: ModelChoices, message: str) -> bool:
        try:
            models = apply_choices(self._base, choices, source=self._store.path)
            self._store.write(choices)
        except ConfigError as exc:
            self._say(f"[没有保存] {exc}")
            return False
        self._choices, self._models = choices, models
        self._say(message)
        self._after_service_changed()
        return True

    def save_key(self) -> bool:
        """把输入框里的密钥保存到 .env。输入框随后清空，界面上只显示最后 4 位。"""
        name = self.service_box.currentData()
        variable = key_variable(self._models.providers[name]) if name is not None else ""
        if not variable:
            return False
        try:
            self._secrets.set(variable, self.key_edit.text())
        except SecretError as exc:
            self._say(f"[没有保存] {exc}")
            return False
        self.key_edit.clear()
        self.key_show_box.setChecked(False)
        log.info("用户在「模型配置」里保存了密钥（变量名 %s）", variable)
        message = f"「{self.provider_title(name)}」的密钥已保存到 .env（变量名 {variable}）。"
        if self._secrets.source(variable) == "env":
            message += "注意：系统环境变量里也有这个名字，程序会优先使用系统环境变量里的那个。"
        self._say(message)
        self._after_service_changed()
        return True

    def clear_key(self) -> bool:
        name = self.service_box.currentData()
        variable = key_variable(self._models.providers[name]) if name is not None else ""
        if not variable or self._secrets.source(variable) != "file":
            return False
        title = self.provider_title(name)
        if not self._confirm("清除密钥", f"确定要清除「{title}」保存在 .env 里的密钥吗？清除后无法恢复，需要重新填写。"):
            return False
        try:
            self._secrets.remove(variable)
        except SecretError as exc:
            self._say(f"[没有清除] {exc}")
            return False
        log.info("用户在「模型配置」里清除了密钥（变量名 %s）", variable)
        self._say(f"「{title}」的密钥已从 .env 清除。")
        self._after_service_changed()
        return True

    def _after_service_changed(self) -> None:
        """密钥或地址变了：刷新显示，并让程序重新创建对话用的后端。界面上没保存的选择保持不动。"""
        self._fill_service_box()
        self._refresh_service_section()
        pending = {key: self.selection(key) for key in self.rows}
        self._loading = True
        try:
            for key, row in self.rows.items():
                name, model = pending[key]
                self._fill_role_services(row, name)
                self._fill_models(row, model)
                self._refresh_note(row)
        finally:
            self._loading = False
        error = self._run_apply()
        if error:
            self._say(f"[注意] {error}")
        self._refresh_current()
        self._mark_unsaved()

    def _ask(self, title: str, text: str) -> bool:
        answer = QMessageBox.question(
            self, title, text, QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No
        )
        return answer == QMessageBox.StandardButton.Yes

    # ---- 后台任务：获取模型列表、测试 ----

    def fetch_models(self, role_key: str) -> bool:
        """向这一行选的服务询问可以使用哪些模型。返回是否开始了。"""
        row = self.rows[role_key]
        name = row.service_box.currentData()
        if name is None or self.is_busy:
            return False
        models, secrets, title = self._models, self._secrets, self.provider_title(name)
        self._say(f"正在向「{title}」询问可以使用的模型……")

        def work(cancel: CancelToken, _out: Callable[[str], None]) -> list[str]:
            return list_models(models, name, secrets=secrets, cancel=cancel)

        def finish(result: Any) -> None:
            if isinstance(result, Exception):
                self._report_failure(result)
                return
            self._fetched[name] = list(result)
            for other in self.rows.values():
                if other.service_box.currentData() == name:
                    self._loading = True
                    try:
                        self._fill_models(other, other.model_box.currentText())
                    finally:
                        self._loading = False
            if result:
                self._say(
                    f"「{title}」返回了 {len(result)} 个模型，已经放进「模型」下拉框。"
                    "列表是服务端给的全部名称，其中可能有不适合这项用途的（例如绘图模型）。"
                )
            else:
                self._say(f"「{title}」返回了空的列表。可以直接手动填写模型名称。")

        return self._start_job(work, finish)

    def test_role(self, role_key: str) -> bool:
        """用这一行现在选的服务和模型发送一次连接测试（不必先保存）。返回是否开始了。"""
        row = self.rows[role_key]
        name, model = self.selection(role_key)
        if name is None or self.is_busy:
            return False
        models, secrets = self._models, self._secrets
        self._say(f"—— 测试「{row.role.label}」——")
        if row.role.kind == "embedding":
            return self._start_job(
                lambda cancel, out: check_embedding(models, secrets, name, model, out, cancel=cancel),
                lambda result: self._report_failure(result) if isinstance(result, Exception) else None,
            )

        def work(cancel: CancelToken, out: Callable[[str], None]) -> int:
            return check_models_config(models, secrets, name, out, model=model or None, cancel=cancel)

        def finish(result: Any) -> None:
            if isinstance(result, Exception):
                self._report_failure(result)

        return self._start_job(work, finish)

    def stop_job(self) -> None:
        if self._job_cancel is not None:
            self._job_cancel.cancel()

    def _start_job(
        self,
        work: Callable[[CancelToken, Callable[[str], None]], Any],
        finish: Callable[[Any], None],
    ) -> bool:
        if self._closed or self.is_busy:
            return False
        self._job_id += 1
        job_id = self._job_id
        cancel = CancelToken()
        self._job_cancel = cancel
        self._job_finish = finish
        self._set_busy(True)

        def emit_line(text: str) -> None:
            try:
                self._job_line.emit(job_id, text)
            except RuntimeError:
                pass  # 界面已经关闭

        def run() -> None:
            # 本函数在后台线程中执行
            try:
                result: Any = work(cancel, emit_line)
            except Exception as exc:  # noqa: BLE001 - 任何失败都交回界面线程去报告
                result = exc
            try:
                self._job_done.emit(job_id, result)
            except RuntimeError:
                pass

        self._executor.submit(run)
        return True

    @Slot(int, str)
    def _on_job_line(self, job_id: int, text: str) -> None:
        if job_id == self._job_id and not self._closed:
            self._say(text)

    @Slot(int, object)
    def _on_job_done(self, job_id: int, result: Any) -> None:
        if job_id != self._job_id or self._closed or self._job_cancel is None:
            return
        cancelled = self._job_cancel.cancelled
        finish, self._job_finish, self._job_cancel = self._job_finish, None, None
        self._set_busy(False)
        if cancelled and isinstance(result, Exception):
            self._say("已停止。")
        elif finish is not None:
            finish(result)

    def _report_failure(self, error: Exception) -> None:
        if isinstance(error, LLMProviderError):
            self._say(f"[失败] {error}")
            self._say(f"建议：{ADVICE.get(error.kind, ADVICE['http'])}")
        else:
            log.error("「模型配置」的后台任务出错：%s: %s", type(error).__name__, error)
            self._say(f"[失败] {type(error).__name__}: {error}")

    def _set_busy(self, busy: bool) -> None:
        self.stop_button.setEnabled(busy)
        for row in self.rows.values():
            chosen = row.service_box.currentData() is not None
            row.fetch_button.setEnabled(chosen and not busy)
            if row.role.kind == "chat":
                row.test_button.setEnabled(chosen and not busy)

    # ---- 其他 ----

    def _say(self, text: str) -> None:
        self.output.appendPlainText(text)

    def output_text(self) -> str:
        return self.output.toPlainText()

    def shutdown(self) -> None:
        """程序退出时调用：放弃正在进行的后台任务。可以重复调用。"""
        if self._closed:
            return
        self._closed = True
        if self._job_cancel is not None:
            self._job_cancel.cancel()
        self._executor.shutdown(wait=False, cancel_futures=True)

    def showEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().showEvent(event)
        # 密钥也可能是在别处改的（例如用「配置密钥.cmd」）：每次显示时刷新一遍
        self._fill_service_box()
        self._refresh_service_section()
        for row in self.rows.values():
            self._refresh_note(row)
        self._refresh_current()
