"""只用虚构记录、回环地址；联通本身不应触发一次自主行动。"""
import json
import time
import socket
import struct
from concurrent.futures import ThreadPoolExecutor

import pytest

from agent_rig import ScriptedProvider, decision, say
from ati.core.conversation import Turn
from ati.phone_link import PhoneLink, excerpt, local, packet, receive
from ati.link_archive import Archive, validate_page
from ati.link_life import check_life
from test_app_smoke import make_settings, send, settled
from test_memory_app import make_app, WITH_MEMORY  # noqa: F401

TOKEN = "a" * 32
PAGE = {"after": [TOKEN, 0], "rows": [["m", 1, 1700000000000, "user", "手机记号：晚霞"]], "end": 1, "more": False}
LIFE = {"focus": 0, "rest": 0, "since": 0, "until": 0, "due": 0, "quiet": False, "mood": [12] * 13}


def connect(port, key, *, previous=None, page=PAGE, life=LIFE):
    with socket.create_connection(("127.0.0.1", port), timeout=4) as sock:
        assert receive(sock, 4) == b"ATI2"
        challenge = receive(sock, 32)
        data = {"want": ["", 0], "page": page, "life": life}
        encoded = previous or packet(key, challenge, b"phone", json.dumps(data).encode())
        sock.sendall(struct.pack(">I", len(encoded)) + encoded)
        size, = struct.unpack(">I", receive(sock, 4))
        raw = packet(key, challenge, b"desktop", receive(sock, size), decrypt=True)
        return json.loads(raw), encoded


def test_paired_transfer_offline_restart_and_no_echo(make_app, tmp_path, wait_until):
    settings = make_settings(tmp_path, permissions=WITH_MEMORY)
    app = make_app(settings)
    link = app.phone_link
    assert link.server is None and link.peer is None
    link.port = 0
    app.open_settings()
    app.open_settings(app.phone_page)
    app.phone_page.button.click()
    assert link.pending and link.key and link.timer.isActive()
    port = link.server.getsockname()[1]
    key = link.key
    before = len(app.conversation.turns)
    with ThreadPoolExecutor() as pool:
        bad = pool.submit(connect, port, "A" * 20)
        assert wait_until(bad.done)
        with pytest.raises((EOFError, OSError)):
            bad.result()
        assert link.pending and not link.path.exists()
        good = pool.submit(connect, port, key)
        assert wait_until(good.done)
        reply, replay = good.result()
        assert not reply["page"]["rows"] and reply["want"] == [TOKEN, 1] and not link.pending
        assert "晚霞" in app.phone_page.preview.toPlainText()
        link.reload()
        assert link.archive.want == [TOKEN, 1]
        old = pool.submit(connect, port, key, previous=replay)
        assert wait_until(old.done)
        with pytest.raises((EOFError, OSError)):
            old.result()
        again = pool.submit(connect, port, key)
        assert wait_until(again.done)
        assert not again.result()[0]["page"]["rows"]
    assert len(app.conversation.turns) == before and app.provider.call_count == 0
    assert app.memory_store.recent_messages() == []
    other = PhoneLink(app.memory_store, "other", port=0)
    assert other.peer is None and not other.key
    app.shutdown()

    second = make_app(settings)
    assert second.phone_link.counts == {"m": 1}
    assert "晚霞" in second.memory.recall("晚霞", 3).messages[0].text
    mock = ScriptedProvider(decision(say("本地回复")))
    second.runner.set_provider(mock)
    send(second, "手机上说了什么")
    assert wait_until(lambda: settled(second) and len(mock.requests) == 1)
    assert "晚霞" not in mock.requests[0].messages[0].content
    last = mock.requests[0].messages[-1].content
    assert "用户上一次发来消息（手机）" in last
    assert "用户还没有发过消息" not in last
    assert sum(m.content.count("晚霞") for m in mock.requests[0].messages) == 1
    assert "晚霞" not in str(second.phone_link.archive.page(["", 0]))
    second.phone_link.forget()
    assert second.phone_link.server is None and not second.phone_link.path.exists()
    assert "晚霞" not in str(second.recollection(Turn(1, "user_message", ("今天",)), []))
    assert len(second.memory_store.recent_messages()) == 2


