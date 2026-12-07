# 版本变更记录 / Changelog

## [1.19.0] · 附加包 / Add-ons

- 新增「附加包」：想要才装的功能放在主程序外面。下载附加包的压缩包，整个解压出来，双击里面的「安装.cmd」，再把程序退出重开就装上了；双击「卸载.cmd」就卸了（不需要 Python）。也可以自己把附加包的文件夹放进数据文件夹的 `addons` 里（或者程序文件夹的 `addons`），删掉那个文件夹就是卸。见使用说明的「附加包」。
- 想把自己写的附加包给别人用：`python tools/pack_addon.py <附加包文件夹> <放压缩包的文件夹>`，打出来的压缩包里带着双击安装、卸载的脚本。
- 附加包是代码，和程序本身有一样的权限：只装你信得过的。程序不会自己下载、安装附加包，她也没有任何动作能装。装不上的不拖累主程序（她的窗口里出一行灰色的提示，原因在日志里）；启动时加 `--no-addons` 这一次不带附加包。
- 附加包能做的：每次请求里多给她看一段、先看一眼你发的消息、登记一种要她知道的事件（和窗口事件一样等一会儿合并成一次唤醒；暂停、免打扰、她睡着时不为它调用模型）、托盘菜单里多一项、「设置」里多一页、「提示词」里多一份。写法见 `docs/DEVELOPER_GUIDE.md` 的「附加包」。
- 第一个附加包是「遥控」，不在主程序里，在本仓库的 Releases 页单独下载；它的用法、许可和出处写在它自己的文件夹里。
- 数据文件夹的 `config/app.toml` 里主程序不认识的整段设置不再报错，留给附加包自己读（顶层写错的单个设置照样报错）。
- 不改数据库。

English: add-ons. Optional features now live outside the main program: unzip an add-on's archive and double-click `安装.cmd` to install it (`卸载.cmd` uninstalls; no Python needed), or drop the add-on's folder into `addons` in your data folder (or next to the program) yourself; then restart. `tools/pack_addon.py` packs an add-on folder into such an archive. Add-ons are code with the same rights as the program itself, so install only those you trust — the program never downloads or installs one on its own, and the character has no action that could. A broken or mismatched add-on is skipped and the program starts as usual; `--no-addons` skips them all for one run. The first add-on, Remote, is not part of the main program and is a separate download on the Releases page.

## [1.16.1] · 界面颜色 / Light theme

- 「设置」窗口最下面多了一行「界面颜色」：深色（默认）或亮色（白底橙色）。选了马上生效，下次启动还是这个。管「设置」窗口、托盘菜单、提示框；她自己的窗口不变。
- 「她的情绪」页的曲线图跟着明暗走（以前是写死的黑底）。

English: the Settings window now has an "界面颜色" row at the bottom to switch the settings window, menus and dialogs between dark (default) and a light theme with an orange accent. Her own window is not affected.

## [1.15.1] · 放回窗口的聊天记录照当时的样子；「设置」的标签自动分行 / Restored chat keeps its look; settings tabs wrap

- 重新打开程序时放回窗口的聊天记录：
  - 以前画过的图全堆在最上面、中间没有文字。现在图在它原来的位置上；比放回的那些话更早的图不放回。
  - 以前所有的话都变成她最后用的那个颜色和字号。现在每句话是当时的颜色和字号。
  - 她用大字喊的那句、她给的选项（点过以后的样子，不能再点）也放回来了；图是当时的大小。
- `history_on_start` 现在只算话的条数，这些话中间的图、选项不占名额。
- 「设置」窗口最上面的标签：一行放不下时自动分成几行，窗口多窄都能看到全部标签（以前是出两个小箭头）。
- 不改数据库。从 1.15.0 更新不用再点「允许新动作」。

English: when the program is reopened, the chat put back into the window now keeps its original order (pictures no longer pile up at the top), and every line keeps the colour and font size it had instead of taking her latest ones. Shouted lines and closed choices are restored too. The tabs at the top of the Settings window now wrap onto several rows instead of showing scroll arrows.

