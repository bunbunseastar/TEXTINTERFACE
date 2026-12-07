# 开发说明

给开发者和编程 AI 看的。参与的规则见 [CONTRIBUTING.md](../CONTRIBUTING.md)，动作协议见 [ACTION_PROTOCOL.md](ACTION_PROTOCOL.md)。

## 环境

- Windows 11（优先支持），Python 3.12，Git。
- 依赖：PySide6-Essentials、pydantic、anthropic（运行）；pytest（`[dev]`）；pyinstaller（`[build]`，只有打包时需要）。

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
```

## 运行

```powershell
.\.venv\Scripts\python.exe main.py                  # 启动
.\.venv\Scripts\python.exe main.py --smoke-test     # 启动 1.5 秒后自动退出（退出码 0）
.\.venv\Scripts\python.exe main.py --dev-panel      # 开发者模式：「设置」窗口里多一页「动作测试」
.\.venv\Scripts\python.exe main.py --model-config   # 打开「模型配置」；对话后端创建失败时临时用测试后端
.\.venv\Scripts\python.exe main.py --provider ollama   # 这一次运行临时用 models.toml 里的另一个后端
.\.venv\Scripts\python.exe main.py --no-autonomy    # 这一次运行不自主唤醒
.\.venv\Scripts\python.exe main.py --check-model    # 只测试模型后端能不能连上（退出码 0 可用，5 不可用）
```

退出码：0 正常（包括「已经有一个在运行，这次没开第二个」），2 配置或提示词文件有问题，3 模型后端无法创建，4 角色资料无法读取，5 模型连接测试没有通过。`--autostart` 由开机启动的命令加上，只用来在日志里注明。

### 数据文件夹（ATI_HOME）

程序从「数据文件夹」读取 `config/`、`characters/`、`prompts/`、`.env`，把 `data/` 写在那里（`src/ati/system/home.py`）：

- 设置了环境变量 `ATI_HOME`：就用它，按原样使用，不复制任何东西。**开发和测试都用这种方式**，免得碰到用户的真实数据。
- 没设置：「文档\Augustine」。第一次使用时从种子复制（源代码运行时种子是项目文件夹；打包版先看打包时记下的项目文件夹，不在了用自带的默认内容），只复制不覆盖，之后不再复制。

想直接用项目文件夹做数据文件夹（像 Phase 7 以前那样）：`$env:ATI_HOME = (Get-Location).Path`。

同一个数据文件夹只能运行一个程序（`system/single_instance.py`：数据文件夹里的 `data/ati.lock` + 命名管道）。不同的数据文件夹互不影响，所以测试可以并行。

## 测试

```powershell
.\.venv\Scripts\python.exe -m pytest
```

- 全部测试约 4–5 分钟，使用 Qt 的 offscreen 平台，不会在桌面上弹出窗口。
- 测试不读用户的 `.env`，不连真实模型。模型的回应来自 `tests/agent_rig.py` 的 `ScriptedProvider`（按脚本给出）、`mock` 后端，或 `tests/fake_llm_server.py`（本机模拟的模型服务，按各家接口格式应答）。
- 测试里的文字都带 `[测试]` 标记。`src/` 里不允许出现角色和用户的名字（有测试检查），名字只放在 `config/`、`characters/`、`prompts/`。
- 要启动 `main.py` 的测试一律设置 `ATI_HOME`（`conftest.py` 的 `temp_home` 夹具：真实 config/characters/prompts 的副本）。
- 整体测试在 `tests/test_integration.py`（断网 / 服务停了又恢复、暂停恢复、强行结束后重启、数据库损坏、窗口控制），以及 `test_app_smoke.py`、`test_memory_app.py`、`test_system.py`。

### 用真实模型验证

自动化测试证明的是程序的逻辑。模型真的会怎么做，要用用户配置的真实模型跑一遍才知道。做法：

- 写一个小脚本，`SettingsManager(项目根).load()` 之后把 `paths.data_dir` 和 `logging.directory` 换成 `data/verification/<名字>`，用 offscreen 平台创建 `AtiApplication(settings, qt, use_tray=False)`。
- 用 `app.body.signals.user_message.emit(text)` 模拟用户发消息，连接 `app.agent.turn_finished` 记录她做了什么。
- 只发几次请求；密钥由程序自己从 `.env` 读，脚本不读也不打印。
- 改提示词时用同一组消息分别跑新旧两版对比（DeepSeek 会一字不差地照搬提示词里的例句，所以说话风格类的提示词不要放示范句）。

### P11：用虚构资料检验独立审查

P11 的独立验收脚本是 `tools/growth_eval.py`。只在同意实际 API 费用后运行：

```powershell
.\.venv\Scripts\python.exe tools\growth_eval.py --live-deepseek
```

它用临时数据库、虚构人设和三段借书经历，向 DeepSeek 发最多四次请求，无降级重试：检查一条改写来历的「习惯」和一条有证据的习惯，再比较批准前后的同题体检、检查回滚。只借用 ATI 的标准密钥接口，不读真实人设或记忆。平时的 `pytest` 不触发它。

### P12：真实地搜索、读网页

`tools/web_eval.py` 只在同意实际费用后运行：

```powershell
.\.venv\Scripts\python.exe tools\web_eval.py --live-deepseek
```

整个程序在临时文件夹里 offscreen 运行，用随程序发布的示例人设，DeepSeek（`deepseek-v4-pro`）既是她也是网页摘录，搜索用 DeepSeek 搜索。
模型最多 10 次、搜索和读网页合计最多 20 次（程序里的每天上限也设成 10 + 10）。三段：让她查一件公开的事；读一个带恶意指令的网页
（由本机的小服务提供，这一段把域名解析换成假的，其余照常）；隐私词、手机号、次数用完（不花钱）。报告写到 `data/verification/p12_real.json`。

### P13：真实地自己学一次

`tools/learning_eval.py` 只在同意实际费用后运行：

```powershell
.\.venv\Scripts\python.exe tools\learning_eval.py --live-deepseek
```

临时文件夹、示例人设、offscreen。模型（她自己、整理记忆、写日记、学习的每一步、网页摘录）合计最多 10 次，搜索和读网页合计最多 10 次。
模拟两天：第一天你随口提一件事 → 睡一觉（日记里可以记下想了解的事；自我认识那一步关掉）→ 自主醒来一次，看她自己决定学不学 → 后台学一次（学习期间开免打扰，学完的消息不另外叫醒她）；
第二天重新打开程序，问一个相关的问题，看那一轮想起的记忆里有没有学到的笔记。结果写到 `data/verification/p13_real.json`。

### 自主活动：对照窗口表达偏好

`tools/window_expression_eval.py` 默认只组装三对虚构唤醒。加 `--live-deepseek` 才会发送六次计费请求（每个场景开、关各一次）；可用 `--scene 1`、`2` 或 `3` 单独测一组。两边使用同一人设、历史和窗口状态，比较模型是否选择了改字号、字色或框大小。无效决定单独记录，不补发，也不执行模型动作。

## 打包

```powershell
.\.venv\Scripts\python.exe tools\launcher.py build     # 和双击「打包.cmd」一样
```

- 配置在 `packaging/ati.spec`：one-dir（不是单文件），无控制台窗口，输出 `dist/Augustine/`。
- 打包前生成图标 `build/ati.icon.ico`（`tools/make_icon.py`，用程序里画图标的同一段代码）和 `build/seed/source_project.txt`（记下项目文件夹）。
- 打包的「种子」：`config/`、`characters/`、`prompts/`、`.env.example`，放在 `_internal/seed/`。**不打包** `data/`、`.env`、测试和文档，也不打包任何模型文件。
- 去掉了用不到的 `opengl32sw.dll` 和 Qt 的翻译文件，整个文件夹约 90 MB。
- 打包后自动检查：用一个临时数据文件夹（`ATI_HOME`）以测试后端启动 `Augustine.exe --smoke-test`，看退出码和日志。

## 代码结构

| 位置 | 内容 |
| --- | --- |
| `main.py` | 启动入口 |
| `src/ati/app.py` | 把各部分组装起来；命令行参数；启动流程（数据文件夹 → 配置 → 日志 → 只运行一个 → 程序） |
| `src/ati/actions/` | 动作系统：注册表、参数校验、权限、执行队列。角色的一切行为都经过这里 |
| `src/ati/body/` | 身体接口和文字窗口的实现（窗口、显示区、输入框、逐字输出、托盘） |
| `src/ati/core/` | 角色核心：事件、上下文组装、模型输出协议、调度器、能力、环境感知、活动记录、运行统计；人设读取（`character.py`）和提示词（`prompts.py`：内置、覆盖、称呼替换） |
| `src/ati/builtin_prompts/` | 内置的通用提示词（说话和行动的规则、决策、记忆整理、经验总结），用 `{name}`、`{user_name}` 等占位，不写具体角色 |
| `src/ati/persona_template/` | 「新建人设」用的空白模板 |
| `src/ati/llm/` | 模型后端：mock、ollama、OpenAI 兼容接口、Claude 原生接口；`embeddings.py` 向量模型（OpenAI 兼容 `/embeddings`、Ollama `/api/embed`） |
| `src/ati/web/` | P12 上网（只读）：`urls.py` 网址规则（不去本机和局域网、网站名单），`fetch.py` 只发 GET 打开网页（每次跳转重查、不带 Cookie、大小和时间上限），`extract.py` 取正文，`privacy.py` 个人信息检查，`search.py` 各家搜索服务，`service.py` 次数、上网记录和「网页摘录」（没有动作可用的模型调用），`actions.py` 两个动作 |
| `src/ati/learning/` | P13 自主学习：`book.py` 想了解的事、每次学习、读书笔记（记忆库的三张表），`worker.py` 学一次的流程（每一步模型调用只返回 JSON，网页经过 `web/service.py` 的摘录）和每次决定时附上的「想了解的事」，`actions.py` 三个动作 |
| `src/ati/emotion/` | P15 情绪：`model.py` 心情、精力、无聊的数和规则（思路借自 dsh-emotion，MIT），九种情绪、压力、组合（借自 dsh-emotion-state，MIT；只有计算），`service.py` 跟着发生的事和时间变、记进记忆库的 `emotion_log`（v7；v8 加各种情绪）、每次决定时附上的「你现在的状态」；决定里的 `feeling` 在 `core/protocol.py`，「她的情绪」页在 `dev/emotion_page.py` |
| `src/ati/wishes/` | P16 她想要的东西：`service.py` 清单（记忆库 v9 的 `wishes`、`received_files`）、工作区「收到的」文件夹、发现新放进来的文件（文件夹通知 + 每分钟检查，大小两次一样才算放好）、`wish_answered` 事件和「你想要的东西」，`actions.py` 动作 `want`；页面在 `dev/wishes_page.py` |
| `src/ati/core/history_summary.py` | 1.12.5 对话长度：`HistoryFolder` 记着摘要和「从第几轮之后给原文」，原文攒够了用「记忆」的模型在后台压一批进摘要（存在记忆库 `agent_state.history_summary`，启动时补压上一次运行没压的）；`ContextBuilder(history_window=…)` 用它。页面在 `dev/context_page.py`，设置存 `data/agent.json`（`AgentStore`） |
| `src/ati/computer/` | P17 操控电脑：`files.py` 工作区路径检查、列文件夹、取出文字（PDF、docx、pptx、epub、纯文本）、分段；`media.py` 图片缩小、ffmpeg（找、读时长、抽帧、下载并核对校验码）；`service.py` 读文件（后台取内容 → 没有动作可用的摘录或看图）、打开网页、锁屏、`computer_log`；`alarms.py` 闹钟（记忆库 v10 的 `alarms`、`alarm_rang` 事件）；`actions.py` 六个动作；页面在 `dev/computer_page.py` |
| `src/ati/actions/body_language.py` | P16 肢体表达：`pop_out`（`PopOutStage` 记着弹出来之前的样子、每小时的次数，到时间、暂停、退出时放回去，用户动了窗口就不放）、`wiggle`、`shout` |
| `src/ati/emotion/tendencies.py` | P16 情绪倾向：`tendencies.md` 按「## 段名」分段，什么状态附哪一段 |
| `src/ati/self_model/` | P11 自我认识：证据门槛、独立审查、批准和回滚、人格体检。与同一人设的记忆共用数据库，聊天动作无权写入 |
| `src/ati/memory/` | 长期记忆：数据库（迁移、备份、恢复）、记忆库、整理、记忆动作、导出；`semantic.py` 按意思想起来（后台算向量、比相似度），`retrieval.py` 混合打分；P10：`dynamics.py` 记忆强度（遗忘曲线、巩固、模糊），`sleep.py` 每天睡一觉（日记、周记、章节、连线、大意），`reminders.py` 事项到了日子叫醒她 |
| `src/ati/settings/` | 配置读取与校验、密钥、界面里保存的选择；现在用哪个人设、每个人设的记忆放哪（`personas.py`） |
| `src/ati/system/` | 数据文件夹、开机启动、只运行一个 |
| `src/ati/dev/` | 「设置」窗口和它的各页（模型配置、自主活动、人设、提示词、记忆、聊天记录、她的变化、上网、能力、运行状态、启动与退出、动作测试）、模型连接测试 |
| `src/ati/addons.py` | 1.19.0 附加包：找、装、把附加包登记的东西交给各处（见下面的「附加包」） |
| `tools/launcher.py` | 几个 cmd 文件背后的逻辑和提示文字（cmd 文件只能是 ASCII） |
| `tools/make_icon.py` | 打包用的图标 |
| `tools/pack_addon.py`、`tools/addon_installer/` | 把一个附加包打成「解压以后双击就能装」的压缩包；双击用的安装、卸载脚本 |
| `packaging/ati.spec` | PyInstaller 配置 |
| `tests/` | 自动化测试 |

### 附加包

附加包是想要才装的功能：一个文件夹，放在数据文件夹或程序文件夹的 `addons` 里，程序启动时装上（`src/ati/addons.py`）。主程序的代码里不写任何一个具体的附加包。

```
addons/<名字>/addon.toml     id、title、version、api、module
addons/<名字>/<module>/      一个 Python 包；__init__.py 里有 setup(host)
```

```toml
id = "demo"            # 小写字母、数字、下划线
title = "示例"
version = "0.1.0"
api = 1                # 照主程序第几版附加包接口做的（ati.addons.ADDON_API），对不上就不装
module = "ati_demo"    # 包名不能和已有的模块重名
```

`setup(host)` 在设置、人设、记忆库、情绪、睡觉、窗口都建好以后被调用一次，可以返回附加包自己的对象（之后用 `app.addons["demo"]` 取得到）。`host` 是 `ati.addons.AddonHost`：

| 用它 | 做什么 |
| --- | --- |
| `host.settings`、`host.data_dir`、`host.prompts_dir`、`host.section()` | 全部设置；数据放哪；`config/app.toml` 里留给这个附加包的那一段（`[<id>]`，主程序不检查，附加包自己检查） |
| `host.character`、`host.naming()`、`host.memory_store`、`host.emotion`、`host.slumber` | 人设、称呼、记忆库（可以用它的 `get_state` / `set_state` 存自己的状态）、她的情绪、她的睡觉（后三样没开记忆库时是 `None`） |
| `host.publish(event)`、`host.notify(text)`、`host.parent` | 发事件；在她的窗口里写一行灰色的程序提示；给自己的 `QObject` 当父对象 |
| `host.add_context_section(fn)` | 每次请求里多一段给她看的内容：`fn()` 返回 `(标题, 内容)` 或 `None`。一轮里可能被调用好几次，不能改状态 |
| `host.add_message_filter(fn)` | 用户发来的消息先给 `fn(文字)` 看，返回 `True` 表示这条是给程序的，不交给她 |
| `host.on_request_sent(fn)`、`host.on_turn_finished(fn)` | 一次请求发出去了；一轮结束了 |
| `host.add_tray_item(标题, fn, visible=True)` | 托盘菜单里多一项，返回的对象可以 `set_visible()` |
| `host.add_settings_page(标题, fn)` | 「设置」里多一页，`fn()` 在第一次打开「设置」时才被调用，返回那一页 |
| `host.add_prompt(标题, 文件名, 自带的原文, 说明)` | 「提示词」页里多一份；用户改了的存在数据文件夹 `prompts/<文件名>` |
| `host.on_prompts_reloaded(fn)`、`host.on_shutdown(fn)` | 提示词、人设重新读过了（`fn(人设)`）；程序退出 |

要她知道的新事件：`ati.core.events.register_observed(类型, 给模型看的说明, reason=…, lost_when_asleep=…)`。它和窗口事件走同一条路：等一会儿合并成一次唤醒，赶上用户消息时一并告诉她；暂停、免打扰、睡着时不会为它调用模型。

规矩：

- 附加包不能绕过动作系统让她做事，也不要替她说话：只告诉她「现在是这样」，说不说、怎么做由模型决定。
- 附加包里出的错只记日志，当作它什么都没说；`setup` 出错就整个不装，已经登记的退回去。
- 不要改 `sys.path`，不要在导入时做重活。附加包的测试自己带着。
- 接口改了不兼容时主程序把 `ADDON_API` 加一，旧的附加包不再装上（用户会看到一行提示）。

给别人用：`python tools/pack_addon.py <附加包文件夹> <放压缩包的文件夹>` 打出 `ATI-addon-<id>-<版本>.zip`，
里面除了附加包本身，还有「安装.cmd」「卸载.cmd」（双击就装、就卸，实际做事的是 `addon-setup.ps1`，Windows 自带的 PowerShell，不需要 Python）
和按这个附加包的名字填好的「先看这里.txt」。这几个文件在 `tools/addon_installer/`，对所有附加包都一样；
安装只是把附加包的文件夹复制到数据文件夹的 `addons` 里（找数据文件夹的办法和程序一样：`ATI_HOME`，否则「文档\Augustine」）。
测试在 `tests/test_addon_installer.py`。

### 几条约定

- 模型不能直接碰 Qt 对象，也不能执行任意代码：它只能输出 JSON 动作，由动作系统校验、检查权限和上限之后执行。
- 模型调用在后台线程（`core/model_runner.py`），界面的修改只在主线程。
- 「设置」窗口里的东西属于用户，角色碰不到。用户本人的操作（暂停、显示窗口、改设置）直接生效，不经过动作系统。
- 新增一页：写一个 `QWidget`，在 `AtiApplication._build_settings_window()` 里 `window.add_page(标题, 页)`。有定时刷新的页在 `showEvent` / `hideEvent` 里开停计时器，并提供 `stop()`（程序退出时 `SettingsWindow.force_close()` 会调用）。
- 新增一个依赖时同步改 `tools/launcher.py` 的 `REQUIRED_MODULES`，已经装好环境的电脑才会自动补装。
- 仓库里的 `characters/` 只放示例人设 `example/`，`prompts/` 只放说明：用户自己的人设和改过的提示词在数据文件夹里，由用户维护，不要擅自修改；用户的数据（数据文件夹）任何时候都不能被重置或覆盖。
- 内置提示词（`src/ati/builtin_prompts/`）里不写具体角色和称呼，用 `{name}`、`{user_name}`、`{pronoun}`、`{self_name}`。改了它要用真实模型做前后对比。

## 配置文件

都在数据文件夹里，写错的键名或越界的值会直接报错并记入日志，不会悄悄使用默认值。

- `config/app.toml`：窗口、颜色、字体、打字速度、日志、路径；`[agent]` 近期对话轮数、重试次数、调用频率；`[autonomy]` 自主活动；`[memory]` 长期记忆（开关、整理、称呼）；`[capabilities]` 初始能力等级；`[environment]` 「电脑前有没有人」怎么算。
- `config/models.toml`：模型后端（`mock`、`ollama`、`api`、`anthropic` 四种类型），`active` 指定默认用哪个。
- `config/permissions.toml`：角色可以使用哪些动作，以及各种数值上限。只由用户修改。
- `.env`：密钥。不进入版本库，不写进日志。`.env.example` 是样板，不能写真实密钥。
- `data/model_choices.toml`、`data/autonomy.json`、`data/capabilities.json`：「设置」窗口里保存的选择（删除就回到配置文件的设置）。
- `data/memory.sqlite3`：记忆数据库，`data/backups/` 是它的备份。
- `data/logs/ati.log`：程序日志；`data/logs/activity.jsonl`：每一轮做了什么（不记录用户原文）。
