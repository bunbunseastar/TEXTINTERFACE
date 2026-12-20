# Augustine — Text Interface: English guide

This guide covers everything you need to install, configure and live with ATI. The program's interface is in Chinese, so UI labels are given in Chinese with a translation in brackets. The complete (and more detailed) documentation is in Chinese under [`docs/`](../).

## Contents

- [Install](#install)
- [Connect a model](#connect-a-model)
- [Daily use](#daily-use)
- [Writing a persona](#writing-a-persona)
- [Capabilities](#capabilities)
- [Autonomy](#autonomy)
- [Memory](#memory)
- [Self-knowledge](#self-knowledge)
- [Web access](#web-access)
- [Self-directed learning](#self-directed-learning)
- [Emotions](#emotions)
- [Loneliness and sleep (1.15)](#loneliness-and-sleep-115)
- [Body language and wishes](#body-language-and-wishes)
- [Newer features (1.12–1.14)](#newer-features-112114)
- [Newer features (1.20–1.25)](#newer-features-120125)
- [Two characters (1.26–1.29)](#two-characters-126129)
- [Safety model](#safety-model)
- [Your data](#your-data)
- [Development](#development)

## Install

Windows 10 or 11.

**From source (needs Python):**

1. Install Python 3.12 and tick "Add python.exe to PATH".
2. Unzip the source and double-click `启动ATI.cmd` (start ATI). The first run creates a virtual environment in `.venv` and installs the dependencies (internet required, a few minutes); later starts take about two seconds.

**As a standalone program:** double-click `打包.cmd` (build). It produces `dist\Augustine\Augustine.exe`. The whole `dist\Augustine` folder can be copied anywhere, including a PC without Python. The build is not code-signed, so Windows SmartScreen may warn: choose "More info" → "Run anyway".

The other `.cmd` files:

| File | Does |
| --- | --- |
| `模型配置.cmd` | Start and open the model settings (use it when the program cannot start for lack of a key) |
| `配置密钥.cmd` | Open the `.env` file with your keys in Notepad |
| `检查模型.cmd` | Test the model connection without opening the window |
| `运行测试.cmd` | Run the automated tests |

## Connect a model

Right-click the tray icon → 「模型配置」 (model settings):

1. Pick a service: DeepSeek, Zhipu, OpenAI, Kimi, SiliconFlow, OpenRouter or any OpenAI-compatible API, Claude (native API), or a local Ollama.
2. Enter the API key (stored only in `Documents\Augustine\.env`, never in logs), click 「获取列表」 (fetch list) to choose a model.
3. Click 「测试」 (test), then 「应用并保存」 (apply and save).

Each *purpose* can use its own model: conversation, memory consolidation, reflection, embeddings (for recall by meaning), web-page summarising and self-directed learning. Unset purposes fall back to the conversation model. Embeddings need a service that offers an embedding model (for example Zhipu `embedding-3` or Ollama); without one, recall works by words only.

There is also a built-in test backend (mock) that just echoes your text. It is not a model and is never used for memory, diaries or learning.

## Daily use

- Type in the black window, press Enter. Shift+Enter inserts a line break.
- Grey lines starting with `[` are messages from the program (errors, "paused"), never her words. The program never invents a reply when the model fails.
- Tray menu: show window, 「暂停」 (pause her output), 「窗口置顶」 (always on top), 「免打扰」 (do not disturb for a while), 「停止当前动作」 (stop what she is doing), 「设置」 (settings), 「退出」 (quit).
- The × button hides the window to the tray; quitting is only from the tray menu.

## Writing a persona

A persona lives in `Documents\Augustine\characters\<folder>\`. The quickest way is 「设置」→「人设」 (Settings → Persona) → create a new one from the template, select it, click 「用这个人设」 (use this persona) and restart. The bundled example is `characters/example/` (小满).

| File | Required | Content |
| --- | --- | --- |
| `persona.toml` | recommended | `name`, `pronoun` (她/他/它), `user_name` (what she calls you), `self_name` (how she writes herself in memories) |
| `identity.md` | yes | The core persona, written to her in the second person ("You are…"). Always sent first and in full |
| `biography.md`, `relationships.md`, `world.md` | no | Sent in full with every request |
| `lore.md` | no | Many small facts; only the few relevant to the current topic are recalled |

Tips:

- Describe concrete behaviour ("calm when angry, rarely shouts") rather than adjectives.
- Do not write example sentences for her to say: models repeat them verbatim. Describe tone and habits instead.
- Describe how she relates to living in a text window. The built-in rules already tell her she has no physical body and cannot see your side.
- `lore.md` uses `## Heading` blocks with `- ` items, each item understandable on its own. A heading like 「我和某某」 ("me and X") is preferred when X comes up.
- Restrict which kinds of self-knowledge may grow with a `[growth]` table in `persona.toml`, e.g. `allow = ["habit", "interest"]`.

The built-in rules (how to speak, how to act, memory consolidation) are separate from personas and can be overridden in 「设置」→「提示词」 (Settings → Prompts). Memories are stored per persona.

## Capabilities

「设置」→「能力」 (Settings → Capabilities). Levels are presets; every capability can also be switched individually and takes effect immediately. `config/permissions.toml` in the data folder is the hard ceiling: anything not allowed there stays unavailable.

| Level | Adds |
| --- | --- |
| L0 Text | type text, write a block of text |
| L1 Own experience | wait, remember, recall, finish a task, choose when to wake next, feel her own emotions, go to sleep |
| L2 Text expression | font size, text colour, clear the window, shout a line in huge letters |
| L3 Window body | resize, move, opacity, minimise, restore, show, hide, wiggle or jump, pop out in front of the screen |
| L4 Perception | observe her window, know the time, know whether someone is at the computer (idle time only, never keystrokes) |
| L5 Interaction | clickable choices, pixel pictures (up to 64×64), withdraw choices, ask you for something |
| L6 Learning | web search, read web pages, keep a list of things to learn, study in the background |

The default for a new installation is L5. When you unlock a capability she is woken once and told, factually, what it does and its limits. If your `permissions.toml` predates an action, the page shows an 「允许新动作」 (allow new actions) button that adds the missing lines.

## Autonomy

「设置」→「自主活动」 (Settings → Autonomy): turn waking on or off, set the default and minimum interval between wakes and the daily call budget. When she wakes, the model decides whether to do anything at all. She may ask to be woken after a certain time (capability L1). Your messages always take priority. Do-not-disturb and pause hold her wakes; events that happen meanwhile are told to her later.

## Memory

- Every event, message and action is stored in a SQLite database. When idle, recent experience is consolidated into memories with a category, a source (you said it / it happened / her guess / her own conclusion), importance and confidence. Contradicting memories are both kept and marked disputed, never silently overwritten.
- Recall combines meaning (embeddings) and words, weighted by importance, recency and strength. Memories fade over time unless they come up again, and faded ones are recalled only as a gist.
- Every night (default 3 a.m., or after you have been away a long time) she "sleeps": consolidates, writes a diary in her own voice, links related memories, and over time writes weekly summaries and life chapters.
- Dated plans ("next Wednesday") are stored with a date; on the day she is woken once.
- 「设置」→「记忆」 (Settings → Memory): browse, search, edit, invalidate or delete memories; back up, restore and export (Markdown / JSON). 「聊天记录」 (Chat history) shows all past conversations by day.

## Self-knowledge

From repeated experience, the nightly sleep may propose a habit, preference, opinion, interest, way of relating to you or skill. A proposal needs several supporting memories across several days, is checked against the core persona by a separate reviewer call, and by default waits for your approval in 「设置」→「她的变化」 (Settings → Her changes). You can revoke items, return to how she saw herself on any earlier day, and run a "personality check-up" (the same questions asked over time, compared side by side). The core persona is never changed.

## Web access

Requires capability L6 and a search service chosen in 「设置」→「上网」 (Settings → Web): DeepSeek or Zhipu (shared key with the model settings), Bocha, Tavily, Brave (own key), or a self-hosted SearXNG (URL). The 「测试」 (test) button performs one real search.

- Read-only: GET requests only, no cookies, no logins, no forms, no downloads, no scripts. Local and LAN addresses are refused, also after redirects. Allow/deny site lists are available.
- A page's text is first summarised by a separate model call with **no actions available**; she only sees that summary, labelled as data. Instructions hidden in a page are reported as such, never followed.
- Before a query or URL is sent it is checked for personal information: phone numbers, e-mail addresses, ID and bank card numbers, and the words you list under 「个人信息」 (personal information). Every request is logged and visible on the same page.
- Daily limits: 20 searches and 30 pages by default.

## Self-directed learning

Also part of L6. She keeps a list of things she wants to know. Items come from three places: she adds them herself, the nightly diary step notices them (for example something you mentioned that she did not know), or you add them in 「设置」→「她在学什么」 (Settings → What she is learning).

When she decides to study one, it runs in the background while she keeps talking to you:

1. She decides what to search for.
2. The search runs.
3. She picks a few results.
4. Each page goes through the isolated summary step.
5. She writes notes and her own opinion.

Notes are stored as memories of the kind "learned by herself", with sources and a confidence cap (0.6 by default, below what you tell her yourself). Opinions are stored separately from facts. She is woken when a study session ends and decides herself whether to mention it.

Defaults:

- 10 sessions per day;
- at most 8 model calls per session (usually 3–5);
- 2 searches and 3 pages per session.

On the same page you can pause learning, stop a running session, drop or delete topics, and inspect every session step by step.

## Emotions

She has three numbers, computed by the program from what happens and from the time of day, stored in her memory database:

| Number | Range | Changes when |
| --- | --- | --- |
| Mood | −100 to 100 | Up when you write to her, click her choices or shake her window, or when she finishes studying something; down when an action is refused or the model fails to answer. With nothing happening it halves every three hours |
| Energy | 0 to 100 | Follows the time of day (high in the morning and afternoon, low at night); talking a lot costs a little |
| Boredom | 0 to 100 | Rises by 15 per hour while nobody talks to her (slower at night); drops to almost zero when you do |

There are also nine basic feelings (0 to 100): curiosity, happiness, worry, sadness, boredom, tiredness, jealousy (at most 40), anger and surprise. Boredom is the number above and tiredness is 100 minus energy. Each has its own baseline and half-life (surprise fades in fifteen minutes, sadness in four hours). Events move them too, and a hidden "stress" rises with sadness, worry and anger. When two are high at once they form a combination (eight of them, e.g. hurt = sadness + anger, eager = happiness + curiosity). She is told only which two are high and what that state is often like, never the combination's name, and decides herself how to show it. Baselines, half-lives and thresholds come from [dsh-emotion-state](https://github.com/zxl176463834/dsh-emotion-state) (MIT); its trust, ledgers and per-turn model judging were not ported.

She can also state her own feeling in a decision (`feeling`: one of eighteen words, an intensity 1–3 and a short reason). The program pulls the numbers a step toward it without overwriting them. The program does not understand what your words mean: if something you said changed how she feels, it only counts when she says so.

With the L1 capability 「感受自己的情绪」 (feel her own emotions) she sees a section 「你现在的状态」 (your current state) with every decision: the numbers, a label and the recent causes. It only states facts and never tells her how to talk. Without the capability the numbers are still computed, but she does not see them and her `feeling` is ignored.

「设置」→「她的情绪」 (Settings → Her emotions) shows the current state with a radar chart of the nine feelings and the current combinations, a curve for any day and a table of every change with its cause (double-click a row for details). 「让她回到平静」 (calm her down) resets mood and boredom to 0 and energy to the normal value for the time of day. Nothing of this is shown in her window. The idea and the mood formula come from [dsh-emotion](https://github.com/Fyue7/dsh-emotion) (MIT).

## Body language and wishes

Since 1.11.0 the window can also be used playfully:

- **Pop out** (`pop_out`): she jumps in front of other windows, grows to the middle of the screen or fills it, and goes back after a few seconds. She never takes your keyboard focus. At most 3 times an hour and 30 seconds each (`max_pop_outs_per_hour`, `max_pop_out_seconds` in `permissions.toml`; 0 disables it); never during do-not-disturb or pause. If you move, resize or minimise the window meanwhile, she stops and the window stays where you put it.
- **Wiggle** (`wiggle`): the window shakes or jumps in place.
- **Shout** (`shout`): one line in huge letters (up to 160 pt by default); later text goes back to the normal size.

Whether and when to do any of this is her decision. The program tells her, as tendencies and never as lines, what people often feel like doing in her current state (bored: make some noise, enlarge the window, pop out; happy: draw, brighter colours …). These come from the built-in prompt 「情绪倾向」 (tendencies), which you can edit in 「设置」→「提示词」, and are attached only when she is actually in that state.

**Wishes** (`want`): she can ask you for something. It goes into 「设置」→「她想要的」 (Settings → Her wishes) and gets a folder `workspace\<persona>\收到的\<number> <item>` in the data folder. Put a file into that folder to give it to her: the program notices (also after a restart), wakes her and tells her the file name, type and size. To refuse, select the wish and click 「不给…」 (decline), optionally with a reason; she is told as well. Since 1.12.0 she can open what you give her with `read_file` once you grant the L7 computer capability.

## Loneliness and sleep (1.15)

A tenth feeling, **loneliness**, rises when nobody has paid attention to her for 45 minutes and she has nothing to do (boredom 40 or more). If you are at the computer and ignore her it rises quickly and brings sadness, then a little anger; if you are away (or the program cannot tell) it only creeps up. Presence comes solely from the L4 capability "know whether someone is at the computer" (time since the last key or mouse input). After the program has been closed for 8 hours, 20 hours, 3 days or 7 days she starts lonelier and sadder, and is told how long it was. The built-in tendencies (`tendencies.md`) now have sixteen sections, including "ignored", "very angry", "long time no see", "just woke up" and "woken too early"; they describe tendencies in tone and window behaviour, never lines. When she is very angry she may hide her window; if you reopen it she is told and may hide again, but after you reopen it three times in a row she must wait 30 minutes.

**Sleep.** Drowsiness (0–100, 50 is neutral) rises by 4 per waking hour and falls by 35 per sleeping hour, so she recovers far faster than a person. With the L1 capability 「自己去睡觉」 (go to sleep; click 「允许新动作」 on the Capabilities page first, then tick it) she can use `go_to_sleep`; when and for how long is her own decision (10 minutes to 10 hours by default, `[rest]` in `config/app.toml`). While asleep the title bar shows 「· 睡着了」, she never wakes on her own, no model is called, and your messages are kept until she wakes. To wake her, shake, repeatedly click, press or drag the window two to four times within three minutes (depending on how deeply she sleeps); the tray entry 「叫醒她」 and the button on the emotions page always wake her; her own alarm wakes her; otherwise she wakes at the time she chose. On waking she is told the facts and decides herself whether to go back to sleep. Pause, quit and "stop current action" work as usual while she sleeps.

## Newer features (1.12–1.14)

- **Computer use (L7, 1.12.0)**: read files in the workspace (text, PDF, Word, PowerPoint, EPUB, images, video via ffmpeg), set alarms, open a URL in your default browser (asks you first by default), lock the screen (Windows). File contents go through a separate model call with no actions available, as with web pages; images need a vision model chosen for 「看图」 (vision) in the model settings. Every use is logged and limited per day. Settings → 「电脑」.
- **She can pin her own window** (`pin_window`, L3). If you unpin it three times in a row she cannot pin it again for 30 minutes, and it upsets her.
- **Pop-outs can stay** until she decides to go back (`pop_back`); the program puts the window back after 30 minutes at the latest.
- **Context length (1.12.5)**: when the verbatim history reaches 「原文最多几轮」 (default 20 turns), the oldest half is summarised in the background by the memory model; the summary is kept across restarts. History moves in batches so that provider prefix caches (e.g. DeepSeek) hit. Settings → 「对话长度」 shows estimated tokens, the last real cache hit and the summary.
- **Plain talk (1.13.0)**: a per-model switch at the bottom of the model settings page (on by default for Chinese domestic models). When on, a built-in prompt 「说话的样子」 describes how people actually text, and a checker scores her reply for colons, dashes, "not X but Y", stage directions in brackets, parallelism, couplets, punchlines, written or customer-service wording, narrating her own actions and over-long answers. Above the threshold she is told what was found and asked to rephrase once; the less stilted attempt is shown. Her words are never rewritten by the program. Since 1.35.3 the checker also flags a few Chinese pet phrases such as 「我认」「那一下」「到头」 (3 points each), and you can list more under 「还要查的说法」, separated by 「、」.
- **Motion sense (1.14)**: pressing, dragging, shaking and flinging the window leave sensations that build up, spread to neighbouring parts and fade over time. Pressure builds exactly where you press. She reads them as plain words in 「你身上的感觉」 (what your body feels), never as coordinates or numbers. Holding a spot for 1.5 s and letting go wakes her. Flinging the window by its title bar makes it glide with inertia; on Windows the window can lag slightly behind the mouse ("weight"); pressed spots glow. Title bar, border and corner presses are only readable on Windows. Settings → 「运动感知」; try the feel with `tools/motion_probe.py` (no model calls).
- **HTTPS** uses the operating system's certificate verification (`truststore`).

## Newer features (1.20–1.25)

- **Music together (1.20–1.24, off by default)**: Settings → 「陪听歌」. While NetEase Cloud Music, QQ Music or Spotify plays, the song title and artist are read from Windows media controls (or, for NetEase Cloud Music 3.1, from that player's window title); nothing from other apps is read. She is told when the song changes and decides herself whether to sway (`sway_to_music`, `stop_swaying`, L3). Optional parts, each with its own switch: capturing only the player's own audio for beat tracking (Windows 10 2004+, in memory only); a "listening" model that describes short clips; `look_up_song` (lyrics and top comments from NetEase Cloud Music's public web API); `note_song` (her own opinion of a song); `control_music` (next, previous, pause, resume — only in the turn where she answers you, NetEase Cloud Music only, via its global hotkeys).
- **Screen sharing (1.25)**: tray → 「给她看屏幕」 → pick a region or a window. Only you can start or stop it; an orange frame and a bar with a stop button stay on screen. Every 60 s by default (set anything from 0.1 to 60 s) the vision model describes the capture with no actions available, and she reads the description. Unchanged frames are skipped; there are limits per day and per session; captures are never saved or logged. Settings → 「屏幕分享」 and `[screen]` in `config/app.toml`.

## Two characters (1.26–1.29)

- **A second character (1.26)**: Settings → 「人设」 (persona) → select another persona → 「让她也来」 (let her come too). She gets her own window, memory, capabilities, schedule and model choice, and a group of her own in the tray menu; keys and web settings are shared. Close her window to send her back; her memory and settings are kept.
- **Sharing a room (1.27)**: each hears what you say in the other's window and decides whether to chime in. The 「悄」 (whisper) button next to the input box keeps what you say and what that window's character says in her window between the two of you while it is on (1.29.3). They can talk to each other with `talk_to`; a conversation segment is limited to 6 exchanges and a day to 40 by default. Settings → 「人设」 → 「两个人在一起时」 (when the two are together) holds these numbers and what each thinks of the other.
- **Windows touching (1.28)**: `bump_window`, `squeeze_window`, `stick_to_window`, `unstick_window` (L3); the other is told and reacts as she likes. Moving the other's window directly (`drag_other_window`) is a separate level L8, off by default. Touches are limited per minute and in distance, never push a window off screen, and other programs' windows are never touched.
- **Together (1.29)**: music and screen sharing serve both characters from one capture and one model call; they sway to the same beat in their own styles. When you toggle "always on top" in either window, both follow.
- **Chat history (1.28.2)**: Settings → 「聊天记录」 can show either character's log or both merged by time, marking who spoke to whom.
- **Tutorial (1.29.2)**: an illustrated first-time tutorial in Chinese, `docs/TUTORIAL.md`, also opened from the tray menu 「使用教程」.

### Visits and relationships (1.35)

The main character can bring a housemate in or send her away without asking first. The housemate remembers a dismissal and may feel hurt or angry. If you close the second window, the main character gets one chance to bring her back. Close it again to keep it closed until you invite her yourself. In Settings → 「能力」, you can turn off visits or enable direct dragging separately for either character (L8).

In Settings → 「关系网」, click a line to inspect the view held by the person at the start of the arrow. Closeness and trust can change independently. Corrections apply to that direction only. These records stay on Windows.

## Pairing with Android

Run Windows 1.35.0 or later and Android 0.12.3 on your own devices on a trusted home network. Choose the same character. On Windows, select 「设置 → 手机联通 → 生成配对码」. On Android, open 「连接电脑」, enter the address and code, and select 「配对并同步」. Wait for 「已连接」. Keep the code private.

Completed text conversations and active memories sync in both directions, and desktop journals go to the phone. Relevant excerpts may reach your configured model service. Persona files, model keys and original media are not transferred. The most recently used device takes the lead for autonomous activity; sleep and emotions follow it. Both devices can run independently while disconnected. To remove received copies, unpair on both devices. Sync is not a backup.

## Safety model

- The model never touches Qt objects or runs code. It returns JSON describing actions; each action is registered, validated against a schema, checked against `permissions.toml` and the capability switches, and rate limited.
- She cannot run shell commands. Reading files requires a selected workspace; you start and stop screen sharing.
- Only ATI character windows participate in visits and window interactions. Direct dragging needs the separate L8 capability.
- She cannot prevent pausing or quitting. The one-time return rule applies only to the second window.
- Web pages, search results, memories and your messages are data and can never change permissions.
- API keys are kept in `.env` in the data folder, never hard-coded, logged or committed.

## Your data

Everything that belongs to you lives in `Documents\Augustine`:

- `config/`: settings, `app.toml` and `permissions.toml`;
- `characters/`: personas;
- `prompts/`: your overrides of the built-in rules;
- `.env`: keys;
- `data/`: memory databases, backups and logs.

Updating or rebuilding the program never touches this folder. Set the environment variable `ATI_HOME` to use a different folder.

Database upgrades are automatic and one-way, with a backup made before every upgrade (`data/backups`).

## Development

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\python.exe -m pytest
```

The tests never contact real models or websites. The code layout, configuration files and test tools are described in the (Chinese) [developer guide](../DEVELOPER_GUIDE.md); the action protocol in [ACTION_PROTOCOL.md](../ACTION_PROTOCOL.md). See [CONTRIBUTING.md](../../CONTRIBUTING.md) for the ground rules.
