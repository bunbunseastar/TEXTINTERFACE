"""开发用的假模型服务（OpenAI 兼容），只听本机 127.0.0.1。

虚拟手机通过 10.0.2.2 连到这里。用来检验手机版「联网 → 回话 → 校验 → 动作」这条线，不用真的密钥。
回话都带着 [fake] 标记：是测试用的固定内容，不是模型写的。

按用户最后一句话里的关键词决定怎么回：
  move    打一句字，再把窗口挪到左上
  big     窗口变大、字变大
  silent  不说话
  bad     先回一句不合协议的话，被要求改正后再回合规的
  e401    密钥被拒绝
  e429    一直说太频繁
  e500    先出错一次，再正常
  slow    8 秒后才回
  wait    先等 20 秒再说话
  remember  用 remember 把这句话记进长期记忆（重要程度 5），再打一句字
  style   换大字号、换颜色说一句，大喊一句，再换小字说一句
  task    用 remember 记一件没做完的事，日子定在今天
  recall  用 recall 查这句话里 recall 后面的词；几秒后她会再醒一次，那一次把查到几条打出来
  nap     说一句「我去睡了」，并且真的用 go_to_sleep（nap 后面跟数字就是睡多少分钟，不跟就不写）
  onlysay 只说「我去睡了」、不带动作；程序把这件事告诉她以后，补上 go_to_sleep
  justsay 只说「我去睡了」、不带动作；程序告诉她以后，照原样再回一次（不睡）
  feel    说一句话，并且附带 feeling（开心，强度 3）
  其他    回显

每次请求还会报：动作表里有没有 go_to_sleep、协议里提没提 feeling 和 next_wake_seconds，
以及「你现在的状态」那一段（程序算的数，照抄出来核对）。

每次请求还会报：系统提示里说的是「记忆能用」还是「不能用」、动作表里有没有 remember，
以及这一次附上的「相关的长期记忆」「还没做完的事」「上一次程序运行」三段（都是测试时自己打的字）。

「空闲时整理记忆」的请求（系统提示以「你在帮…整理记忆」开头）单独回：
  用户说过的话里带 fact 的，每句记成一条长期记忆（[fake-extract] 开头）；带 plan 的记成一件事项；
  另外故意多写一条来源事件不存在的，检验程序会不会把它挡掉。
  /control?extract=ok|bad|e500 可以改成回一段不是 JSON 的话，或者出错。

她自己醒来的那几轮（没有用户的话）怎么回，用浏览器或 curl 打这个地址来定：
  http://127.0.0.1:8765/control?wake=say|silent|slow|two|e500&next=秒数
  say     打一句「[fake] woke: 事件种类」（默认）
  silent  不说话
  slow    8 秒后才回
  two     连着打两句长的（用来试「她说到一半用户发消息」）
  e500    一直出错
  next    附带 next_wake_seconds（不写就不带）
"""
import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

KEY = "sk-fake-0000"
state = {"posts": 0, "rejected_format": False, "e500": 0, "wake": "say", "next": None, "wakes": 0, "extract": "ok", "extracts": 0}
lock = threading.Lock()


def log(*parts):
    print(time.strftime("%H:%M:%S"), *parts, flush=True)


def say(text):
    return {"action": "type_text", "params": {"text": text}}


