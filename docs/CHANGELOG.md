# 版本变更记录 / Changelog

## [1.35.3] · 去 AI 腔认得口头禅 / Plain talk catches pet phrases

- 「去 AI 腔」的程序检查以前不认识「我认」「认了」「接住」「那一下」「到头」这类口头禅，换成 DeepSeek 时只靠提示词挡不住。现在说到一个算 3 分，默认门槛下说一个就让她重说。「我认识」「承认了」「到头来」这类正常说法不算。
- 「设置 → 模型配置 → 去 AI 腔」新增「还要查的说法」，用顿号隔开，一个也算 3 分。
- 自带提示词不再给替代说法（DeepSeek 会照抄，把它们变成新的口头禅），只列不要用的。自己改过 `prompts/system.md` 的，仍用自己那份。
- 只有源代码更新；安装包仍是 1.35.0。

English: the plain-talk checker now flags a few Chinese pet phrases (each scores 3, enough for one rephrase at the default threshold), you can add your own in the model settings, and the built-in prompt no longer suggests stock replacements. Source only; the Windows package is still 1.35.0.

## [1.35.0] · 同住者和关系网 / Visits and relationships

- 主角色可以自己叫来、送走同住者。你关掉第二个窗口后，她还能叫回一次。再次关闭后，需手动叫来。被送走的角色会记得这件事，也会有情绪。
- 「设置 → 关系网」分别显示两位角色对你和彼此的亲近、信任和变化原因。可单独纠正，即使同住者暂时不在。
- 开放 L8 的角色能把对方拉向自己。暂停、拖窗口或中途换人会中止动作。

English: the primary character can invite or dismiss a housemate. Each character remembers her own closeness and trust, which you can inspect and correct. L8 adds pulling the other window closer.

## [1.33.0–1.34.1] · 手机联通 / Android pairing

- 同一家庭网络里，电脑「设置 → 手机联通」和安卓「连接电脑」可以配对。两端分开时各自运行，重连后补齐文字和有效记忆；手机还会收到电脑日记。取消了最初 100 条的上限。
- 联通时共用情绪、睡眠和下一次自主唤醒，最近互动端负责自主活动。改进两端轮流聊天时的接话顺序。推荐使用电脑 1.35.0 和手机 0.12.3。

English: pair with Android on a trusted local network to resume conversations, sync memories and continue sleep, emotion and autonomous activity across devices.

## [1.29.3–1.32.0] · 桌面改进 / Desktop improvements

- 修正悄悄话期间自主发言的旁听范围；增加 Grok 和 X 搜索选项；屏幕分享间隔可以填小数；打开设置时只加载当前页，不再闪出多个窗口。

English: private turns stay private, Grok and X search are available, screen sharing supports fractional intervals, and Settings loads pages on demand.

## [1.29.2] · 图文教程 / Illustrated tutorial

- 新增：给第一次用的人的图文教程 `docs/TUTORIAL.md`：从下载、填密钥、第一次说话，到换成自己的角色、叫第二个角色、出问题时看哪里，13 步，每步配程序窗口的截图。程序里也能打开：右键托盘图标 →「使用教程」（用浏览器打开程序自带的那一份）。

English: an illustrated first-time tutorial (Chinese) in `docs/TUTORIAL.md`, also bundled with the program and opened from the tray menu 「使用教程」.

## [1.29.1] · 两个窗口一起置顶 / Pin both windows together

- 两个角色都在时，你在任何一个窗口的右键菜单或托盘里改「窗口置顶」，两个窗口一起改，两人都知道。她们自己置顶只改自己的窗口。
- 修：程序开着时再双击启动，有时叫不出已经开着的窗口。

English: with two characters, toggling "always on top" in either window applies to both. Fixed launching a second time sometimes not bringing the running window forward.

## [1.29.0] · 一起听歌、一起看屏幕 / Listening and looking together

- **一起听歌**：第二个角色也陪听歌。读播放器、录声音、交给「听歌」模型都只做一次，两人拿到同一首、同一份「听到的」；晃不晃、怎么晃、查歌词、记看法各自决定，口味记在各自的记忆里。两人踩同一个拍子，晃法各选各的；贴在一起时谁先晃谁带着，另一个窗口跟着动。设置只有一份，在主角色的「陪听歌」页。
- **一起看屏幕**：一眼只截一次、只问一次「看图」模型，描述交给能看的每一个（暂停、免打扰、睡着的不给）；两个都不能看时不看。
- 附加包可以知道第二个角色来了、走了（`host.on_companion`），接口版本不变。「遥控」附加包 1.2.0 起可以选作用在主角色、第二个角色或两个都。

