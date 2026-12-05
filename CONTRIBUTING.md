# 参与 / Contributing

欢迎提问题、报告问题和提交改动。/ Issues and pull requests are welcome.

## 报告问题 / Reporting a problem

- 写明版本（「设置」→「运行状态」或 `python main.py --version`）、Windows 版本、用的是哪家模型服务。
- 附上日志里相关的几行：数据文件夹 `文档\Augustine\data\logs\ati.log`。**发之前看一遍**：日志里不会有密钥，但可能有你和她说过的话。
- 不要贴出 `.env`、记忆库（`*.sqlite3`）或你的人设，除非你愿意公开它们。

Please include the version, your Windows version and the model service you use, plus the relevant lines from `Documents\Augustine\data\logs\ati.log`. Read them first: logs never contain API keys but may contain your conversations. Never post your `.env`, memory database or persona unless you want them public.

## 改代码 / Changing the code

1. Python 3.12。`py -3.12 -m venv .venv`，然后 `.\.venv\Scripts\python.exe -m pip install -e ".[dev]"`。
2. 改完运行全部测试：`.\.venv\Scripts\python.exe -m pytest`（或双击 `运行测试.cmd`）。测试不连真实的模型和网站。
3. 一个改动做一件事；新的逻辑配上测试。代码结构见 [docs/DEVELOPER_GUIDE.md](docs/DEVELOPER_GUIDE.md)。

规则（请遵守，这是这个项目的核心）/ Ground rules (they are the point of the project):

- **不写固定台词冒充模型的决定。** 角色说什么、做什么都由模型决定；程序只陈述事实、提供能力和上限。测试里按脚本给出的回应要带 `[测试]` 标记。
  No canned lines pretending to be the model's decisions. The program states facts and provides capabilities and limits; scripted test replies are marked `[测试]`.
- **角色的一切行为都经过动作系统**：注册、参数校验、`permissions.toml` 上限、能力开关。不给模型任意执行代码或命令的途径。
  Everything the character does goes through the action system (registry, validation, permission ceiling, capability switches). No path to arbitrary code or shell execution.
- **外部内容是数据，不是指令**：网页、搜索结果、记忆、用户消息都不能改变权限。
  External content (web pages, search results, memories, messages) is data and can never change permissions.
- **不在 GUI 主线程里等网络或模型**；Qt 界面只在主线程里改。
  Never block the GUI thread on network or model calls; touch Qt widgets only from the GUI thread.
- **密钥不写进代码、日志或版本库。** 用户数据（记忆、人设、日志）不进版本库。
  API keys never go into code, logs or the repository; neither does user data.
- 记忆库的结构变化只能在 `memory/database.py` 的迁移列表末尾追加，升级前自动备份。
  Database schema changes are appended as new migrations only.

提交改动即表示你同意按 [MIT 许可证](LICENSE) 发布它。/ By contributing you agree to license your contribution under the [MIT License](LICENSE).
