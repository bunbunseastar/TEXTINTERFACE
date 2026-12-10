"""图文教程（1.29.2）：程序里的网页和 docs/TUTORIAL.md 对得上，图片都在，托盘「使用教程」能打开它。"""
from __future__ import annotations

import importlib.util
from pathlib import Path

import ati.app as app_module
from test_app_smoke import make_app, make_settings  # noqa: F401 - make_app 是 fixture

ROOT = Path(__file__).resolve().parent.parent


def _maker():
    spec = importlib.util.spec_from_file_location("make_tutorial", ROOT / "tools" / "make_tutorial.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_page_is_made_from_the_markdown():
    maker = _maker()
    markdown = maker.SOURCE.read_text(encoding="utf-8")
    page = maker.TARGET.read_text(encoding="utf-8")
    assert page == maker.convert(markdown), "改了 docs/TUTORIAL.md 以后要运行 tools/make_tutorial.py"
    assert maker.TARGET == app_module.TUTORIAL_INDEX


def test_every_picture_is_there_and_used():
    maker = _maker()
    used = maker.image_paths(maker.SOURCE.read_text(encoding="utf-8"))
    folder = maker.TARGET.parent
    assert used and all((folder / path).is_file() for path in used)
    on_disk = {f"img/{path.name}" for path in (folder / "img").iterdir()}
    assert on_disk == set(used), "img 里有没用到的图，或者教程里的图不在 img 里"


def test_the_few_kinds_of_writing_it_knows():
    convert = _maker().convert
    page = convert(
        "# 标题\n\n第一段\n接着\n\n## 1. 一节\n\n1. 一\n2. 二\n\n![图](../src/ati/tutorial/img/a.png)\n\n"
        "3. 三\n\n- 甲 `<b>` 和 **粗**\n  - 下一层\n- 乙 [链接](https://example.com/)\n\n> 提示\n"
    )
    assert "<h1>标题</h1>" in page and "<p>第一段接着</p>" in page
    assert '<h2 id="s1">1. 一节</h2>' in page and '<a href="#s1">一节</a>' in page  # 目录
    assert '<img src="img/a.png" alt="图">' in page
    assert '<ol start="3"><li>三' in page  # 被图隔开的编号接着数
    assert "<code>&lt;b&gt;</code>" in page and "<strong>粗</strong>" in page
    assert "<li>甲 <code>&lt;b&gt;</code> 和 <strong>粗</strong><ul><li>下一层</li></ul></li>" in page
    assert '<a href="https://example.com/" target="_blank" rel="noopener">链接</a>' in page
    assert "<blockquote><p>提示</p></blockquote>" in page


def test_it_travels_with_the_program():
    assert '"ati/tutorial"' in (ROOT / "packaging" / "ati.spec").read_text(encoding="utf-8")
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert '"tutorial/*.html", "tutorial/img/*.png"' in pyproject


def test_the_tray_item_opens_it(make_app, tmp_path, monkeypatch):  # noqa: F811
    app = make_app(make_settings(tmp_path))
    opened = []
    monkeypatch.setattr(app_module.QDesktopServices, "openUrl", lambda url: opened.append(url) or True)
    assert app.open_tutorial()
    assert [Path(url.toLocalFile()) for url in opened] == [app_module.TUTORIAL_INDEX]

    notices = []
    monkeypatch.setattr(app.body, "show_notice", notices.append)
    monkeypatch.setattr(app_module, "TUTORIAL_INDEX", Path("不存在") / "index.html")
    assert not app.open_tutorial()
    assert opened == opened[:1] and "找不到使用教程" in notices[0]