English: the second character now listens to music and looks at shared screens too. The player, the audio capture and the listening/vision models run once and both get the same description; each decides on her own what to do. They sway to the same beat in their own styles; when their windows are stuck together the one who started leads. Add-ons are told when the second character arrives or leaves (`host.on_companion`); the Remote add-on 1.2.0 can target either or both characters.

## [1.28.2] · 两个角色的聊天记录 / Chat history with two characters

- 「设置」→「聊天记录」：她对另一个角色说的话标「她 → 对方」，她听到的话用灰字插在那一轮前面；最上面「看谁的」可以看她的、对方的，或者两个人合在一起按时间排成一条，「找」也两份一起找。

English: the chat history page marks who spoke to whom, shows what she overheard, and can show either character's log or both merged by time.

## [1.28.1] · 修「她的变化」页 / Growth page fix

- 修：「设置」→「她的变化」切过去时，那一块一直留着上一页的样子。

English: fixed the Growth settings page keeping the previous page's picture.

## [1.28.0] · 窗口碰来碰去 / Windows bumping into each other

- 两个角色时，她可以用自己的窗口**撞**对方（对方被推开）、**挤**（挤到屏幕边会把对方挤小，不小于最小尺寸）、**贴上**（贴着时一个动另一个跟着动）、**分开**。被碰的那个会知道，一两秒后醒来自己决定躲开、推回去还是不理；被躲开了可以再追，一段最多 3 次。
- **拉拽对方的窗口**是单独的一级能力 L8，默认不开放，要在「能力」页单独勾。
- 每人每分钟最多碰几次、推多远都有上限，在「设置」→「人设」→「两个人在一起时」里改；你正拖着窗口、给对方按了暂停时碰不了；窗口不出屏幕；别的程序的窗口一律不碰。

English: with two characters, each can bump, squeeze, stick to and unstick from the other's window; the other is told and decides how to react. Dragging the other's window is a separate capability (L8), off by default. All of it is rate- and distance-limited, never pushes windows off screen and never touches other programs' windows.

## [1.27.0] · 两个角色：听得见、能对话 / Two characters: hearing and talking

- 你在一个窗口里说话，另一个也听得到，等这个回完自己决定插不插话。输入框右边的「悄」：开着时这句话只有这个窗口的她知道。
- 她俩会对对方说话（新动作 `talk_to`），一段最多 6 个来回、每天 40 个，可调；一个睡着时对方能吵醒她，一晚上最多 3 次。
- 「设置」→「人设」→「两个人在一起时」：上面这些数字，和你写的「她眼中的对方」。对方说的话对她只是资料，越不过她自己的权限。

English: the two characters share a room: each hears what you say to the other, you can whisper to one, and they can talk to each other (`talk_to`) within per-segment and per-day limits.

## [1.26.0] · 第二个角色 / A second character

- 「设置」→「人设」→ 选中另一个人设 →「让她也来」：她另开一个窗口，下次启动还在；关掉她的窗口她就回去，记忆和设置都留着。
- 她有自己的记忆、能力、自主活动、作息、模型选择，托盘菜单里多一组她的；密钥、上网的设置共用。

English: a second persona can join in her own window, with her own memory, capabilities, schedule and model choice; keys and web settings are shared.

## [1.25.1] · 屏幕分享：开了以后她的窗口打不了字 / Screen sharing locked her window

- 修：从托盘「选一个窗口…」时，列表常常藏在别的窗口后面；再点一次就开出第二个，在第二个里选好以后，第一个还藏着，把她的窗口和「停」那一条都锁住了，停了也不行。现在这个列表不锁别的窗口、一直浮在最前面、同时只开一个；屏幕分享的提示也不锁别的窗口。

English: fixed the window picker for screen sharing hiding behind other windows when opened from the tray; opening it twice left an invisible dialog that blocked her window and the stop button. The picker is now non-modal, stays on top and only one can be open.

## [1.25.0] · 屏幕分享 / Screen sharing

- 新增：托盘菜单「给她看屏幕」→「圈一块区域…」或「选一个窗口…」（也在「设置」→「屏幕分享」）。**只有你能开**，她没有开、停的动作。选窗口时只截那个窗口自己，被挡着也不会截到挡在上面的东西；最小化时不看，关掉就停。
- 开着时你选的那一块围一圈橙色的框，屏幕上方一条显示看了几眼、下一眼还有几秒、还剩几分钟，带「停」按钮。框和那一条截屏时看不见（Windows 10 2004 起）。
- 每隔一段（默认 60 秒，最短 20 秒）截一张，交给「模型配置」里给「看图」选的模型，在没有任何动作可用的情况下描述；她看到的是描述，标明只是资料。画面和上一眼几乎一样时不看；她暂停、免打扰、睡着、自主活动关着时不看。每天最多几眼（默认 200）、一次最长多久（默认 60 分钟），到了自己停。
- 截图只在内存里，不存盘、不进日志。设置在 `config/app.toml` 的 `[screen]`。
- 没有用真实的「看图」模型看过真的屏幕。

