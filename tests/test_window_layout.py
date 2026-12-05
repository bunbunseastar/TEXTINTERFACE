"""她的窗口：退出时记下位置、大小、字号、文字颜色和置顶，下次启动照着恢复（用户：「想要进去的时候保留上一次退出时候的配置」「文字颜色、置顶也要记一下，透明度不计」）。"""
from __future__ import annotations

import dataclasses
import json

from PySide6.QtGui import QGuiApplication

from ati.settings.window_layout import FILENAME, WindowLayout, WindowLayoutStore
from test_app_smoke import make_app, make_settings  # noqa: F401 - make_app 是测试工具


def area():
    return QGuiApplication.primaryScreen().availableGeometry()


def test_store_round_trip_and_broken_files(tmp_path):
    store = WindowLayoutStore(tmp_path)
    assert store.load() is None
    store.save(WindowLayout(x=10, y=20, width=400, height=300, font_size=15))
    assert store.load() == WindowLayout(x=10, y=20, width=400, height=300, font_size=15)
    store.save(WindowLayout(x=None, y=None, width=400, height=300, font_size=15))
    assert store.load().x is None
    # 1.6.3 记下的旧文件没有颜色和置顶：照样能读，这两样按配置
    (tmp_path / FILENAME).write_text('{"x": 1, "y": 2, "width": 400, "height": 300, "font_size": 15}', encoding="utf-8")
    assert store.load() == WindowLayout(x=1, y=2, width=400, height=300, font_size=15)
    # 颜色、置顶写得不对：只丢掉这两样
    (tmp_path / FILENAME).write_text(
        '{"width": 400, "height": 300, "font_size": 15, "text_color": "红色", "always_on_top": "yes"}', encoding="utf-8"
    )
    assert store.load() == WindowLayout(x=None, y=None, width=400, height=300, font_size=15)
    store.save(WindowLayout(x=None, y=None, width=400, height=300, font_size=15, text_color="#e6c07b", always_on_top=True))
    assert store.load().text_color == "#e6c07b" and store.load().always_on_top is True
    for broken in ("不是 JSON", "[]", '{"width": 400}', '{"width": -1, "height": 300, "font_size": 12}'):
        (tmp_path / FILENAME).write_text(broken, encoding="utf-8")
        assert store.load() is None


def test_window_comes_back_as_she_left_it(make_app, tmp_path):
    settings = make_settings(tmp_path)
    first = make_app(settings)
    window = first.body.window
    screen = area()
    window.resize(420, 310)
    window.move(screen.left() + 50, screen.top() + 60)
    first.body.set_font_size(17)
    first.body.set_text_color("#E6C07B")
    window.set_always_on_top(True)
    window.move(screen.left() + 50, screen.top() + 60)  # 切换置顶会重建系统窗口，再放一次
    first.shutdown()
    saved = json.loads((settings.data_dir / FILENAME).read_text(encoding="utf-8"))
    assert saved == {
        "x": screen.left() + 50, "y": screen.top() + 60, "width": 420, "height": 310, "font_size": 17,
        "text_color": "#e6c07b", "always_on_top": True,
    }

    second = make_app(settings)
    window = second.body.window
    assert (window.width(), window.height()) == (420, 310)
    assert (window.x(), window.y()) == (screen.left() + 50, screen.top() + 60)
    assert window.display.character_font_size == 17
    assert second.body.observe().font_size == 17  # 她自己看到的字号也是这个
    assert window.display.character_color == "#e6c07b" and second.body.observe().text_color == "#e6c07b"
    assert window.is_always_on_top and second.body.observe().window.always_on_top
    if second.tray is not None:
        assert second.tray.pin_action.isChecked()  # 托盘菜单里的勾也对上
    second.shutdown()

    # 取消置顶、换回颜色以后退出：下次也照这样
    third = make_app(settings)
    third.body.window.set_always_on_top(False)
    third.body.set_text_color("#b8e6bd")
    third.shutdown()
    fourth = make_app(settings)
    assert not fourth.body.window.is_always_on_top and fourth.body.window.display.character_color == "#b8e6bd"


def test_font_size_is_kept_within_the_allowed_range(make_app, tmp_path):
    settings = make_settings(tmp_path)
    WindowLayoutStore(settings.data_dir).save(WindowLayout(x=None, y=None, width=5000, height=5000, font_size=500))
    app = make_app(settings)
    limits = app.permissions.limits
    assert app.body.window.display.character_font_size == limits.max_font_size
    assert app.body.window.width() <= area().width() and app.body.window.height() <= area().height()


def test_off_screen_position_is_not_used(make_app, tmp_path):
    """上次在另一块屏幕上（现在拔掉了）：大小照用，位置让系统摆。"""
    settings = make_settings(tmp_path)
    WindowLayoutStore(settings.data_dir).save(WindowLayout(x=-30000, y=-30000, width=400, height=280, font_size=12))
    app = make_app(settings)
    window = app.body.window
    assert (window.width(), window.height()) == (400, 280)
    assert window.x() > -30000 and window.y() > -30000


def test_can_be_turned_off(make_app, tmp_path):
    settings = make_settings(tmp_path)
    settings = dataclasses.replace(
        settings,
        app=settings.app.model_copy(update={"window": settings.app.window.model_copy(update={"remember_layout": False})}),
    )
    WindowLayoutStore(settings.data_dir).save(
        WindowLayout(x=None, y=None, width=500, height=400, font_size=20, text_color="#e6c07b", always_on_top=True)
    )
    app = make_app(settings)
    assert (app.body.window.width(), app.body.window.height()) == (settings.app.window.width, settings.app.window.height)
    assert app.body.window.display.character_color == settings.app.appearance.text_color.lower()
    assert app.body.window.is_always_on_top == settings.app.window.always_on_top
    app.shutdown()
    # 关掉时也不再记
    assert json.loads((settings.data_dir / FILENAME).read_text(encoding="utf-8"))["font_size"] == 20