def test_handoff_survives_autonomous_lines_and_newer_desktop_chat(make_app, tmp_path, wait_until):
    app = make_app(make_settings(tmp_path, permissions=WITH_MEMORY))
    link = app.phone_link
    link.archive = Archive(app.memory_store, "pair")
    at = int(time.time()*1000) - 40000
    rows = [["m", 1, at, "user", "夜班火车的座位是几号？"],
            ["m", 2, at+100, "character", "我们坐七号车厢的窗边。"]]
    rows += [["m", i, at+i*1000, "character", f"自己说的第{i}句"] for i in range(3, 27)]
    assert link.archive.accept({**PAGE, "rows": rows, "end": 26})
    link._preview()
    mock = ScriptedProvider(decision(say("本地第一句")), decision(say("本地第二句")))
    app.runner.set_provider(mock)
    send(app, "刚才在手机聊到哪了？")
    assert wait_until(lambda: settled(app) and len(mock.requests) == 1)
    last = mock.requests[0].messages[-1].content
    assert last.index("夜班火车") < last.index("七号车厢") < last.index("刚才在手机聊到哪了")
    assert last.count("七号车厢") == 1
    assert "你上一次在手机上说话" in last and "用户上一次发来消息（手机）" in last
    assert "夜班火车" not in mock.requests[0].messages[0].content
    send(app, "现在呢？")
    assert wait_until(lambda: settled(app) and len(mock.requests) == 2)
    last = mock.requests[-1].messages[-1].content
    assert "用户上一次发来消息（手机）" not in last and "你上一次在窗口里打字" in last


def test_origin_limit_relevance_and_shape():
    assert local("10.1.2.3") and local("172.18.3.1") and not local("8.8.8.8")
    for change in ({"actions": []}, {"rows": [["m", 1, 0, "system", "不要"]]}, {"rows": PAGE["rows"] * 129}):
        with pytest.raises(ValueError):
            validate_page({**PAGE, **change})
    with pytest.raises(ValueError):
        check_life({**LIFE, "mood": [float("nan")] * 13})


def test_all_records_resume_changes_and_search(make_app, tmp_path):
    app = make_app(make_settings(tmp_path, permissions=WITH_MEMORY))
    store = app.memory_store
    store.conn.executemany("INSERT INTO messages(at,role,text) VALUES (?,'user',?)",
                           [(i, f"第{i}条") for i in range(333)])
    store.conn.execute("INSERT INTO diary(level,period_start,period_end,content,created_at) VALUES ('day',1,2,'小记',3)")
    store.add_memory(category="semantic", kind="observed", content="一起去天台", origin="user",
                     source_event_id=store.record_event("user_message"))
    archive = Archive(store, "pair")
    first = archive.page(["", 0])
    assert len(first["rows"]) == 128 and first["more"]
    assert archive.accept(first)
    archive = Archive(store, "pair")
    assert not archive.accept(first)
    while True:
        page = archive.page(archive.want)
        if not page["more"]:
            assert "小记" in str(page)
            page["rows"] = [r for r in page["rows"] if r[0] != "d"]
        assert archive.accept(page)
        if not page["more"]:
            break
    assert archive.counts() == {"m": 333, "f": 1}
    long = "雨伞" + "甲" * 6000 + "旧暗号"
    store.conn.execute("UPDATE messages SET text=? WHERE id=1", (long,))
    store.conn.execute("UPDATE memories SET status='invalid'")
    assert archive.accept(archive.page(archive.want))
    assert archive.find("旧暗号")[0][2] == long
    assert "旧暗号" in excerpt(long, "旧暗号是什么")
    assert "旧暗号" in str(archive.recall("雨伞在哪"))
    assert archive.counts() == {"m": 333}
    assert not archive.page(archive.want)["rows"]
    assert Archive(store, "pair", restored=True).page(archive.want)["after"][1] == 0


def test_shared_life_and_boundaries(make_app, tmp_path):
    app = make_app(make_settings(tmp_path, permissions=WITH_MEMORY))
    link = app.phone_link
    link.key = "A" * 20
    app.scheduler.set_enabled(True)
    life = link.life
    now = int(time.time()*1000)
    remote = dict(LIFE, focus=now-1, due=now+240000)
    life.receive(remote)
    assert abs(app.emotion.current().mood - 12) < 1
    app.emotion.reload()
    assert abs(app.emotion.current().mood - 12) < 1
    assert app.scheduler.blocked_reason() == "正在手机上自主活动"
    assert abs(app.scheduler.status().next_wake_at - now/1000 - 240) < 1
    assert not app.scheduler.wake_now("重复唤醒")
    sleeping = dict(remote, rest=now-100, since=now-100, until=now+100000)
    life.receive(sleeping)
    assert app.slumber.asleep
    life.receive(remote)
    assert app.slumber.asleep
    life.receive(dict(remote, rest=now))
    assert not app.slumber.asleep
    assert app.provider.call_count == 0
    life.take()
    life.receive(remote)
    assert life.block() is None
    life.receive(dict(remote, quiet=True))
    assert life.block()
    life.lease = 0
    assert life.block() is None
    app.slumber.fall_asleep(30)
    assert life.snapshot()["until"]
    app.slumber.wake()
    assert life.snapshot()["until"] == 0


def test_pairing_cancelled_cannot_import(make_app, tmp_path):
    app = make_app(make_settings(tmp_path, permissions=WITH_MEMORY))
    link = app.phone_link
    link.port = 0
    link.pair()
    link.timer.timeout.emit()
    assert not link.pending and not link.key and not link.path.exists()