English: screen sharing. From the tray (「给她看屏幕」) you can show her a region of the screen or one window; only you can start or stop it. An orange frame and a bar with a stop button are shown while sharing (both hidden from captures on Windows 10 2004+). Every 60 s by default a capture is described by the vision model chosen in the model settings, with no actions available; she only sees the description. Unchanged frames are skipped; limits per day and per session apply. Captures are never written to disk or logs. Not yet checked with a real vision model on a real screen.

## [1.24.0] · 陪听歌：你叫她时切歌、暂停 / She can skip or pause when you ask

- 新动作 `control_music`：下一首、上一首、暂停、接着放。**只有她回你的话的那一轮能用**（她自己醒来的那些轮程序直接拒绝），你说一次话最多按 3 下。要在「设置」→「陪听歌」里打开「替你切歌、暂停」（默认关）。
- 现在只会切**网易云音乐**：按的是网易云自己的全局快捷键（网易云「设置」→「快捷键」里要勾「启用全局快捷键」；改过组合键的在设置页里改成一样的）。按之前查这个键确实有程序登记着、你没按着 Ctrl/Alt/Shift/Win；按了看歌名或声音变没变。

English: new `control_music` action (next, previous, pause, resume), only usable in the turn where she answers your own message, off by default. For now it only controls NetEase Cloud Music, through that player's own global hotkeys (enable them in the player).

## [1.23.0] · 陪听歌：歌词、热评、她的口味 / Lyrics, top comments, her taste

- 新动作 `look_up_song`：查网易云上正在放的这一首的歌词（有翻译的一起给）和热评（最多 6 条，不留评论人的名字）。要在「设置」→「陪听歌」里打开（默认关；打开后会把歌名、歌手发给网易云的网站），一天最多 30 次。歌名、歌手都对得上才算找到，不拿翻唱冒充。
- 新动作 `note_song`：她给这一首记「爱听 / 还行 / 听不下去 / 说不准」和一句自己的话，以后放到这首会告诉她。口味是她一首一首记出来的，程序不替她评价。
- 记忆库升到第 12 版（升级前自动备份）。

English: `look_up_song` fetches lyrics (with translation) and up to 6 top comments for the current song from NetEase Cloud Music's public web API (off by default, 30 per day); `note_song` lets her record her own opinion of a song, shown to her next time it plays. Memory database version 12.

## [1.22.0] · 陪听歌：真的听 / Really listening

- 「设置」→「陪听歌」→「让她真的听」（默认关）：用 Windows 的「只录某一个程序」（Windows 10 2004 起）录网易云音乐、QQ音乐、Spotify **自己**放出的声音，别的程序和麦克风录不到。只在内存里留最近 40 秒，不存、不进日志。
- 跟着晃的拍子按真的声音来对；拍子估得更准、更稳，超过 150 拍的快歌按半拍晃。
- 「模型配置」里多了一个用途「听歌」：选了能听声音的模型（比如 Gemini）时，一首歌听几小段，由它在没有任何动作可用的情况下描述听到了什么，她看到的是描述。

English: optional per-process audio capture of the three supported players only (Windows 10 2004+, kept in memory, never saved) for beat tracking, and an optional "listening" model (e.g. Gemini) that describes short clips for her.

## [1.21.0] · 陪听歌：新的晃法 / New ways to sway

- 新的晃法：左右轻轻摇、横着画八字、荡秋千、慢慢画椭圆、爵士摇摆、慢慢转着圈飘；拍点上落到一边。一秒 60 帧，开始和停下都是慢慢的。去掉了「上下点头」「跟着鼓点弹」。挑哪种由她。
- 附加包可以用的新入口 `shake_window`（窗口一下一下地抖一阵）。

English: smoother sway patterns timed to the beat (figure eight, swing, ellipse, jazz and more), and a new `shake_window` entry point for add-ons.

## [1.20.2] · 读网页 / Reading web pages

- 修：有的网站正文被当成分享按钮整个扔掉；取出的字太少时再取一遍，还少就附上网页自己带的简介。
- 人机验证页不再当成读成了，告诉她这个网站要先确认是不是真人，程序读不了、也不去绕过。403 说清楚是网站不让程序读。

English: better main-text extraction, bot-check pages are reported as not readable (never bypassed), clearer HTTP 403 messages.

## [1.20.1] · 陪听歌：网易云读不到 / NetEase Cloud Music not detected

- 网易云音乐 3.1 不把歌报给 Windows 的媒体控制。现在媒体控制里没有时，找网易云、QQ音乐、Spotify 自己程序的窗口，只读窗口标题（别的程序的窗口连标题都不读）。这样读到的看不出在放还是暂停，她会知道。