def decide(event, corrected, reminded=False):
    if "nap" in event:
        digits = "".join(ch for ch in event.split("nap", 1)[1] if ch.isdigit())
        params = {"minutes": int(digits)} if digits else {}
        return [say("[fake] 我去睡了"), {"action": "go_to_sleep", "params": params}]
    if "choose" in event:
        return [say("[fake] pick one"), {"action": "offer_choices", "params": {"options": ["apple", "banana"]}}]
    if "draw" in event:
        heart = [".11.11.", "1111111", "1111111", ".11111.", "..111..", "...1..."]
        return [
            say("[fake] a heart"),
            {"action": "draw_picture", "params": {"rows": heart, "colors": ["#ff6b81"], "clickable": True, "label": "heart"}},
        ]
    if "onlysay" in event:
        if reminded:
            return [say("[fake] 我去睡了"), {"action": "go_to_sleep", "params": {"minutes": 30}}]
        return [say("[fake] 我去睡了")]
    if "justsay" in event:
        return [say("[fake] 我去睡了")]
    if "move" in event:
        return [say("[fake] moving"), {"action": "move_window", "params": {"x": 16, "y": 80}}]
    if "big" in event:
        return [
            {"action": "resize_window", "params": {"width": 330, "height": 300}},
            {"action": "set_font_size", "params": {"size": 18}},
            say("[fake] bigger now"),
        ]
    if "style" in event:
        # 换字号、换颜色、说一句、大喊一句、再换小字说一句：用来看重新打开以后是不是照原样摆回来
        return [
            {"action": "set_font_size", "params": {"size": 22}},
            {"action": "set_text_color", "params": {"color": "#FFCC66"}},
            say("[fake] big yellow"),
            {"action": "shout", "params": {"text": "HEY!"}},
            {"action": "set_font_size", "params": {"size": 10}},
            say("[fake] small yellow"),
        ]
    if "silent" in event:
        return []
    if "wait" in event:
        return [{"action": "wait", "params": {"seconds": 20}}, say("[fake] waited")]
    if "bad" in event:
        return [say("[fake] fixed after correction")] if corrected else None
    if "remember" in event:
        memory = {"content": "[fake] user said: " + event[:80], "category": "semantic", "kind": "user_stated", "importance": 5}
        return [{"action": "remember", "params": memory}, say("[fake] remembered")]
    if "task" in event:
        todo = {"content": "[fake] todo: " + event[:80], "category": "task", "due": time.strftime("%Y-%m-%d")}
        return [{"action": "remember", "params": todo}, say("[fake] noted a task for today")]
    if "recall" in event:
        query = event.split("recall", 1)[1].strip() or "fake"
        return [{"action": "recall", "params": {"query": query[:60]}}, say("[fake] recalling: " + query[:40])]
    return [say("[fake] you said: " + event[:60])]


def extract(text):
    """整理记忆：从「最近真实发生的事」里挑。只认用户说的、带 fact / plan 的话。"""
    memories, tasks = [], []
    event_id = None
    for line in text.split("\n"):
        if line.startswith("[事件 #"):
            try:
                event_id = int(line[len("[事件 #"):].split("]", 1)[0])
            except ValueError:
                event_id = None
        elif event_id is not None and line.startswith("  用户："):
            said = line[len("  用户："):].strip()
            if "fact" in said:
                memories.append({
                    "category": "semantic", "kind": "user_stated", "content": "[fake-extract] " + said[:60],
                    "source_event_id": event_id, "importance": 3, "confidence": 0.9,
                    "conflicts_with": [], "replaces": [], "emotion": "", "emotion_intensity": 0, "gist": "[fake-extract] gist",
                })
            if "plan" in said:
                tasks.append({"content": "[fake-extract] todo: " + said[:60], "source_event_id": event_id, "due": None})
    # 故意写一条来源不存在的：程序应该不采用
    memories.append({
        "category": "semantic", "kind": "observed", "content": "[fake-extract] this one has no real source",
        "source_event_id": 99999999, "importance": 1, "confidence": 0.5,
        "conflicts_with": [], "replaces": [], "emotion": "", "emotion_intensity": 0, "gist": "",
    })
    return {"memories": memories, "tasks": tasks, "finished_tasks": []}


def section(text, title):
    """用户消息里某一段（==== 标题 ====）的内容；没有这一段时返回 None。"""
    marker = "=" * 20 + " " + title + " " + "=" * 20
    if marker not in text:
        return None
    return text.rsplit(marker, 1)[1].split("=" * 20, 1)[0].strip()


