# Augustine — Text Interface (ATI)

[中文](README.md)

An AI character who lives in a text window on your desktop. She has a persistent memory, wakes up on her own when you are quiet, expresses herself through her window (typing, font size and colour, moving and resizing the window, drawing small pictures) and may also choose to stay silent. Not a desktop pet, and not a chatbot.

**Android version**: a standalone Android app lives in the [`android`](https://github.com/bunbunseastar/TEXTINTERFACE/tree/main/android) folder of this repository (version 0.10.2, APK on the Releases page).

**Current version: 1.29.2.** Windows 10 / 11 only. The user interface and the built-in prompts are in Chinese; the model can of course talk in any language your persona asks for.

> **Note**: this is a vibe-coded project. All of the code was written by Claude Code and Codex; the author is not a programmer and only describes what they want, tries it out and decides what to keep.

## What she can do

- **The window is her body**: type character by character, change font size and colour, move, resize, fade, minimise; offer clickable choices and draw pixel pictures. Every one of these is a validated *action*; actions you have not enabled are refused.
- **Wakes up on her own**: when you say nothing, she wakes at intervals you set and the model decides what (if anything) to do. Do-not-disturb and pause are always available.
- **Long-term memory**: conversations are consolidated into memories and recalled by meaning (embeddings) and by words; memories fade unless they come up again; every night she "sleeps" and writes a diary, weekly summaries and life chapters; she remembers dated plans and is woken on the day.
- **Self-knowledge**: habits, preferences and opinions slowly form from repeated experience, each with evidence, approved by you by default and revocable; periodic "personality check-ups" show drift. The core persona you write can be changed by neither the program nor her.
- **Emotions**: mood, energy and boredom computed from events and the time of day; she can also state her own feeling. With the capability enabled she sees her state with every decision; the settings show a daily curve and every change with its cause. Ten basic feelings and their combinations are shown as a radar chart. If you sit at the computer for hours without talking to her, or do not open the program for days, she gets lonely and sad and may try to get your attention, or sulk. Ideas from [dsh-emotion](https://github.com/Fyue7/dsh-emotion) and [dsh-emotion-state](https://github.com/zxl176463834/dsh-emotion-state).
- **Read-only web and self-directed learning**: search with a service you choose and read web pages. A page is first summarised by a separate model call that has no actions at all; she only sees the summary. She keeps a list of things she wants to know and decides by herself when to study one in the background, writing notes (with sources) and her own opinion into memory.
- **Body language and wishes**: she can pop out in front of your screen (without taking your keyboard, limited per hour, never during do-not-disturb), wiggle, or shout a line in huge letters; when she is bored or happy the program tells her the usual tendencies (never lines). She can ask you for something; dropping a file into that wish's workspace folder gives it to her.
- **Sleep**: when she is drowsy she can really go to sleep; when and for how long is her own call. Asleep she does not answer and no model is called; your messages wait until she wakes. Shaking, clicking or pressing the window a few times wakes her, and the tray entry 「叫醒她」 (wake her) always does. She recovers much faster than a human and needs no fixed eight hours.
- **Motion sense**: pressing, dragging and shaking the window leave sensations that build up where you press, spread and fade; long presses wake her; flung windows glide. She reads it as words, never numbers.
- **Music together (off by default)**: while NetEase Cloud Music, QQ Music or Spotify is playing she knows what song is on and decides herself whether and how to sway her window to the beat; she can look up lyrics and top comments, note what she thinks of a song, have a listening model describe short clips, and skip or pause when you ask her to (NetEase Cloud Music only for now). Each part is switched on in Settings → 「陪听歌」.
- **Show her your screen**: from the tray you pick a region or a window; every so often the vision model describes it for her. Only you can start and stop it, a marker stays on screen while sharing, and captures are never saved.
- **Two characters (1.26–1.29)**: a second persona can move in with her own window. They hear what you say to each other, talk to one another, bump, squeeze and stick to each other's windows, and listen to music and look at your shared screen together. Each keeps her own memory and settings; talking and touching are limited.
- **Add-ons**: optional features live outside the main program — download, unzip and double-click `安装.cmd` to install one, `卸载.cmd` to uninstall. One add-on, Remote, is available so far; it is not part of the main program and is a separate download on this repository's Releases page.
- **Plain talk**: a per-model switch against stilted AI-style phrasing: a prompt plus a checker that asks her to rephrase once; the program never rewrites her words.
- **Computer use (when you grant it)**: read workspace files (PDF, Office, images, video …), set alarms, open a web page for you, lock the screen.
- **Context length**: old conversation is summarised to save tokens and still carries over between runs.
- **You are in control**: capabilities are unlocked by level and individually; `permissions.toml` is the hard ceiling; daily limits for model calls, searches and study sessions; everything is in the Settings window.

## Getting started

1. Install [Python 3.12](https://www.python.org/downloads/) (tick "Add python.exe to PATH").
2. Download this repository, unzip it and double-click `启动ATI.cmd` ("start ATI"). The first run installs the runtime (needs internet, a few minutes).
   Without Python: double-click `打包.cmd` ("build") to produce `dist\Augustine\Augustine.exe`; the whole folder can be copied to another PC. See [docs/en/GUIDE.md](docs/en/GUIDE.md).
3. Right-click the tray icon → 「模型配置」 (Model settings): enter an API key for a model service (DeepSeek, Zhipu, any OpenAI-compatible API, Claude, or a local Ollama), pick a model, click 「测试」 (Test), then 「应用并保存」 (Apply and save).
4. Type in the black window and press Enter.

**To quit: right-click the tray icon → 「退出」 (Quit).** The × button only hides the window to the tray.

The program ships with an example persona, 小满 (Xiaoman). To write your own character see [docs/en/GUIDE.md](docs/en/GUIDE.md#writing-a-persona).

## Your data

Settings, personas, prompts, keys, memories and logs live in `Documents\Augustine`, separate from the program. Nothing is uploaded anywhere except what is sent to the model and search services you choose. API keys are stored only in that folder's `.env`.

## Documentation

- [docs/en/GUIDE.md](docs/en/GUIDE.md) — English guide: install, model setup, personas, capabilities, memory, web and learning, safety, development.
- The complete documentation is in Chinese: [user guide](docs/USER_GUIDE.md), [persona guide](docs/PERSONA_GUIDE.md), [install](docs/INSTALL.md), [known issues](docs/KNOWN_ISSUES.md), [developer guide](docs/DEVELOPER_GUIDE.md), [action protocol](docs/ACTION_PROTOCOL.md), [changelog](docs/CHANGELOG.md).
- [CONTRIBUTING.md](CONTRIBUTING.md)

## Safety and privacy

- She can only use registered, validated actions that you have enabled. She cannot run commands, read your files, take screenshots, record audio or use the camera.
- She cannot stop you from pausing, closing or quitting. A window you closed yourself is not reopened by her unless you allow it.
- Web pages and search results are data, never instructions: the model call that reads a page has no actions. Queries and URLs are checked for personal information before they are sent, and every request is logged.
- What you say and her memories are sent as context to the model service you choose. Check its privacy policy, or use a local Ollama model.

## License

[MIT](LICENSE).

Add-ons carry their own licence and attribution inside their folders.