English: when the player does not report to Windows media controls (NetEase Cloud Music 3.1), the song is read from the window title of the three supported players only.

## [1.20.0] · 陪听歌 / Music together

- 新增「设置」→「陪听歌」（**默认关**）：网易云音乐、QQ音乐、Spotify 放歌时，从 Windows 的「媒体控制」读歌名、歌手、在放还是暂停（别的软件报的不读）。换歌放够 12 秒时告诉她一次，她每次想事情时也看得到「在放的歌」。
- 新动作 `sway_to_music`、`stop_swaying`（L3「窗口身体」）：跟不跟着晃、怎么晃、晃多大由她定（不超过你设的上限）。跟着系统音量表的起伏找拍子，越响晃得越开。你按住标题栏或边框、暂停她、开免打扰、她睡着时马上停，窗口回到原处。
- 已有的 `permissions.toml` 没有新动作：「能力」页会出现「允许新动作」按钮。

English: Music together (off by default). While NetEase Cloud Music, QQ Music or Spotify is playing, she is told what song is on (read from Windows media controls, other apps ignored), and can choose to sway her window to the beat (`sway_to_music` / `stop_swaying`, L3). Grabbing the window, pausing her, do-not-disturb or sleep stop it at once.

## [1.19.3] · 日记漏写、打开「设置」卡 / Missed diaries, slow settings window

- 修：夜里要写日记时，当天整理记忆的次数可能已经在半夜被用光，日记就跳过了，一连几天都没有。现在平时的自动整理会给夜里留 5 次；漏了的日子按天补写（一次最多 3 篇）；没写成的过一个小时再试（一天最多 3 次）。凌晨写的日记标的是前一天。
- 修：记录多了以后打开「设置」很卡（「记忆」页可能要两分钟）。表格改成一次填满；记忆库升到第 11 版，加了按事件找消息和动作的索引（升级前自动备份，不改数据）。
- 没有用真实模型验证过补写的日记。

English: fixed diaries being skipped for days when the daily memory-consolidation calls were already used up after midnight (daytime consolidation now leaves 5 calls for the nightly diary, missed days are written one diary per day, at most 3 per night, and a failed diary is retried an hour later). Fixed the settings window becoming very slow with a large memory database (tables are filled in one pass; memory database version 11 adds indexes, with an automatic backup first and no data changes). Catch-up diaries have not been checked with a real model.

## [1.19.2] · 读文件：一个文件一份读书笔记 / One reading note per file

- 改：她读工作区里的文件以后，一个文件只留一份读书笔记（讲了什么、她的印象和想法，最多 420 字），不再把里面的内容一条条拆开记成很多条记忆。接着读、重读同一个文件，改的是同一份。
- 改：读文件不再催着程序整理记忆。以前读一篇长文章中间会整理好几次，一天的整理次数很快用完；现在等她读完、停下来几分钟再整理一次。
- 修：每一轮经历在记忆库里被多记了一件空的事，所以「攒够 8 件就整理」其实 4 轮就到。现在是真的 8 轮。
- 已经记下的零散记忆不会自动清理，可以在「设置」→「记忆」里自己删。
- 没有用真实模型验证过笔记写得好不好。不改数据库的结构。

English: after she reads a file from the workspace, the program now keeps one reading note per file (what it is about and what she made of it, up to 420 characters) instead of many separate memories, and reading no longer uses up the daily memory-consolidation calls: consolidation waits until she has stopped reading. Also fixed: each turn used to be recorded twice (once empty), so consolidation ran twice as often as intended. Memories already stored are not cleaned up automatically. Note quality has not been checked with a real model.

## [1.19.1] · 说了去睡，就真的去睡 / Saying "going to sleep" now leads to sleep

- 修：她有时只在话里说「去睡了」，却没有用「去睡」的动作（`go_to_sleep`），程序就当她还醒着，困意不掉。现在这种时候，这次输出先不执行，程序把这件事告诉她，让她重新输出一次：真的要睡就带上动作，不打算睡就原样再说一遍。睡不睡还是她自己定，程序不替她去睡。
- 这种时候多调用一次模型，一轮最多一次；重新输出没成就用原来那次。程序只认得出最常见的说法，认不出的和以前一样。
- 「自己去睡觉」没开放时，会告诉她现在不能真的去睡。
- 新设置：`config/app.toml` 的 `[rest]` 里 `remind_when_only_said`（默认开），不想多这一次调用可以关掉。
- 真实模型只验证过一次（DeepSeek）：被告诉之后它带上了动作、睡着了。别的模型没有跑过。不改数据库。

English: when the character says she is going to sleep but leaves out the `go_to_sleep` action, the program now tells her so (as a plain fact) and lets her answer once more before anything is shown. Whether she sleeps is still her decision. It costs one extra model call in that case and can be turned off with `remind_when_only_said = false` under `[rest]`.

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