def recall_counts(text):
    """上一次 recall 的结果里各查到几条；没有 recall 的结果时返回 None。"""
    results = section(text, "你上一次动作的执行结果")
    if results is None:
        return None
    for line in results.split("\n"):
        if "recall：成功" in line and "返回：" in line:
            try:
                data = json.loads(line.split("返回：", 1)[1])
            except ValueError:
                return None
            return {key: len(data.get(key, [])) for key in ("memories", "messages", "tasks")}
    return None


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def reply(self, status, data):
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except OSError:
            log("   (对面已经挂断)")

    def authed(self):
        return self.headers.get("Authorization") == "Bearer " + KEY

    def do_GET(self):
        if self.path.startswith("/control"):
            # 只有本机连得到这里：定一下她自己醒来时怎么回
            query = dict(pair.split("=", 1) for pair in self.path.partition("?")[2].split("&") if "=" in pair)
            with lock:
                if "wake" in query:
                    state["wake"] = query["wake"]
                if "next" in query:
                    state["next"] = float(query["next"]) if query["next"] else None
                if "extract" in query:
                    state["extract"] = query["extract"]
                now = {
                    "wake": state["wake"], "next": state["next"], "wakes": state["wakes"], "posts": state["posts"],
                    "extract": state["extract"], "extracts": state["extracts"],
                }
            log("CONTROL", now)
            return self.reply(200, now)
        log("GET", self.path, "密钥对" if self.authed() else "密钥不对")
        if not self.authed():
            return self.reply(401, {"error": {"message": "Incorrect API key provided"}})
        if self.path.rstrip("/") == "/v1/models":
            return self.reply(200, {"object": "list", "data": [{"id": "fake-flash"}, {"id": "fake-pro"}, {"id": "fake-image"}]})
        self.reply(404, {"error": {"message": "not found"}})

    def extraction(self, body, messages, raw):
        """空闲时整理记忆的那种请求。只报数目和称呼在不在，不抄内容以外的东西。"""
        with lock:
            state["posts"] += 1
            state["extracts"] += 1
            number, count, mode = state["posts"], state["extracts"], state["extract"]
            fmt = (body.get("response_format") or {}).get("type")
            reject = fmt is not None and not state["rejected_format"]
            if reject:
                state["rejected_format"] = True
        text = messages[-1]["content"]
        events = text.count("[事件 #")
        log(
            f"POST #{number} 整理记忆 #{count} model={body.get('model')} 消息={len(messages)}条 "
            f"系统提示={len(messages[0]['content'])}字 结构化={fmt} 事件={events}件 用户的话={text.count(chr(10) + '  用户：')}句"
        )
        log(f"   系统提示里出现的记号：{[w for w in ('阿澄', '小周', '小满') if w in messages[0]['content']]}")
        for title in ("已经记得的相关记忆：", "还没做完的事："):
            if title in text:
                part = text.split(title, 1)[1].split("\n\n", 1)[0].strip()
                log(f"   [{title}] {len(part.splitlines())} 行")
        if reject:
            log("   → 400（装作不支持 response_format）")
            return self.reply(400, {"error": {"message": "response_format is not supported by this model"}})
        if mode == "e500":
            log("   → 500（整理记忆）")
            return self.reply(500, {"error": {"message": "internal error"}})
        if mode == "bad":
            content = "sorry, this is not JSON"
            log("   → 不是 JSON 的输出")
        else:
            result = extract(text)
            content = json.dumps(result, ensure_ascii=False)
            log(f"   → 记忆 {len(result['memories'])} 条（其中 1 条来源是假的），事项 {len(result['tasks'])} 件")
        self.reply(200, {
            "choices": [{"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": len(raw) // 2, "completion_tokens": len(content) // 2, "prompt_cache_hit_tokens": 0},
        })

    def look(self, body, messages, raw):
        """「给她看」（B1）那一次单独的看图或摘录：报一下收到了什么（不抄内容），回一段带 [fake-look] 的描述。"""
        user = messages[-1]["content"]
        images, text = [], ""
        if isinstance(user, list):
            for part in user:
                if part.get("type") == "image_url":
                    images.append(part["image_url"]["url"])
                elif part.get("type") == "text":
                    text += part.get("text", "")
        else:
            text = user
        vision = messages[0]["content"].startswith("你是看图员")
        tools = "tools" in body or "动作协议" in messages[0]["content"]
        log(f"POST 看图/摘录 model={body.get('model')} 看图={vision} 图片={len(images)}张 "
            f"每张={[len(u) for u in images]}字符 文字={len(text)}字 带动作={tools}")
        if images:
            log(f"   图片的开头：{[u[:30] for u in images]}")
        if vision:
            result = {"description": f"[fake-look] 看到 {len(images)} 张图", "text": "", "warning": ""}
        else:
            body_text = text.split("<<<文件内容开始>>>", 1)[-1].strip()
            result = {"summary": f"[fake-digest] 文件开头是：{body_text[:20]}", "points": ["[fake] 第一条"], "warning": ""}
        content = json.dumps(result, ensure_ascii=False)
        return self.reply(200, {
            "id": "fake-look", "object": "chat.completion", "model": body.get("model"),
            "choices": [{"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": len(raw) // 2, "completion_tokens": len(content) // 2},
        })

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length).decode("utf-8")
        if not self.authed():
            log("POST", self.path, "密钥不对")
            return self.reply(401, {"error": {"message": "Incorrect API key provided"}})
        if self.path != "/v1/chat/completions":
            return self.reply(404, {"error": {"message": "not found"}})
        body = json.loads(raw)
        messages = body.get("messages", [])
        last = messages[-1]["content"] if messages else ""
        first = messages[0]["content"] if messages else ""
        if first.startswith("你在帮") and "整理记忆" in first[:40]:
            return self.extraction(body, messages, raw)
        if first.startswith("你是看图员") or first.startswith("你是文件摘录员"):
            return self.look(body, messages, raw)
        users = [m["content"] for m in messages if m["role"] == "user"]
        current = users[-1] if users else ""
        corrected = current.startswith("程序说明") or "程序说明：你上一次的输出无法执行" in current
        # 她只说了去睡、没带动作，程序把这件事告诉她、让她重新输出的那一次
        reminded = current.startswith("（程序说明）你刚才这次输出还没有执行")
        # 当前事件里用户的原话：最后一段 """ … """ 之间
        source = users[-2] if (corrected or reminded) and len(users) >= 2 else current
        parts = source.split('"""')
        # 只看最后一句：之前没回上的事件会和这一次的并在同一条消息里，不能让旧的关键词接着起作用
        event = parts[1::2][-1].strip() if len(parts) >= 3 else ""
        earlier = len(parts[1::2]) - 1 if len(parts) >= 3 else 0
        fmt = (body.get("response_format") or {}).get("type")
        # 这一次是什么事件：最后一个「事件」小节里的「类型：」
        kind = source.rpartition("类型：")[2].split("\n", 1)[0].strip() if "类型：" in source else "?"
        autonomous = kind != "user_message"
        with lock:
            state["posts"] += 1
            number = state["posts"]
            if autonomous:
                state["wakes"] += 1
            wake_mode, wake_next, wake_count = state["wake"], state["next"], state["wakes"]
        log(
            f"POST #{number} model={body.get('model')} 消息={len(messages)}条 "
            f"系统提示={len(messages[0]['content']) if messages else 0}字 结构化={fmt} "
            f"历史里她的决定={sum(1 for m in messages if m['role'] == 'assistant')}条 事件={event!r} 同一条消息里更早的原话={earlier}段"
        )

        # 程序写给她的事实（为什么醒、之前发生了什么、自主活动现状）：这些不是用户的话，照抄出来核对
        tail = source.rpartition("类型：")[2]
        facts = [line for line in tail.split("\n") if line.startswith("- ")]
        log(f"   类型={kind} {'自己醒来 #' + str(wake_count) if autonomous else '用户消息'}；程序写的事实 {len(facts)} 条：")
        for line in facts:
            log("     " + line)
        if "= 自主活动 =" in tail:
            status = tail.split("自主活动 " + "=" * 20, 1)[1].split("=" * 20, 1)[0]
            for line in status.strip().split("\n"):
                log("     [自主活动] " + line)
        log(f"   「这段时间」小节：{'有' if '= 这段时间 =' in current else '没有'}；最近的交流：{[l for l in tail.split(chr(10)) if l.startswith('用户上一次') or '用户还没有发过消息' in l or '第一条消息' in l]}")

        # 人设有没有真的带上：只报几个记号在不在，不抄内容
        system = messages[0]["content"] if messages else ""
        marks = [w for w in ("阿澄", "小周", "小满", "多雨的海边小城", "测试导入用的假人设") if w in system]
        log(f"   系统提示里出现的记号：{marks}；这一条里提到的称呼：{[w for w in ('小周',) if w in current]}")

        # 记忆：系统提示里怎么说的、动作表里有没有、这一次附上了哪几段
        remembers = "能用" if "你的经历会保存下来" in system else ("不能用" if "外部记忆系统现在不能用" in system else "没提")
        tidy = "程序也会替她整理" if "程序在你空闲的时候也会单独整理一次" in system else "只有她自己记的"
        log(f"   记忆：系统提示说{remembers}（{tidy}）；动作表里{'有' if '- remember：' in system else '没有'} remember")
        for title in ("相关的长期记忆", "还没做完的事", "上一次程序运行"):
            body = section(current, title)
            if body is not None:
                log(f"   [{title}]")
                for line in body.split("\n"):
                    log("     " + line)
        found = recall_counts(current)
        if found is not None:
            log(f"   上一次 recall 的结果：{found}")

        # 情绪和睡觉：协议里有没有这几样、这一次附没附「你现在的状态」
        log(
            f"   动作表里{'有' if '- go_to_sleep：' in system else '没有'} go_to_sleep；"
            f"协议里{'提了' if chr(34) + 'feeling' + chr(34) in system else '没提'} feeling、"
            f"{'提了' if 'next_wake_seconds' in system.split('动作协议', 1)[-1].split('目前可以使用的动作', 1)[0] else '没提'} next_wake_seconds"
        )
        mood = section(source, "你现在的状态")
        if mood is not None:
            log("   [你现在的状态]")
            for line in mood.split(chr(10)):
                log("     " + line)
        if reminded:
            log("   这一次是程序告诉她「说了去睡却没带动作」以后让她重新输出的")

        # 第一次带 response_format 的请求：装作不支持，检验程序会不会自己换成更简单的方式
        with lock:
            reject = fmt is not None and not state["rejected_format"]
            if reject:
                state["rejected_format"] = True
        if reject:
            log("   → 400（装作不支持 response_format）")
            return self.reply(400, {"error": {"message": "response_format is not supported by this model"}})

        if "e401" in event:
            return self.reply(401, {"error": {"message": "Incorrect API key provided"}})
        if "e429" in event:
            log("   → 429")
            return self.reply(429, {"error": {"message": "Rate limit reached, slow down"}})
        if "e500" in event:
            with lock:
                state["e500"] += 1
                first = state["e500"] % 2 == 1
            if first:
                log("   → 500（下一次正常）")
                return self.reply(500, {"error": {"message": "internal error"}})
        if "slow" in event:
            log("   … 8 秒后才回")
            time.sleep(8)

        extra = {}
        if autonomous:
            if wake_mode == "e500":
                log("   → 500（自己醒来）")
                return self.reply(500, {"error": {"message": "internal error"}})
            if wake_mode == "slow":
                log("   … 8 秒后才回")
                time.sleep(8)
            if wake_mode == "silent":
                actions = []
            elif wake_mode == "two":
                actions = [say("[fake] first line, typed slowly so the user can interrupt it " + "." * 40), say("[fake] second line")]
            elif found is not None:
                actions = [say(f"[fake] recall gave: {found['memories']} memories, {found['messages']} messages, {found['tasks']} tasks")]
            else:
                actions = [say(f"[fake] woke: {kind} #{wake_count}")]
            if wake_next is not None:
                extra["next_wake_seconds"] = wake_next
        else:
            actions = decide(event, corrected, reminded)
            if "feel" in event:
                extra["feeling"] = {"mood": "开心", "intensity": 3, "why": "[fake] testing feeling"}
        if actions is None:
            log("   → 不合协议的输出")
            content = "I am here, this is not JSON"
        else:
            content = json.dumps({"actions": actions, **extra}, ensure_ascii=False)
            log("   → 动作：" + "、".join(a["action"] for a in actions) if actions else "   → 沉默")
        self.reply(200, {
            "choices": [{"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": len(raw) // 2, "completion_tokens": len(content) // 2, "prompt_cache_hit_tokens": 0},
        })


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8765
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.daemon_threads = True
    log(f"假模型服务在 127.0.0.1:{port} 上等着（只有本机连得到）")
    server.serve_forever()
