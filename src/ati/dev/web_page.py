"""「设置」窗口里的「上网」页：选搜索服务、填密钥、每天的次数、网站名单、个人信息名单，以及上网记录。

这是给用户用的工具，角色碰不到这里的任何东西。
- 设置保存在 <数据目录>/web.json，config/app.toml 不会被改动；
- 密钥保存在数据文件夹的 .env（和「模型配置」里的是同一个文件，同一个变量名，所以 DeepSeek、智谱填过就能直接用）；
- 「测试」会真的向所选的服务搜一次（可能产生一次调用费用），不算进她每天的次数，也不记进上网记录。
"""
from __future__ import annotations

import datetime as dt
import logging
import threading
from collections.abc import Callable
from typing import Any

from pydantic import ValidationError
from PySide6.QtCore import Qt, Signal, Slot
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ati.dev.text_viewer import open_viewer
from ati.llm.base import LLMProviderError
from ati.settings.manager import WebSection
from ati.settings.secrets import SecretError, mask_secret
from ati.web.privacy import clean_words
from ati.web.search import GROK, SERVICES, search, service_named
from ati.web.urls import normalize_site

log = logging.getLogger("ati.dev")

INTRO = (
    "她能不能上网，由三处决定：permissions.toml 允许 web_search / web_read、「能力」页开放「学习」（L6）、这里选好搜索服务。"
    "她只能读网页，不能登录、提交表单或下载文件；网页内容先由一次没有任何动作可用的模型调用摘录，她只看到摘录。"
)
NOT_SET = "（不设置：不能搜索）"
TEST_QUERY = "今天的天气"
KIND_TEXT = {"search": "搜索", "read": "读网页"}
STATUS_TEXT = {"ok": "成功", "blocked": "拦下了", "declined": "你没同意", "failed": "没成", "budget": "次数用完"}
LOG_ROWS = 200
X_NOTE = (
    "用 Grok 搜，和上面选哪家没有关系：网页可以照旧用便宜的那家，只有她说要搜 X 时才用这里。密钥就是「Grok 搜索」的那一个，在 console.x.ai 申请。"
    "官方价格：每取回一千条帖子 5 美元，Grok 读写的字数另外算；一次取回多少条由 Grok 决定，所以单独限了次数。"
    "帖子是陌生人写的，她会被告知只是资料、不一定是真的。"
)


def _lines(text: str) -> list[str]:
    return [line.strip() for line in text.splitlines() if line.strip()]


def format_entry(row: dict[str, Any]) -> str:
    """一条上网记录写成给人看的文字（放大看用）。"""
    at = dt.datetime.fromtimestamp(row["at"]).strftime("%Y-%m-%d %H:%M:%S")
    parts = [
        f"{at}  {KIND_TEXT.get(row['kind'], row['kind'])}  {STATUS_TEXT.get(row['status'], row['status'])}",
        f"  内容：{row['target']}",
    ]
    if row.get("purpose"):
        parts.append(f"  为了：{row['purpose']}")
    if row.get("service"):
        parts.append(f"  服务：{row['service']}")
    if row.get("detail"):
        parts.append(f"  说明：{row['detail']}")
    return "\n".join(parts)


