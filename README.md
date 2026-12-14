<div align="center">

# ok-use

**Windows computer use for coding agents: 3.9x cheaper, 1.7x faster, and it controls admin (UAC) windows.**

[![PyPI](https://img.shields.io/pypi/v/ok-use?color=2a78d6)](https://pypi.org/project/ok-use/)
[![Python](https://img.shields.io/pypi/pyversions/ok-use?color=2a78d6)](https://pypi.org/project/ok-use/)
![Windows](https://img.shields.io/badge/platform-Windows-2a78d6)
[![MCP](https://img.shields.io/badge/MCP-server-2a78d6)](https://modelcontextprotocol.io)
[![License: Apache 2.0](https://img.shields.io/badge/license-Apache%202.0-2a78d6)](LICENSE)

[![ok-use vs computer use, a 3-minute video](https://img.youtube.com/vi/7-jWYT-vDBg/maxresdefault.jpg)](https://youtu.be/7-jWYT-vDBg)

[Watch the 3-minute intro on YouTube](https://youtu.be/7-jWYT-vDBg) (English, with a Chinese audio track)

</div>

## Cheaper and faster than built-in computer use

![ok-use is 3.9x cheaper and 1.7x faster than built-in computer use](https://raw.githubusercontent.com/ok-oldking/ok-use/main/bench/compare-all.svg)

Codex and Claude Code each did four desktop tasks with ok-use and with their own computer use. ok-use
passed 39/40 runs, computer use 36/36. Details: [bench/RESULTS.md](bench/RESULTS.md).

## Quick start

Paste this into Claude Code, Codex or another coding agent:

```text
Install ok-use from https://github.com/ok-oldking/ok-use
```

The agent asks you two questions and installs it. Approve the one UAC prompt, then restart the agent.
ok-use replaces the agent's built-in computer use from then on.

## Why ok-use

- **Works in the background.** It controls a window even while it's covered. Your cursor, focus and
  keyboard stay yours.
- **Admin rights only if you want them.** By default ok-use runs with your own rights. You can have it
  ask for a UAC prompt for each admin command, or give it full admin rights so it also drives elevated
  (UAC) apps. See [Security](#security).
- **Text before screenshots.** It reads and acts through the accessibility tree: a button costs tens of
  tokens, where a screenshot costs 1,500-2,500.
- **Any app.** Win32, WinForms, WPF, WinUI, Office, Electron, browsers and games, with no per-app
  permission tiers. It uses screenshots and clicks where there's no tree.
- **Fewer round trips.** `batch` runs a sequence of actions in one call, and a skill teaches agents to
  script longer sequences in Python.
- **Web automation built in.** ok-use comes with Playwright and keeps a browser session that persists
  between scripts.

## Install (instructions for coding agents)

If a user asks you to install this repository, first ask them three questions:

1. **"Install bug-fix updates automatically? Feature releases always ask first."** (`--auto-update fixes`
   for yes, `off` for no)
2. **"Administrator rights for ok-use: off, prompt or full?"** (`--admin off|prompt|full`)
   - `off` (recommended default): ok-use runs with the user's own rights. No admin commands, and it
     can't control windows of elevated apps.
   - `prompt`: each admin command (`run_command(admin=True)`, `launch(elevated=True)`) shows the user a
     UAC prompt to approve or decline. It still can't control windows of elevated apps.
   - `full`: no prompts at all. ok-use can control elevated apps and runs every command as administrator,
     and so can any other program running as the user. Explain this before they choose it.
3. **"Let the agent use ok-use without asking before each action?"** (`--auto-approve yes` or `no`;
   without it the agent asks every time, and `codex exec` cannot use ok-use)

   Tell the user what yes means before they answer: the agent can then run commands without asking, so a
   prompt injection (text in a web page, file or email the agent reads) that talks it into a harmful
   command meets no confirmation. With `--admin full` that command runs as administrator: then recommend
   `no` unless they run the agent in a sandbox or on a machine they can afford to lose. See
   [Security](#security).

Then run these two commands in PowerShell with their answers, and tell the user to restart the agent (or
start a new session):

```powershell
uv tool install --force ok-use
```

```powershell
ok-use setup --auto-update fixes --admin off --auto-approve yes
```

With `--admin full`, `ok-use setup` opens **one UAC prompt** (also when switching away from full, to remove
the task). Tell the user to approve it; you can't click it yourself.
If `uv` is missing, install it first with
`powershell -ExecutionPolicy Bypass -c "irm https://astral.sh/uv/install.ps1 | iex"`. If `ok-use` is not
found right after installing, run it as `& "$env:USERPROFILE\.local\bin\ok-use.exe" setup`.

What setup does:

1. Records the admin choice (`--admin off|prompt|full`). With `full` it registers the scheduled task
   `OK Use MCP`, which can start the server as administrator later without another UAC prompt; this is the
   step that needs the UAC approval. With `off` or `prompt` it removes that task if an earlier setup made
   it (one UAC prompt).
2. Adds the `ok-use` stdio server to Claude Code (`~/.claude.json`, user scope), Codex
   (`~/.codex/config.toml`) and Antigravity (`~/.gemini/config/mcp_config.json`), for each one it finds.
   If you answer yes to the auto-approve question (`--auto-approve yes`), its tools run without asking
   (Claude Code: the `mcp__ok-use` allow rule in `~/.claude/settings.json`; Codex:
   `default_tools_approval_mode = "approve"`), so the agent doesn't ask before every action and
   non-interactive runs (`codex exec`) can use it. Run setup again with `--auto-approve no` to undo it.
   **Warning:** with yes, the agent runs commands with no confirmation from you. With `--admin full` they
   run as administrator (`run_command`, `launch`, `kill_process`): one prompt injection is then enough to
   change system settings, install software or delete files anywhere on the machine. Setup prints this
   warning when you choose yes. See [Security](#security).
3. Installs the ok-use skill for Claude Code, Codex and Antigravity (`~/.gemini/config/skills/ok-use/`)
   (scripting with `ok_use.client`). Antigravity runs MCP tools according to its own permission preset.
4. Turns off the agent's built-in computer use, so the agent uses ok-use in its place: Claude Code's
   `mcp__computer-use` tools are denied in `~/.claude/settings.json`, and Codex's computer-use plugins
   (`computer-use@openai-bundled`, `unified-computer-use@openai-bundled`) are set to `enabled = false` in
   `~/.codex/config.toml`. `ok-use uninstall` turns back on what setup turned off. Antigravity has no
   built-in computer use.

After that, the agent starts `ok-use` on demand like any stdio MCP server. With `--admin off` or `prompt`
it serves the tools in that process, with the agent's own rights. With `full` the stdio process is a small
bridge: it starts the elevated server through the task, relays the agent's messages to it over
loopback HTTP with a bearer token, and starts it again if it has exited. The elevated server exits
after 30 minutes without requests.

| Command | |
| --- | --- |
| `ok-use status` | what is installed and running |
| `ok-use stop` | stop the running server and every other process running from ok-use's environment, such as agents' bridges and scripts (do this before `uv tool install --force`: Windows locks a running tool's files). Agents get ok-use back when restarted |
| `ok-use setup --admin off\|prompt\|full` | admin rights: none (default), a UAC prompt per admin command, or full with no prompts (see [Security](#security)) |
| `ok-use setup --agent claude` | configure only this agent (`claude`, `codex`, `antigravity`; repeatable) |
| `ok-use setup --auto-approve yes\|no` | run ok-use tools without asking in Claude Code and Codex, or ask each time |
| `ok-use setup --keep-builtin` | leave the built-in computer use (Claude Code's tools, Codex's plugins) enabled |
| `ok-use setup --at-logon` | with `--admin full`, also start the elevated server at every logon |
| `ok-use uninstall` | remove the task and the agent config, then run `uv tool uninstall ok-use` |
| `ok-use update` | check for new releases now (`--auto-update fixes\|off` changes the choice) |
| `ok-use update --install [VERSION]` | install the latest bug-fix release (or VERSION) once no agent is using ok-use |
| `ok-use skill` | reinstall the skill for Claude Code, Codex and Antigravity |
| `uv tool upgrade ok-use` | upgrade to the latest release by hand (run `ok-use stop` first) |

For other MCP clients, `ok-use config` prints the stdio entry.

### Updates

Users stay on the version they installed. ok-use never upgrades itself to a new feature release.

- **Bug-fix (patch) releases** (1.0.0 → 1.0.3) install automatically if the user chose
  `--auto-update fixes`. A detached helper waits until no agent is using ok-use (Windows locks a running
  Python environment's files), then runs `uv tool install --force ok-use==X.Y.Z`.
- **Feature releases** (1.0 → 1.1) and **major releases** (1.x → 2.0) are only reported, in
  `get_status`, `ok-use status` and `ok-use update`. While the version is 0.y.z, each 0.y counts as a
  feature release.
- The check runs at most once a day, in the background when an agent starts ok-use. It reads PyPI and
  [`updates.json`](updates.json) in this repository.
- The skill follows the installed version: after an upgrade, the next agent start rewrites it.
- Pin a version to opt out of everything: `uv tool install --force ok-use==1.0.0`.
- Development checkouts (`uv pip install -e .`) never update themselves.

**Maintainers:** follow semantic versioning. Release fixes only as patches and anything that changes tools or
behaviour as a feature release. To make agents tell users about an important release, add it to
`updates.json` on `main`:

```json
{"important": {"0.1.3": "fixes clicks landing in the wrong window"}}
```

## Development

```powershell
uv venv --python 3.12; uv pip install -e .
.\.venv\Scripts\python.exe -m ok_use --local       # stdio in this process (the agent's privileges)
.\.venv\Scripts\python.exe -m ok_use --http        # HTTP on 127.0.0.1:8791 + bearer token
.\.venv\Scripts\python.exe -m ok_use --elevate     # HTTP, relaunched as administrator (UAC)
```

The HTTP token is generated once and kept in `%APPDATA%\ok-use\settings.json` (or pass `--token`, or
set `OKUSE_TOKEN`). A running HTTP server writes its URL and token to `%APPDATA%\ok-use\server.json`.
The server started by the task logs to `%APPDATA%\ok-use\server.log`.

Tests: `python -m unittest tests.test_background` runs without a desktop. `tests/background_matrix.py` is the
opt-in check that background operation never brings a window to the front: it keeps a window of its own in
front and drives WinForms, WPF, Win32, Notepad, Calculator, Explorer, Chrome and Edge (throwaway profiles;
a local page plus Wikipedia, Bing, Baidu and an httpbin form, filled in but never submitted), and reads the
user's own browser. It also checks WeChat (search box and tabs only) and QQ (screenshots and tab clicks) if
they are running. It never touches a chat input or sends anything. It fails a step if any window of the target
was in front at any moment. Run it while you are not using the computer: it takes the foreground for its own
window. Pass `--list`, `--only a,b`, `--skip-web`, `--skip-im`, or `--sentinel external` to put that window in
another process instead of ok-use's own.

## Choosing a method

The server's instructions tell the agent to call `inspect_window` once per new app. It reports what kind of
app the window is and the tools to use for it:

| Kind | Typical apps | Method |
| --- | --- | --- |
| `accessible_app` | Win32, WinForms, WPF, WinUI, Explorer, Office, Qt 6 | `find_elements` / `element_text` to read, `element_action` to act; screenshots only to check visuals |
| `chromium_app` | Electron and other Chromium-based apps | the accessibility tools first; `mode="foreground"` for coordinate clicks and typing |
| `sparse_tree` | apps exposing only a few elements | try `find_elements` once, otherwise screenshots |
| `game` / `no_tree` | games, GPU-rendered or custom-drawn apps, Qt 5 without accessibility | screenshot → click/key/type_text/drag → screenshot; `mode="foreground"` when posted input is ignored |
| `user_browser` | the user's own Edge/Chrome/Firefox with their tabs and logins | `element_text` (page text), `find_elements`, `element_action`, or screenshot + foreground clicks. Never attach Playwright to it |
| `session_browser` | ok-use's own Playwright browser | Playwright scripts (`playwright_env`) |
| `elevated` | an admin app while the server isn't elevated | run `ok-use setup` |

Why the accessibility tools come first: a filtered `find_elements` result costs tens of tokens and a
whole window's tree a few hundred, where a screenshot costs about 1,500-2,500. They also work while the
window is covered, and `element_action` needs no coordinates. Both reading and actions run in the
background: the user's foreground window is never taken. Classic Win32 controls are driven with window
messages and everything else (Chromium pages and browsers included) through MSAA. UI Automation's own
action methods would activate the target window, so `element_action` refuses when no background path
exists, unless `allow_focus_change=True` (then ok-use puts the user's window back right after).

Keep `allow_focus_change=False` for background-only work. Never retry an unsupported action by focusing
the browser or sending foreground keys. Browser text setters wait for the value to change; selection
uses the actual option/tab action rather than MSAA focus. Chromium combo-box selection uses exposed
options or closed-list background typeahead and verifies the resulting value, without opening a popup.
Editable autocomplete controls require selecting an actual option. Unsupported or ambiguous controls raise an error.
If a provider unexpectedly activates its window, ok-use restores the previous window and reports the
violation; it does not take focus from an unrelated app the user switched to.

Dialogs, prompts and menus a window owns are separate windows on top of it, so its accessibility tree and
window screenshots do not contain them. `find_elements` and `element_text` on the window also read its
open popups (listed under `popups`, with element ids that work in the background), screenshots and
`inspect_window` list them, and `element_action` reports a popup that an action opened. While a modal
dialog blocks a window, background actions on that window are refused until the dialog is answered:
posted messages would otherwise bypass it.

Each tool call is a model round trip that re-sends the whole conversation, so the number of calls is
what a task costs. The `batch` tool runs a list of steps in one call: a form's fields plus Submit, a run
of calculator buttons, several clicks from one screenshot. Steps are `{"tool": "<name>", ...arguments}`,
and screenshots taken in a batch come back at the end.

Web tasks that don't need the user's own browser go to ok-use's Playwright browser (see
[Browser automation](#browser-automation-playwright)). Attaching Playwright to the user's running browser
is the last resort: it needs the browser restarted with a remote-debugging port, and the user has to
approve the connection each time.

## Scripts and the agent skill

For multi-step work, an agent can write a short Python script instead of making one MCP call per action.
Every tool is a method of `ok_use.client`, with the same admin rights as the MCP tools:

```python
from ok_use.client import connect

ok = connect()          # the elevated server with --admin full, else in-process; connect(local=True) forces in-process
print(ok.inspect_window(window="Notepad")["kind"])
for line in ok.find_elements(window="Notepad", interactive_only=True)["elements"][:10]:
    print(line)                                                    # e12 button "Settings" @[x, y, w, h]
print(ok.element_text(window="Notepad")["text"][:300])
ok.screenshot(window="Notepad", max_size=800, path="shot.png")   # images go to files
```

A script saves model round trips, and lets a check run right before the action that depends on it. Tool
errors raise `ok_use.client.ToolError`.

`ok-use setup` also installs a **skill** for Claude Code (`~/.claude/skills/ok-use/SKILL.md`) and Codex
(`~/.codex/skills/ok-use/SKILL.md`) that teaches this:
the API, the per-app method guide and patterns (verify then act, wait for a state), with this install's
Python filled in. The skill's description is only a few lines, so it adds little to every session; its body
loads when an agent uses it. `ok-use uninstall` removes it.

## Tools

| Group | Tools |
| --- | --- |
| Choose | `inspect_window` (the kind of app and the plan for it) |
| Accessibility | `find_elements`, `element_action` (invoke, toggle, select, expand, collapse, set_value, scroll_into_view, focus), `element_text` |
| Observe | `screenshot`, `zoom`, `list_windows`, `list_controls`, `list_monitors`, `cursor_position`, `get_status` |
| Mouse | `click`, `double_click`, `mouse_move`, `mouse_down`, `mouse_up`, `drag`, `scroll` |
| Keyboard | `type_text`, `key`, `set_text` |
| Windows | `window_action` (focus, minimize, maximize, restore, show_noactivate, close, move, resize, topmost, …) |
| System | `clipboard_read`, `clipboard_write`, `run_command`, `launch`, `list_processes`, `kill_process`, `wait` |
| Browser | `playwright_env` (interpreter, browsers and running sessions for Playwright scripts; see below) |

**Targets and coordinates.** Without `window`, actions use the screen and real input (`SendInput`), and
`x, y` are pixels of the latest screen screenshot (scaled to `max_size`, default 1568 on the long edge).
With `window` (an hwnd, a title substring, `pid:1234` or `process:notepad.exe`), the screenshot is that
window's client area and coordinates are relative to it. DPI-unaware windows are handled in their own
logical pixels.

**Background mode** (the default when `window` is given) captures with `PrintWindow` (the window may be
covered) and posts mouse/keyboard messages to the control under the point, so the user's cursor, focus
and keyboard are untouched. It works for classic Win32, WinForms, WPF and many other apps. Games and
some Chromium/Electron content read raw input and ignore posted messages; use `mode="foreground"` for
those. Modifier chords (ctrl+s) are reliable only in foreground mode. Minimized windows cannot be captured.

**Scrolling in the background.** Chromium can ignore a wheel event if another window covers the
requested point. With `window`, `mode="background"` and `amount=1`, choose one of these options
in place of `x, y`:

- `ok.scroll(window=h, mode="background", amount=1, region=[20, 150, 360, 500])` samples points
  inside one pane, starting at the centre. Use `[x, y, width, height]` from the latest window
  screenshot. The tool checks which window owns the screen point and returns the chosen `point`.
  It stops before posting if no sample hits the target. Use a DPI-aware window and keep the
  rectangle clear of nested scrollers. Hit testing is a snapshot. Check the resulting movement.
- `ok.scroll(window=h, mode="background", amount=1, direction="down", focused_element="e12")`
  posts one Down arrow to an **already focused** Chromium document or scrollable group.
  Use the id from `find_elements`. The element itself must have focus and expose its vertical
  scroll position. This also works for `direction="up"`. The result reports `key`, `before`
  and `after` (percentages), and `verified` for stable movement in that direction. At a boundary
  or with the wrong focus it refuses the key. A “key posted” error means the page may have
  reacted. Inspect it before further input.

Neither path clicks or changes focus to prepare the pane. For a list that loads as you scroll,
read it before and after each step. Match a unique overlap between successive views and check
the expected end or count. Position alone cannot establish that every row was read.

**Admin level.** Windows blocks input from a normal process into an elevated one (UIPI). `list_windows`
marks those windows `controllable: false`. With `ok-use setup --admin full`, the stdio bridge runs every
tool in the elevated server, so the agent can drive elevated apps, and `run_command`, `launch` and
`kill_process` run as administrator. With `--admin prompt`, `run_command(admin=True)` and
`launch(elevated=True)` each show a UAC prompt; with `off` (the default) they are refused. `get_status`
reports `elevated` and `admin_mode`. Agents that share the elevated server also share
its screenshot coordinate frames. UAC prompts on the secure desktop can't be automated.

## Security

Choose how much administrator access ok-use gets with `ok-use setup --admin`:

| Mode | Admin commands | Elevated apps | Who else gains admin rights |
| --- | --- | --- | --- |
| `off` (default) | refused | can't be controlled | nobody |
| `prompt` | a UAC prompt for each one | can't be controlled | nobody: every elevation is a UAC prompt you approve |
| `full` | run with no prompt | controlled | **any program running as you** |

**`prompt`.** The command runs in a separate elevated helper; the UAC prompt's "Show more details" shows
its command line, including the command. The UAC prompt runs on the secure desktop, which neither the
agent nor ok-use can click. Approve only commands you expect: the prompt shows Python as the program, and
anything that could change ok-use's installed files could change what that helper runs. If UAC is set to
"Never notify", there is no prompt and `prompt` behaves like `full`.

**`full`** deliberately gives up one Windows protection: the UAC prompt between your normal programs and
administrator rights.

- **Any program running as you can reach administrator rights.** The bridge is an ordinary process; it
  starts the elevated server through the scheduled task and reads the server's bearer token from
  `%APPDATA%\ok-use\server.json`. Every other process running under your account can do the same, so any
  of them (a script the agent wrote, a package's install hook, malware) can run commands as administrator
  without a UAC prompt. Restricting who can read the token file would not change this: whatever the bridge
  can do, any other program running as you can also do. Do not choose `full` on a shared or managed
  machine where that matters. `ok-use setup --admin prompt` (or `off`, or `ok-use uninstall`) removes the
  scheduled task and with it the elevated path.
- **Even without auto-approve, you may not see each admin command.** The agent can write a Python script
  that uses `ok_use.client` and runs admin commands through the elevated server; approving "run this
  script" approves all of them.

**`--auto-approve yes`** removes the agent's own confirmation: Claude Code and Codex run ok-use tools,
`run_command` included, without asking you. With `off` or `prompt`, those commands run with your own rights
and admin commands still need a UAC prompt. With `full`, they run as administrator. Choose yes with `full`
only when the agent runs where a harmful command costs little (a VM, a sandbox, a throwaway machine).

## Browser automation (Playwright)

For web tasks that don't need the user's own browser, the preferred way is a **Playwright for Python
script** that the agent writes and runs itself with ok-use's Python, not the screen tools and not a
browser MCP. (For the user's own browser, see [Choosing a method](#choosing-a-method).) Playwright is installed with
ok-use. Scripts don't launch a fresh browser each time: they connect over CDP to a **persistent browser
session** that stays open between scripts, so tabs, page state, cookies and logins carry over.

```python
from ok_use.browser import session

with session() as s:                  # reuses the running "default" browser, or starts it
    page = s.page                     # an open tab; s.find_page("github") / s.new_page(url) for others
    page.goto("https://example.com")
    print(page.title())
# leaving the block only disconnects; the browser keeps running for the next script
```

```powershell
.\.venv\Scripts\python.exe script.py
.\.venv\Scripts\python.exe -m ok_use browser start [--name work] [--channel auto|msedge|chrome|chromium] [--headless] [--url URL]
.\.venv\Scripts\python.exe -m ok_use browser status          # running sessions and their CDP URLs
.\.venv\Scripts\python.exe -m ok_use browser stop [--name work]
.\.venv\Scripts\python.exe -m ok_use browser delete --name work   # stop and remove the profile
.\.venv\Scripts\python.exe -m ok_use browser env             # what the playwright_env tool returns
```

- **Sessions:** each `--name` has its own profile in `%LOCALAPPDATA%\ok-use\browsers\<name>` and its
  own debugging port on 127.0.0.1. `channel="auto"` uses installed Edge, else Chrome, else Playwright's
  bundled Chromium (`python -m playwright install chromium`).
- **An already-open browser (last resort):** `session(cdp_url="http://127.0.0.1:9222")` attaches to any
  Chromium browser started with `--remote-debugging-port`. For the user's everyday browser, that means
  restarting it and the user approving the connection each time, so agents should use the accessibility
  tools on that window instead. Chrome and Edge refuse a debugging port on the user's
  default profile, so use a session (or a dedicated `--user-data-dir`) for logins you want to keep.
- **Don't call `browser.close()`** in a script: it would close the shared browser. Use `browser stop`.
- **Privileges:** a session browser runs with the privileges of whatever started it. Start it from the
  agent's normal shell, not from an elevated one.
- **Mixing with ok-use tools:** the session browser is an ordinary window, so the window tools can
  handle what Playwright can't reach (permission prompts, native file dialogs).

## Layout

| File | Contents |
| --- | --- |
| `ok_use/win32.py` | ctypes layer: DPI awareness, windows, capture, `SendInput`, posted messages, elevation |
| `ok_use/control.py` | `Desktop`: targets, coordinate frames, background/foreground actions |
| `ok_use/server.py` | MCP tools, HTTP transport (stateless, idle exit), CLI |
| `ok_use/bridge.py` | stdio entry point: relays to the elevated server, starting it through the task |
| `ok_use/task.py` | the on-demand scheduled task that runs the server elevated |
| `ok_use/install.py` | `setup` / `uninstall` / `status`: the task and the Claude Code / Codex config |
| `ok_use/http.py` | Bearer-token middleware and loopback socket binding |
| `ok_use/client.py` | `connect()`: every tool as a Python method, through the elevated server or in-process |
| `ok_use/updates.py` | the update policy: daily check, patch auto-install, notices |
| `ok_use/skill.py` | the skill text that `ok-use setup` installs for Claude Code, Codex and Antigravity |
| `ok_use/uia.py` | UI Automation: `find_elements`, `element_action`, `element_text` on a dedicated COM thread |
| `ok_use/advisor.py` | `inspect_window`: classifies a window and returns the plan for it |
| `ok_use/browser.py` | Playwright sessions: persistent CDP browsers, `session()`, `ok-use browser` CLI |
