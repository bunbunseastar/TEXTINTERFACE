# 版本变更记录 / Changelog

## [1.14.2] · 运动感知、去 AI 腔、对话长度、操控电脑 / Motion sense, plain talk, context length, computer use

这一版包含 1.11.1 之后的全部改动。

### 运动感知（1.14.x）

- **身上的感觉**：窗口被按、被拖、被晃、被甩之后，她身上会留下感觉。
  - 按住的地方压感慢慢往上涨（不是一按就满），往旁边扩散；松开后慢慢退，默认 20 秒减半。
  - 点哪里就积在哪里。被晃会晕一阵，被拖会有余劲。
  - 她每次想事情时看到一段「你身上的感觉」，用话描述（例如「文字区右上角那块 10 秒前被按过，还有点麻，在退」），不报坐标和数字。
- **按住会叫醒她**：按住窗口某处 1.5 秒以上再松开，会叫醒她一次，告诉她按的是哪里。标题栏、四条边、四个角的按压只在 Windows 上读得到。
- **甩出去会滑**：快速拖着标题栏松手，窗口顺着滑一段、减速停下，不会滑出屏幕。
- **拖着有分量**（Windows）：拖动时窗口稍微落后于鼠标。
- **按住的地方发光**：窗口里被按的地方出现淡光。
- **拖到一半就叫醒她**（默认关，多花调用）。
- 这些都在「设置」→「运动感知」里开关、调参数。手感试验：`tools/motion_probe.py`（不调用模型）。

### 去 AI 腔（1.13.0）

- 按模型开关，在「模型配置」页最下面。没设过的，国产模型默认开，其他默认关。
- 开着时有两层：
  - 系统提示词最后加上「说话的样子」（不写台词，在「提示词」页可以改）；
  - 程序在她的话显示之前查一遍，毛病的分数到门槛就把毛病告诉她，让她自己重说一次，两次里用毛病少的。查的是冒号、破折号、「不是……是……」、括号里的动作、排比、对仗、金句、书面词、客服腔、播报自己在干什么、说得太长。程序不改写她的话。

### 对话长度（1.12.5–1.12.7）

- 原文攒到「原文最多几轮」（默认 20）时，最早的一半在后台压进摘要。摘要存在记忆里，关掉再打开也接得上。
- 原文一批一批地挪，DeepSeek 这类服务的前缀缓存能命中。
- 新页「设置」→「对话长度」：大概花多少 token、最近一次缓存命中了多少、现在的摘要。

### 操控电脑（1.12.0，新的能力等级 L7）

- 读工作区里的文件：文字、PDF、Word、PPT、电子书、图片、视频。
- 设闹钟、用默认浏览器打开网页（默认先问你）、锁屏（Windows）。每一样都有记录和每天的上限。
- 读文件和读网页一样两步隔离：她只看到摘录。新的模型用途「看图」。新依赖 `pypdf`、`python-docx`、`python-pptx`。记忆库升级到 v10。

### 其他

- 她可以自己把窗口置顶（L3）。你取消三次以后，30 分钟内她不再自己置顶，这也会让她生气或难过。
- 弹出来挡屏幕可以一直挡着，由她自己用 `pop_back` 回去（最长 30 分钟，到时程序替她放回去）。
- 全屏弹出时铺满整个屏幕。
- 一直在聊的时候，心情不再每条消息都涨，一段聊天涨一次。
- 「聊天记录」保留她当时的字号、颜色、喊的那句和窗口动作。
- 「记忆」页的「还没做完的事」可以标做完、标不做。
- 托盘菜单加了「重启」。
- HTTPS 改用操作系统自己的证书校验（新依赖 `truststore`），个别网站不再报证书错误。

English: motion sense (pressure that builds where you press, spreads and fades, dizziness after shaking; long presses wake her; flings glide with inertia; optional drag weight and glow; she reads it as plain words, never numbers); a per-model "plain talk" guard against stilted AI-style phrasing (prompt plus a checker that asks her to rephrase once); rolling history summaries with prefix-cache-friendly batching; computer use at L7 (read workspace files incl. PDF/Office/images/video, alarms, open URLs, lock screen); she can pin her own window; pop-outs can stay until she returns; chat history keeps her styles and window actions; HTTPS uses the OS trust store via truststore.

## [1.11.0] · 自主意愿与肢体表达 / Body language and wishes

- **肢体表达**：弹出来挡住屏幕（`pop_out`，不抢键盘焦点；每小时最多 3 次、一次最多 30 秒，免打扰和暂停时不做，你动了窗口她就停下）、抖一下跳一下（`wiggle`）、用很大的字喊一句（`shout`）。
- **情绪倾向**：新的内置提示词「情绪倾向」，无聊、开心……的时候把人常有的倾向告诉她，不写台词，做不做由她决定；可以在「设置」→「提示词」里改。
- **她想要的**：`want` 记进「设置」→「她想要的」，在 `workspace\<人设>\收到的` 里给每件东西建文件夹，你放进文件就算给了，她会被叫醒并知道收到了什么；也可以点「不给」。记忆库升级到 v9。
- 能力：L2 加「用很大的字喊一句」，L3 加「抖一下、跳一下」「弹出来挡住屏幕」，L5 加「向用户要东西」。已有的 `permissions.toml` 要在「能力」页点「允许新动作」。

