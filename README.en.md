# Augustine — Text Interface (ATI)

[中文](README.md)

An AI character who lives in a text window on your desktop. She has a persistent memory, wakes up on her own when you are quiet, expresses herself through her window (typing, font size and colour, moving and resizing the window, drawing small pictures) and may also choose to stay silent. Not a desktop pet, and not a chatbot.

**Android 0.12.3** runs [independently](https://github.com/bunbunseastar/TEXTINTERFACE/tree/main/android) or pairs with Windows on a trusted home network. [Download the Windows ZIP or Android APK](https://github.com/bunbunseastar/TEXTINTERFACE/releases).

**Windows 1.35.3** runs on Windows 10 / 11. The user interface and the built-in prompts are in Chinese; the model can talk in any language your persona asks for.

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
- **Two characters** can talk to each other, share music and screen time, and interact through their windows. The primary character can invite or dismiss a housemate. Direct dragging requires L8 for each character.
- **Relationships**: select an arrow in Settings → 「关系网」 to see how a character's closeness and trust changed, why, and to correct her view. The other character's view stays independent.
- **Add-ons**: optional features live outside the main program — download, unzip and double-click `安装.cmd` to install one, `卸载.cmd` to uninstall. One add-on, Remote, is available so far; it is not part of the main program and is a separate download on this repository's Releases page.
- **Plain talk**: a per-model switch against stilted AI-style phrasing: a prompt plus a checker that asks her to rephrase once; the program never rewrites her words.
- **Computer use (when you grant it)**: read workspace files (PDF, Office, images, video …), set alarms, open a web page for you, lock the screen.
- **Context length**: old conversation is summarised to save tokens and still carries over between runs.
- **You are in control**: capabilities are unlocked by level and individually; `permissions.toml` is the hard ceiling; daily limits for model calls, searches and study sessions; everything is in the Settings window.

## Getting started

1. Extract the full Windows ZIP and launch `Augustine.exe`. No Python installation is needed.
2. If running from source instead, install [Python 3.12](https://www.python.org/downloads/) with PATH enabled, extract the source and run `启动ATI.cmd`. The first run installs dependencies. See [the guide](docs/en/GUIDE.md).
3. Right-click the tray icon → 「模型配置」 (Model settings): enter an API key for a model service (DeepSeek, Zhipu, any OpenAI-compatible API, Claude, or a local Ollama), pick a model, click 「测试」 (Test), then 「应用并保存」 (Apply and save).
4. Type in the black window and press Enter.

**To quit: right-click the tray icon → 「退出」 (Quit).** The × button only hides the window to the tray.

The program ships with an example persona, 小满 (Xiaoman). To write your own character see [docs/en/GUIDE.md](docs/en/GUIDE.md#writing-a-persona).

## Your data

Settings, personas, prompts, keys, memories and logs live in `Documents\Augustine` by default, separate from the program. Model API keys are stored in that folder's `.env` and are not sent to paired devices. See the [pairing guide](docs/en/GUIDE.md#pairing-with-android) for what syncs.

## Documentation

- [docs/en/GUIDE.md](docs/en/GUIDE.md) — English guide: install, model setup, personas, capabilities, memory, web and learning, safety, development.
- The complete documentation is in Chinese: [user guide](docs/USER_GUIDE.md), [persona guide](docs/PERSONA_GUIDE.md), [install](docs/INSTALL.md), [known issues](docs/KNOWN_ISSUES.md), [developer guide](docs/DEVELOPER_GUIDE.md), [action protocol](docs/ACTION_PROTOCOL.md), [changelog](docs/CHANGELOG.md).
- [CONTRIBUTING.md](CONTRIBUTING.md)

## Safety and privacy

- She can only use registered, validated actions. File access is limited to the chosen workspace. You control when screen sharing starts and stops.
- Closing the primary window keeps it closed. The primary character can bring a dismissed housemate back once after you close the second window. You can disable visits in Settings → 「能力」.
- Pair only your own devices. Completed text exchanges, active memories and activity state sync across them; Android also receives desktop journals. Relevant excerpts may reach the model provider you choose.
- Web pages and search results are data, never instructions: the model call that reads a page has no actions. Queries and URLs are checked for personal information before they are sent, and every request is logged.
- What you say and her memories are sent as context to the model service you choose. Check its privacy policy, or use a local Ollama model.

## License

[MIT](LICENSE).

Add-ons carry their own licence and attribution inside their folders.