## [1.15.0] · 更多情绪、被冷落、她自己去睡觉 / Richer emotions, loneliness, real sleep

**更新之后要点一下**：「设置」→「能力」页点「允许新动作」，再勾上 L1 的「自己去睡觉」，她才能睡。没勾时困意一直是 50，其他和以前一样。

### 情绪

- **孤单**（第十种情绪，画在雷达图上，三小时消退一半）：很久没人理她（45 分钟以上）、她自己也没事做（无聊 40 以上）时往上走。
  - 你在电脑前却不理她：涨得快，还会跟着难过，孤单高了会有点生气。
  - 你不在电脑前，或者程序不知道你在不在：只是慢慢有点孤单。
  - 「在不在电脑前」只来自 L4 的「知道电脑前有没有人」（多久没动键盘鼠标），程序不看你在用什么软件。
  - 你发消息、点她的选项、动她的窗口，孤单就掉下去。
- **好久不见**：程序关了 8 小时、20 小时、3 天、7 天以上再打开，分档加孤单、难过、担心、生气。关了 1 小时以上，启动时程序如实告诉她关了多久。
- **更多表现**：内置的「情绪倾向」重写。原来的七段写得更多样，新增九段：很开心、很难过、很生气、被冷落、担心、吃醋、好久不见、刚睡醒、被吵醒，都写了窗口上的表现（大小、位置、透明度、字号、颜色、露不露面）。只写倾向，不写台词，做不做由她决定。
  - 你改过的 `prompts/tendencies.md`：你写了的段照你的，没写的段用内置的补上；不想要某一段，在那一段下面只写一个「无」字。
- **生气了可以把窗口藏起来**：你从托盘把窗口打开时程序会告诉她，她气没消可以再藏。她藏的被你连着打开 3 次之后，30 分钟里不能再藏（`permissions.toml` 的 `hide_times_before_wait`、`hide_wait_after_user_minutes`）。你亲手关掉的窗口她照旧不能自己打开。
- 三个新组合（她看不到名字）：孤单 + 难过、孤单 + 生气、孤单 + 无聊。她自己能说的心情多了「孤单」「困」。

### 睡觉

- **困意**（0 到 100，50 是不困也不特别精神）：醒着每小时涨 4，睡着每小时掉 35，熬到头也只要三个小时睡回来。困意高了精力低。程序关着的时间按睡着算。
- **新动作 `go_to_sleep`**（能力「自己去睡觉」，L1）：什么时候睡、睡多久都由她自己说，默认范围 10 分钟到 10 小时（`config/app.toml` 新增 `[rest]`）。
- **睡着时**：标题栏显示「· 睡着了」；不自主醒来，不调用模型；你发的消息先收着，窗口里用灰字说明一次，她醒来一起回；挪窗口、改大小她不知道。
- **怎么醒**：
  - 晃窗口、连着点、按住、拖着走，三分钟里够次数才醒：睡得浅 2 次，平时 3 次，还很困时 4 次。只发消息不会醒。
  - 托盘菜单「叫醒她」、「设置」→「她的情绪」页的「叫醒她」按钮：一定会醒。
  - 她自己定的闹钟响了会醒；到了她说的时间自己醒。
- **醒了以后**：程序把事实告诉她（几点睡到几点、怎么醒的、原本打算睡到几点、你发了几条消息）。没睡够被弄醒有一点起床气。要不要接着睡由她自己决定，程序不掷骰子。
- 睡着时关掉程序：下次打开，没到时间接着睡，过了就算自己醒了，收着的消息还在。
- 暂停、退出、停止当前动作，她睡着时照常能用。
- 说自己「困」「累」时，精力只会往下、困意只会往上。

### 其他

- 启动器（双击 `启动ATI.cmd`）：程序启动失败有时不提示（程序加载要两秒多，启动器只看开头两秒）。现在等到程序真的跑起来才算启动成功。
- 很长的时间写成「4 天」「4 天 5 小时」。
- 「聊天记录」页里她去睡写成一行灰字。
- 真实验收工具 `tools/sleep_eval.py`（默认不发请求）。新增测试 27 项。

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