class WebPage(QWidget):
    #: 内部：「测试」在后台做完了 (是不是搜 X, 说明文字)
    _tested = Signal(bool, str)

    def __init__(
        self,
        web,
        *,
        settings: Callable[[], WebSection],
        defaults: WebSection,
        save: Callable[[WebSection], str | None],
        secrets,
    ) -> None:
        """web：WebService。settings：现在生效的上网设置。defaults：app.toml 里的（「恢复默认」用）。
        save(section)：保存并生效，返回出错原因。secrets：SecretStore（读密钥；有 set 时能在这里保存密钥）。"""
        super().__init__()
        self._web = web
        self._settings = settings
        self._defaults = defaults
        self._save = save
        self._secrets = secrets
        self._rows: list[dict[str, Any]] = []
        self._testing = False

        layout = QVBoxLayout(self)
        intro = QLabel(INTRO)
        intro.setWordWrap(True)
        layout.addWidget(intro)

        # ---- 搜索服务 ----
        service_group = QGroupBox("搜索服务")
        form = QFormLayout(service_group)
        self.service_box = QComboBox()
        form.addRow("用哪家", self.service_box)
        self.service_note = QLabel()
        self.service_note.setWordWrap(True)
        form.addRow("", self.service_note)
        self.url_edit = QLineEdit()
        form.addRow("地址", self.url_edit)
        key_row = QHBoxLayout()
        self.key_edit = QLineEdit()
        self.key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.key_edit.setPlaceholderText("粘贴密钥，点「保存密钥」")
        self.save_key_button = QPushButton("保存密钥")
        self.save_key_button.clicked.connect(self.save_key)
        key_row.addWidget(self.key_edit, 1)
        key_row.addWidget(self.save_key_button)
        form.addRow("密钥", key_row)
        self.key_state = QLabel()
        form.addRow("", self.key_state)
        test_row = QHBoxLayout()
        self.test_button = QPushButton("测试（真的搜一次）")
        self.test_button.clicked.connect(self.test_service)
        self.test_result = QLabel()
        self.test_result.setWordWrap(True)
        test_row.addWidget(self.test_button)
        test_row.addWidget(self.test_result, 1)
        form.addRow("", test_row)
        layout.addWidget(service_group)
        self.service_box.currentIndexChanged.connect(self._on_service_changed)

        # ---- X 上的帖子（Grok，1.30.0）----
        x_group = QGroupBox("X（推特）上的帖子")
        x_form = QFormLayout(x_group)
        self.x_box = QCheckBox("让她也能搜 X 上的帖子")
        x_form.addRow("", self.x_box)
        x_note = QLabel(X_NOTE)
        x_note.setWordWrap(True)
        x_form.addRow("", x_note)
        self.x_searches_box = QSpinBox()
        self.x_searches_box.setRange(0, 100)
        self.x_searches_box.setSuffix(" 次")
        self.x_searches_box.setToolTip("也算进「每天最多搜索」里")
        x_form.addRow("每天最多搜 X", self.x_searches_box)
        x_key_row = QHBoxLayout()
        self.x_key_edit = QLineEdit()
        self.x_key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.x_key_edit.setPlaceholderText("粘贴 xAI 的密钥，点「保存密钥」")
        self.save_x_key_button = QPushButton("保存密钥")
        self.save_x_key_button.setEnabled(hasattr(secrets, "set"))
        self.save_x_key_button.clicked.connect(self.save_x_key)
        x_key_row.addWidget(self.x_key_edit, 1)
        x_key_row.addWidget(self.save_x_key_button)
        x_form.addRow("密钥", x_key_row)
        self.x_key_state = QLabel()
        x_form.addRow("", self.x_key_state)
        x_test_row = QHBoxLayout()
        self.x_test_button = QPushButton("测试（真的搜一次 X）")
        self.x_test_button.clicked.connect(self.test_x)
        self.x_test_result = QLabel()
        self.x_test_result.setWordWrap(True)
        x_test_row.addWidget(self.x_test_button)
        x_test_row.addWidget(self.x_test_result, 1)
        x_form.addRow("", x_test_row)
        layout.addWidget(x_group)

        # ---- 次数和确认 ----
        limits_group = QGroupBox("次数")
        limits = QFormLayout(limits_group)
        self.searches_box = QSpinBox()
        self.searches_box.setRange(0, 500)
        self.searches_box.setSuffix(" 次")
        limits.addRow("每天最多搜索", self.searches_box)
        self.reads_box = QSpinBox()
        self.reads_box.setRange(0, 500)
        self.reads_box.setSuffix(" 个")
        limits.addRow("每天最多读网页", self.reads_box)
        self.results_box = QSpinBox()
        self.results_box.setRange(1, 10)
        self.results_box.setSuffix(" 条")
        limits.addRow("一次搜索最多要", self.results_box)
        self.confirm_box = QCheckBox("每次搜索之前先在窗口旁边问我（两分钟没回答算不同意）")
        limits.addRow("", self.confirm_box)
        layout.addWidget(limits_group)

        # ---- 名单 ----
        lists_group = QGroupBox("网站名单和个人信息（每行一个）")
        lists = QFormLayout(lists_group)
        self.allow_edit = QPlainTextEdit()
        self.allow_edit.setPlaceholderText("只允许去这些网站，例如 wikipedia.org。空着表示不限")
        self.allow_edit.setFixedHeight(64)
        lists.addRow("只去这些网站", self.allow_edit)
        self.deny_edit = QPlainTextEdit()
        self.deny_edit.setPlaceholderText("永远不去这些网站")
        self.deny_edit.setFixedHeight(64)
        lists.addRow("永远不去", self.deny_edit)
        self.private_edit = QPlainTextEdit()
        self.private_edit.setPlaceholderText("你的真名、地址、单位、学校……出现在搜索词或网址里时不会发出去")
        self.private_edit.setFixedHeight(80)
        lists.addRow("个人信息", self.private_edit)
        privacy_note = QLabel("手机号、座机号、邮箱、身份证号、银行卡号不用填，程序自己会认出来。这些词只存在你的数据文件夹里。")
        privacy_note.setWordWrap(True)
        lists.addRow("", privacy_note)
        layout.addWidget(lists_group)

        buttons = QHBoxLayout()
        self.save_button = QPushButton("保存设置")
        self.save_button.clicked.connect(self.save_settings)
        self.reset_button = QPushButton("恢复默认")
        self.reset_button.clicked.connect(self.reset_to_defaults)
        self.save_state = QLabel()
        self.save_state.setWordWrap(True)
        buttons.addWidget(self.save_button)
        buttons.addWidget(self.reset_button)
        buttons.addWidget(self.save_state, 1)
        layout.addLayout(buttons)

        # ---- 上网记录 ----
        log_group = QGroupBox("上网记录")
        log_layout = QVBoxLayout(log_group)
        self.usage_label = QLabel()
        log_layout.addWidget(self.usage_label)
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["时间", "做什么", "内容", "为了什么", "结果"])
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.verticalHeader().setVisible(False)
        # 150% 缩放下中文按后备字体画出来比量出来的宽：留一点余量，也不要把短的一列省略成「…」
        self.table.setStyleSheet("QTableWidget::item { padding: 0px 8px; }")
        self.table.setTextElideMode(Qt.TextElideMode.ElideNone)
        header = self.table.horizontalHeader()
        for column in (0, 1, 4):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Interactive)
        self.table.setColumnWidth(3, 160)
        self.table.setMinimumHeight(180)
        self.table.cellDoubleClicked.connect(lambda row, _column: self.view_entry(row))
        log_layout.addWidget(self.table)
        log_buttons = QHBoxLayout()
        self.view_button = QPushButton("查看…")
        self.view_button.clicked.connect(lambda: self.view_entry(self.table.currentRow()))
        self.view_all_button = QPushButton("放大看…")
        self.view_all_button.clicked.connect(self.view_all)
        log_buttons.addWidget(self.view_button)
        log_buttons.addWidget(self.view_all_button)
        log_buttons.addStretch(1)
        log_layout.addLayout(log_buttons)
        layout.addWidget(log_group)
        layout.addStretch(1)

        self._tested.connect(self._on_tested, Qt.ConnectionType.QueuedConnection)
        web.logged.connect(self.refresh_log)
        self.load(settings())
        self.refresh_log()

    # ---- 表单 ----

    def _fill_services(self, selected: str) -> None:
        self.service_box.blockSignals(True)
        self.service_box.clear()
        self.service_box.addItem(NOT_SET, "")
        for service in SERVICES:
            if not service.key_env:
                state = ""
            else:
                state = "（已有密钥）" if self._secrets(service.key_env) else "（还没有密钥）"
            self.service_box.addItem(service.label + state, service.key)
        index = self.service_box.findData(selected)
        self.service_box.setCurrentIndex(max(0, index))
        self.service_box.blockSignals(False)

    def load(self, section: WebSection) -> None:
        self._fill_services(section.search_service)
        self.url_edit.setText(section.search_base_url)
        self.searches_box.setValue(section.max_searches_per_day)
        self.reads_box.setValue(section.max_reads_per_day)
        self.results_box.setValue(section.max_results)
        self.confirm_box.setChecked(section.confirm_before_search)
        self.x_box.setChecked(section.search_x_posts)
        self.x_searches_box.setValue(section.max_x_searches_per_day)
        self.allow_edit.setPlainText("\n".join(section.allow_sites))
        self.deny_edit.setPlainText("\n".join(section.deny_sites))
        self.private_edit.setPlainText("\n".join(section.private_words))
        self._on_service_changed()

    def current_service(self):
        return service_named(self.service_box.currentData() or "")

    @Slot()
    def _on_service_changed(self, _index: int = 0) -> None:
        service = self.current_service()
        enabled = service is not None
        self.url_edit.setEnabled(enabled)
        self.key_edit.setEnabled(enabled and bool(service.key_env))
        self.save_key_button.setEnabled(enabled and bool(service.key_env) and hasattr(self._secrets, "set"))
        self.test_button.setEnabled(enabled and not self._testing)
        self.test_result.clear()
        if service is None:
            self.service_note.setText("选一家搜索服务她才能搜索。不选也可以：她还能读你或她自己知道的网址。")
            self.url_edit.setPlaceholderText("")
            self._refresh_key_state()
            return
        self.service_note.setText(service.note)
        self.url_edit.setPlaceholderText(
            "必须填，例如 http://127.0.0.1:8888" if service.need_url else f"空着用默认地址 {service.base_url}"
        )
        self._refresh_key_state()

    def _key_text(self, name: str) -> str:
        key = self._secrets(name)
        return f"已有密钥 {mask_secret(key)}（变量名 {name}）" if key else f"还没有密钥（变量名 {name}）"

    def _refresh_key_state(self) -> None:
        self.x_key_state.setText(self._key_text(GROK.key_env))
        service = self.current_service()
        if service is None or not service.key_env:
            self.key_state.setText("这家不需要密钥。" if service is not None else "")
            return
        self.key_state.setText(self._key_text(service.key_env))

    def collect(self) -> WebSection:
        """表单现在的内容。不合法时报 ValueError（说明给人看）。"""
        current = self._settings()
        service = self.current_service()
        url = self.url_edit.text().strip()
        if service is not None and service.need_url and not url:
            raise ValueError(f"「{service.label}」要填地址")
        if url and not url.lower().startswith(("http://", "https://")):
            raise ValueError("地址要以 http:// 或 https:// 开头")
        if self.x_box.isChecked() and not self._secrets(GROK.key_env):
            raise ValueError("要让她搜 X 上的帖子，先填 xAI 的密钥")
        sites = lambda edit: [site for site in map(normalize_site, _lines(edit.toPlainText())) if site]  # noqa: E731
        try:
            return WebSection.model_validate({
                **current.model_dump(),
                "search_service": service.key if service is not None else "",
                "search_base_url": url,
                "max_searches_per_day": self.searches_box.value(),
                "max_reads_per_day": self.reads_box.value(),
                "max_results": self.results_box.value(),
                "confirm_before_search": self.confirm_box.isChecked(),
                "search_x_posts": self.x_box.isChecked(),
                "max_x_searches_per_day": self.x_searches_box.value(),
                "allow_sites": sites(self.allow_edit),
                "deny_sites": sites(self.deny_edit),
                "private_words": list(clean_words(_lines(self.private_edit.toPlainText()))),
            })
        except ValidationError as exc:
            raise ValueError(exc.errors()[0]["msg"]) from exc

    @Slot()
    def save_settings(self) -> bool:
        try:
            section = self.collect()
        except ValueError as exc:
            self.save_state.setText(f"没有保存：{exc}")
            return False
        problem = self._save(section)
        if problem:
            self.save_state.setText(problem)
            return False
        self.load(section)
        self.save_state.setText("已保存，马上生效。")
        self.refresh_log()
        return True

    @Slot()
    def reset_to_defaults(self) -> None:
        self.load(self._defaults)
        self.save_state.setText("已经换成默认值，点「保存设置」才会生效。")

    @Slot()
    def save_key(self) -> bool:
        service = self.current_service()
        if service is None or not service.key_env:
            return False
        return self._store_key(service.key_env, self.key_edit, self.key_state)

    @Slot()
    def save_x_key(self) -> bool:
        return self._store_key(GROK.key_env, self.x_key_edit, self.x_key_state)

    def _store_key(self, name: str, edit: QLineEdit, state: QLabel) -> bool:
        if not hasattr(self._secrets, "set"):
            return False
        try:
            self._secrets.set(name, edit.text())
        except SecretError as exc:
            state.setText(f"没有保存：{exc}")
            return False
        edit.clear()
        self._fill_services(self.service_box.currentData() or "")
        self._refresh_key_state()
        log.info("用户在「上网」页保存了 %s", name)
        return True

    # ---- 测试 ----

    @Slot()
    def test_service(self) -> bool:
        return self._start_test(self.current_service(), self.url_edit.text().strip(), x_posts=False)

    @Slot()
    def test_x(self) -> bool:
        # 「地址」填的是上面选的那家的；那家不是 Grok 时用 Grok 的默认地址（和她真的去搜时一样）
        url = self.url_edit.text().strip() if self.current_service() is GROK else ""
        return self._start_test(GROK, url, x_posts=True)

    def _start_test(self, service, url: str, *, x_posts: bool) -> bool:
        if service is None or self._testing:
            return False
        key = self._secrets(service.key_env) if service.key_env else None
        current = self._settings()
        self._testing = True
        self.test_button.setEnabled(False)
        self.x_test_button.setEnabled(False)
        slow = "（Grok 慢一些，可能要一两分钟）" if service is GROK else ""
        (self.x_test_result if x_posts else self.test_result).setText(f"正在搜……{slow}")

        def run() -> None:
            try:
                hits = search(service, TEST_QUERY, key=key, count=3, base_url=url, timeout=current.timeout_seconds,
                              use_system_proxy=current.use_system_proxy, grok_model=current.grok_model, x_posts=x_posts)
            except LLMProviderError as exc:
                text = f"没有成功：{exc}"
            except Exception as exc:  # noqa: BLE001 - 结果一定要交回界面
                log.exception("测试搜索服务时出错")
                text = f"出错了：{exc}"
            else:
                text = f"能用：搜「{TEST_QUERY}」拿到 {len(hits)} 条" + (f"，第一条：{hits[0].title}" if hits else "")
            try:
                self._tested.emit(x_posts, text)
            except RuntimeError:
                pass  # 窗口已经关了

        threading.Thread(target=run, name="ati-web-test", daemon=True).start()
        return True

    @Slot(bool, str)
    def _on_tested(self, x_posts: bool, text: str) -> None:
        self._testing = False
        (self.x_test_result if x_posts else self.test_result).setText(text)
        self.x_test_button.setEnabled(True)
        self.test_button.setEnabled(self.current_service() is not None)

    # ---- 上网记录 ----

    @Slot()
    def refresh_log(self) -> None:
        self.usage_label.setText(self._web.usage_text())
        try:
            self._rows = self._web.log_entries(LOG_ROWS)
        except Exception:  # noqa: BLE001 - 读不出来不影响设置
            log.warning("读取上网记录失败", exc_info=True)
            self._rows = []
        self.table.setRowCount(len(self._rows))
        for index, row in enumerate(self._rows):
            at = dt.datetime.fromtimestamp(row["at"]).strftime("%m-%d %H:%M")
            values = [at, KIND_TEXT.get(row["kind"], row["kind"]), row["target"], row["purpose"],
                      STATUS_TEXT.get(row["status"], row["status"])]
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setToolTip(format_entry(row))
                self.table.setItem(index, column, item)

    def view_entry(self, row: int) -> None:
        if 0 <= row < len(self._rows):
            open_viewer(self, "上网记录", format_entry(self._rows[row]))

    def view_all(self) -> None:
        text = "\n\n".join(format_entry(row) for row in self._rows) or "（还没有上网记录）"
        open_viewer(self, "上网记录", text)