English: new actions `pop_out` (jump in front of the screen without taking focus; limited per hour, never during do-not-disturb), `wiggle` and `shout`; a built-in "tendencies" prompt tells her what people often feel like doing when bored, happy and so on (never lines); `want` lets her ask for something, and dropping a file into that wish's workspace folder gives it to her.

## [1.10.0] · 情绪 / Emotions

- **她有了情绪**：心情（−100–100）、精力（0–100）、无聊（0–100）和一个标签，由程序按发生的事和时间计算，存在记忆库里（数据库升级到 v8，升级前自动备份）。
  - 你理她、点她的选项、晃她的窗口，心情变好；动作被拒绝、模型出错，心情变差；学完东西，心情和精力小涨；
  - 心情随时间回到平静，精力跟一天里的时间走，没人理就越来越无聊。
  - 思路借自 [dsh-emotion](https://github.com/Fyue7/dsh-emotion)（MIT），用 Python 重写，事件换成了她生活里的事。
- **她自己说**：决定里可以带 `feeling`（十四个心情词之一、强度 1–3、一句为什么），程序把心情往她说的方向拉一大步，但不完全照搬。
- **能力**：L1 新增「感受自己的情绪」。开放后她每次做决定时看得到「你现在的状态」；没有开放时照样计算，只是她不知道。
- **「设置」→「她的情绪」**：现在的状态、某一天的曲线、每一次变化的时间和原因（双击看详情）；可以让她回到平静。她的窗口里不显示。
- **九种情绪和组合**（借自 [dsh-emotion-state](https://github.com/zxl176463834/dsh-emotion-state)，MIT）：好奇、开心、担心、难过、无聊、疲惫、吃醋、生气、惊讶，各自消退；两种同时偏高时是一个组合（委屈、心疼、来劲……八条），告诉她时只说哪两种偏高，不说名字。「她的情绪」页有雷达图。记忆库升级到 v8。

English: the character now has a mood, energy and boredom computed from events and time of day (idea from dsh-emotion, MIT), plus nine basic feelings with their own decay and eight combinations (from dsh-emotion-state, MIT; combinations are never named to her), shown as a radar chart. She can state her own feeling in a decision, which pulls the numbers toward it. New L1 capability "感受自己的情绪" (feel her own emotions) and a new settings page 「她的情绪」 (her emotions) with a daily curve and every change with its cause.

## [1.9.2] · 2026-12-05 · 第一次公开发布 / First public release

这是第一个公开的版本，包含到目前为止的全部功能：

- **文字身体**：
  - 黑色文字窗口，逐字打字；
  - 改字号和颜色、移动、缩放、透明度、最小化、显示和隐藏；
  - 给用户出可以点的选项、画像素小图（最大 64×64 格）；
  - 托盘菜单：暂停、免打扰、停止、退出。
- **动作系统**：
  - 角色的一切行为都是经过注册和参数校验的动作；
  - `config/permissions.toml` 是上限，能力分 L0–L6 七级开放，每一项也能单独开关；
  - 频率、尺寸、位置都有限制；
  - 她不能阻止用户暂停或退出，也不能重新打开用户亲手关掉的窗口。
- **模型**：
  - 统一的后端接口：OpenAI 兼容接口（DeepSeek、智谱、OpenAI、Kimi、硅基流动、OpenRouter……）、Claude 原生接口、Ollama 本地模型，还有不需要密钥的测试后端；
  - 每种用途可以单独选模型：对话、记忆整理、反思、向量、网页摘录、自主学习。
- **自主活动**：
  - 由事件和调度器驱动；
  - 她可以决定下次什么时候醒来；
  - 有每天的调用上限；
  - 用户发消息时总是优先。
- **长期记忆**：
  - SQLite，带迁移、自动备份和恢复；
  - 记忆有类别、来源和可信度，矛盾时两条都留着；
  - 向量 + 字面的混合回想；
  - 遗忘曲线和巩固；
  - 每晚「睡一觉」：日记、周记、人生章节，以及记忆之间的联想；
  - 记得定了日子的事，到了那天叫醒她；
  - 可以导出成 Markdown 或 JSON。
- **自我认识**：
  - 习惯、偏好、看法从多次经历中形成，要有证据；
  - 独立的审查员检查它和核心人格冲不冲突；
  - 默认逐条由用户批准，可以撤回、回到某一天；
  - 定期做人格体检。
- **人设**：
  - 核心人格、称呼、资料库都在人设文件夹里，程序内置的规则和人设分开；
  - 自带示例人设「小满」；
  - 可以在「设置」→「人设」里新建和切换。
- **上网（只读）**：
  - 可以换搜索服务：DeepSeek、智谱、博查、Tavily、Brave、SearXNG；
  - 网页经过一次没有任何动作可用的摘录，她只看到摘录；
  - 发出去之前检查有没有个人信息，网站名单、每天的次数都可以设，每一次都记在上网记录里。
- **自主学习**：
  - 她记下想了解的事，自己决定什么时候在后台去学；
  - 读书笔记带出处，可信度有上限，看法和事实分开记；
  - 「设置」→「她在学什么」里能看到每一次学了什么，可以暂停学习、改每天的次数。
- **使用**：
  - 「设置」窗口（模型配置、自主活动、人设、提示词、记忆、聊天记录、她的变化、上网、她在学什么、能力、运行状态、启动与退出）；
  - 数据都放在「文档\Augustine」，和程序分开；
  - 可以开机启动，同一时间只运行一个；
  - 可以打包成不需要 Python 的 `Augustine.exe`。
