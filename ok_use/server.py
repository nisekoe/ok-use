"""ok-use: a computer-use style MCP server for the Windows desktop.

It works on any app: screenshots,
mouse, keyboard, windows, clipboard, processes and shell commands. Window-targeted actions run in
the background by default (posted messages + PrintWindow), so the user's own mouse and keyboard
stay free. Run it elevated (--elevate, or the logon task) to control elevated apps and run admin
commands.

  ok-use setup            configure Claude Code / Codex; --admin off|prompt|full chooses admin rights
  ok-use uninstall        undo setup
  ok-use status           show what is installed and running
  ok-use                  stdio for an agent; relays to the elevated server with --admin full
  ok-use --local          stdio, always in this process (the agent's own privileges)
  ok-use --http           HTTP on 127.0.0.1:8791 with a bearer token
  ok-use --elevate        HTTP, relaunched as administrator (UAC prompt)
  ok-use config           print an .mcp.json snippet
  ok-use browser ...      Playwright browser sessions: start | stop | status | env | install | delete
"""
from __future__ import annotations

import argparse
import asyncio
import functools
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

NAME = 'ok-use'
DEFAULT_PORT = 8791
Window = str | int | None  # hwnd, title substring, "pid:N" or "process:name.exe"; None = the screen

INSTRUCTIONS = """Computer use for Windows: see and control any application on this desktop, \
also while its window is covered or in the background.

CHOOSE THE METHOD PER APP. Call inspect_window(window) once for each new app: it reports the kind of app and a \
plan. In short:
1. Desktop apps with an accessibility tree (most: Win32, WinForms, WPF, WinUI, Explorer, Office, Qt 6, \
Electron): read with find_elements (filter by name and/or role) and element_text; act with element_action \
(invoke, toggle, select, expand, set_value) in the background without taking the user's foreground window. Text costs tens of tokens where a screenshot costs ~1,500-2,500, \
it works on covered windows, and actions need no coordinates. Take a screenshot only to check visuals or when \
an element is missing or an action fails.
2. Games and custom-drawn apps (no tree): screenshot -> click/key/type_text/drag/scroll -> screenshot. Use a \
small max_size and zoom for detail to save tokens. Games often need mode="foreground".
3. Web pages:
 - In the user's own browser (their open tabs, logins): use that window with element_text (page text), \
find_elements and element_action, or screenshot + click/type_text with mode="foreground". Do not attach \
Playwright to it: that needs the browser restarted with remote debugging and the user approving it every time.
 - Any other web task: Playwright scripts against ok-use's own persistent browser (call playwright_env once): \
no prompts, full DOM control. Use the window tools only for what Playwright cannot reach (permission prompts, \
native file dialogs).

BATCH. Every tool call is a model round trip that re-reads the whole conversation, so the number of calls is \
what a task costs. Put every sequence you can predict into ONE batch call: all of a form's fields plus Submit, a \
run of calculator buttons, the clicks on several targets from one screenshot, typing then a key. End the batch \
with one check (element_text, find_elements or a screenshot) instead of checking after each step. Do not take a \
screenshot after every action: check once, when the result matters.

SCRIPTS. For work that needs logic between steps (check a state right before acting, loop until something appears, read a list then act on each item) write a short Python script instead of one call per step: `from ok_use.client import connect; ok = connect()` gives every tool as a method (ok.find_elements(window=...), ok.element_action(...), ok.screenshot(window=..., path="x.png")), with the same admin rights as these tools. Run it with this server's Python (get_status reports it as "python"; use python.exe, not pythonw.exe).

COORDINATES. Pixels of the latest screenshot of the same target (the screen, or one window), so take a \
screenshot of a target before clicking by coordinates. find_elements rects use the same frame.
TARGETS. Omit `window` to act on the screen with real input (moves the user's cursor). Pass `window` (hwnd from \
list_windows, a title substring, "pid:1234" or "process:notepad.exe") to work inside that window; screenshots \
then show only its client area, even when it is covered.
MODE for click/key/type_text/scroll with a window: "background" (default) posts messages without focusing the \
window or moving the cursor; "foreground" focuses it and sends real input. Background input works for most \
classic Win32/WinForms/WPF apps but games and Chromium content often ignore it: if an action has no visible \
effect, retry with mode="foreground". drag uses real input by default.
TEXT ENTRY. To put more than a few words into a field or editor (several lines, a path, a form value), set it in \
one step: element_action(action="set_value", value=...) on the field from find_elements, or set_text(window=...) \
on the focused edit control. Both are instant, work in the background and cannot garble, also when the task says \
"type". Then check once with element_text. If neither reaches the field, or the text must go in at the cursor \
without replacing the rest: clipboard_write + key("ctrl+v"). Use type_text for short input and when keystrokes \
themselves matter (a search box that reacts to each key, a terminal, a game); it is slower (one character at a \
time in some editors) and background typing can report success while the app ignores it.
ADMIN. get_status says whether the server is elevated; windows with controllable=false belong to elevated \
processes. run_command and launch run with the server's privileges. Minimized windows cannot be captured: \
window_action(action="show_noactivate") first."""


def build_server(desktop=None):
    from mcp.server import MCPServer
    from mcp.server.mcpserver.exceptions import ToolError
    from mcp.server.mcpserver.utilities.types import Image

    from .control import Desktop

    desk = desktop or Desktop()
    mcp = MCPServer(NAME, instructions=INSTRUCTIONS)
    tools: dict[str, Any] = {}  # name -> plain function, for batch

    def tool():
        def deco(fn):
            tools[fn.__name__] = fn
            if asyncio.iscoroutinefunction(fn):
                @functools.wraps(fn)
                async def wrapper(*args, **kwargs):
                    try:
                        return await fn(*args, **kwargs)
                    except ToolError:
                        raise
                    except Exception as e:  # noqa: BLE001
                        raise ToolError(f'{type(e).__name__}: {e}') from e
            else:
                @functools.wraps(fn)
                def wrapper(*args, **kwargs):
                    try:
                        return fn(*args, **kwargs)
                    except ToolError:
                        raise
                    except Exception as e:  # noqa: BLE001
                        raise ToolError(f'{type(e).__name__}: {e}') from e
            return mcp.tool()(wrapper)
        return deco

    def image_result(data: bytes, info: dict, fmt: str) -> list:
        return [Image(data=data, format='jpeg' if fmt.lower() in ('jpg', 'jpeg') else fmt.lower()),
                json.dumps(info)]

    # -- observe ---------------------------------------------------------------------
    @tool()
    def screenshot(window: Window = None, monitor: int | None = None, max_size: int = 1568,
                   format: str = 'png', method: str = 'auto') -> list:
        """Capture the screen (monitor index, -1 = all monitors; default primary) or a window's client area.

        Sets the coordinate frame for later actions on the same target. The image is scaled to fit
        max_size on its long edge (0 = full resolution). method for windows: auto | printwindow
        (works while covered) | screen (copies what is visible). format: png | jpeg | webp.
        A window capture lacks the dialogs it owns: they are listed under `popups` with their rects."""
        data, info = desk.screenshot(window, monitor, max_size, format, method)
        return image_result(data, info, format)

    @tool()
    def zoom(region: list[float], window: Window = None, max_size: int = 1568, format: str = 'png') -> list:
        """Look closer at [x, y, width, height] of the target's latest screenshot frame (full detail).
        Does not change the coordinate frame."""
        data, info = desk.zoom(region, window, max_size, format)
        return image_result(data, info, format)

    @tool()
    def list_windows(query: str | None = None, include_hidden: bool = False) -> dict:
        """Top-level windows in z-order (topmost first): hwnd, title, class, pid, process, rect, client,
        state, elevated/integrity and whether this server can control it. `cloaked` is the DWM cloak state
        (0 none, null unknown); `other_virtual_desktop` marks a window on another virtual desktop, which still
        reports visible: Chromium apps there can give stale screenshots. query filters by title, process or
        class name."""
        return {'windows': desk.list_windows(query, include_hidden)}

    @tool()
    def list_controls(window: str | int, max_items: int = 300) -> dict:
        """Classic Win32 child windows (handle, class, text, rect in the screenshot frame). Pass a handle as
        `control` to type_text / key / set_text. For most apps find_elements sees far more (WinUI, WPF, Qt,
        Chromium content has no child windows)."""
        return {'controls': desk.list_controls(window, max_items)}

    # -- accessibility (UI Automation) --------------------------------------------------
    from .uia import Uia
    uia = Uia(desk)

    @tool()
    def inspect_window(window: str | int) -> dict:
        """What kind of app a window is (accessible desktop app, sparse tree, game/custom-drawn, the user's
        browser, ok-use's Playwright browser, Electron app, elevated) and the plan for it: which tools to use.
        Call it once per new app before choosing between find_elements and screenshots."""
        from .advisor import classify
        from . import updates
        out = classify(desk, uia, window)
        note = updates.notice()
        if note:
            out['update_notice'] = note
        return out

    @tool()
    def find_elements(window: Window = None, name: str | None = None, role: str | None = None,
                      automation_id: str | None = None, interactive_only: bool = False, within: str | None = None,
                      max_results: int = 40, include_offscreen: bool = False) -> dict:
        """Find UI elements in a window's accessibility tree, as one compact line each:
        `e12 button "Save" @[x, y, w, h] value="..." on|off selected expanded disabled`.
        name: case-insensitive substring. role: button, edit, checkbox, combobox, listitem, menuitem, tabitem,
        treeitem, hyperlink, text, document, radiobutton, slider, ... ("button|hyperlink" for several).
        interactive_only: only controls you can act on. within: an element id to search inside it.
        With no filters, lists the named and interactive elements. Dialogs and prompts the window owns
        (separate windows on top of it) are searched too and listed under `popups`; a window blocked by a
        modal one refuses actions until it is answered. Ids work with element_action and
        element_text until the UI changes. Works on covered windows; costs far fewer tokens than a screenshot."""
        return uia.find(window, name, role, automation_id, interactive_only, within, max_results, include_offscreen)

    @tool()
    def element_action(element: str, action: str = 'invoke', value: str | None = None,
                       allow_focus_change: bool = False) -> dict:
        """Operate an element from find_elements without coordinates, the mouse or the keyboard, in the
        background by default. action: invoke (press a button, link, menu
        item; for check boxes it toggles), toggle, select, expand, collapse, set_value (text fields, or a
        combo box's item by its text; pass value), scroll_into_view, focus. Classic Win32 controls are driven with window messages and others
        through MSAA. Text and selection changes are verified. Unsupported controls fail; do not
        automatically retry with focus or foreground keys. allow_focus_change=True explicitly permits
        UI Automation to activate the target window temporarily; avoid it for background-only tasks."""
        return uia.act(element, action, value, allow_focus_change)

    @tool()
    def element_text(element: str | None = None, window: Window = None, max_chars: int = 4000) -> dict:
        """Read text without a screenshot: a document's or page's text (browsers, editors), a field's value,
        or the visible names inside a container or whole window (dialog messages, lists, labels).
        Pass an element id from find_elements, or a window to read all of it."""
        return uia.text(element, window, max_chars)

    @tool()
    def list_monitors() -> dict:
        """Monitors in physical pixels; index 0 is the primary monitor."""
        from . import win32
        return {'monitors': [m.as_dict() for m in win32.monitors()]}

    @tool()
    def cursor_position(window: Window = None) -> dict:
        """Mouse cursor position in the target's screenshot frame (and in screen pixels)."""
        return desk.cursor_position(window)

    @tool()
    def get_status() -> dict:
        """Server privileges (elevated, integrity), user, session, monitors and the foreground window."""
        from . import updates
        out = desk.status()
        out['update'] = updates.status()
        note = updates.notice()
        if note:
            out['update_notice'] = note
        return out

    # -- mouse -------------------------------------------------------------------------
    @tool()
    def click(x: float | None = None, y: float | None = None, button: str = 'left', clicks: int = 1,
              window: Window = None, mode: str = 'auto', modifiers: str | None = None) -> dict:
        """Click at (x, y) in the target's frame (screen mode: current cursor position when omitted).
        button: left | right | middle. clicks: 2 = double click. modifiers e.g. "ctrl" or "shift+ctrl".
        With real input the cursor hovers briefly before the press and the button stays down 0.05 s,
        so apps that poll the mouse each frame (games) see the click."""
        return desk.click(x, y, button, clicks, window, mode, modifiers)

    @tool()
    def double_click(x: float, y: float, window: Window = None, mode: str = 'auto') -> dict:
        """Double left click at (x, y)."""
        return desk.click(x, y, 'left', 2, window, mode)

    @tool()
    def mouse_move(x: float, y: float, window: Window = None, mode: str = 'auto') -> dict:
        """Move the mouse to (x, y) (hover). Background mode sends WM_MOUSEMOVE without moving the cursor."""
        return desk.mouse_move(x, y, window, mode)

    @tool()
    def mouse_down(button: str = 'left', x: float | None = None, y: float | None = None,
                   window: Window = None, mode: str = 'auto') -> dict:
        """Press and hold a mouse button (optionally at x, y). Release it with mouse_up."""
        return desk.mouse_button('down', button, x, y, window, mode)

    @tool()
    def mouse_up(button: str = 'left', x: float | None = None, y: float | None = None,
                 window: Window = None, mode: str = 'auto') -> dict:
        """Release a mouse button (optionally at x, y)."""
        return desk.mouse_button('up', button, x, y, window, mode)

    @tool()
    def drag(start_x: float, start_y: float, x: float, y: float, button: str = 'left', window: Window = None,
             mode: str = 'auto', duration: float = 0.6, modifiers: str | None = None, hold: float = 0.15) -> dict:
        """Press at (start_x, start_y), hold `hold` seconds, glide to (x, y) over `duration` seconds,
        hover there briefly and release. modifiers (e.g. "ctrl" to copy, "shift") are held throughout.
        mode="auto" uses real input even with `window` (focuses it and moves the cursor), because drag
        and drop (OLE, Explorer, list reordering, Chromium) ignores posted messages. mode="background"
        posts the drag to the control under the start point without touching the real mouse; it works
        only where the app reads the button from the message itself (many games and custom-drawn views)
        and fails or stops early where it captures the mouse or checks the real button (common-control
        sliders, scroll bars, Tk, WinUI, Explorer). Check with a screenshot. For multi-stage drags use mouse_down, mouse_move (repeatable) and mouse_up."""
        return desk.drag(start_x, start_y, x, y, button, window, mode, duration, modifiers, hold)

    @tool()
    def scroll(x: float | None = None, y: float | None = None, direction: str = 'down', amount: int = 3,
               window: Window = None, mode: str = 'auto', region: list[float] | None = None,
               focused_element: str | None = None) -> dict:
        """Scroll the wheel at (x, y): direction up | down | left | right, amount in notches (one wheel
        event per notch). With window and amount=1, two background options replace x/y:
        region=[x,y,width,height] in screenshot pixels samples exposed points inside a single pane.
        Check movement separately. For a covered Chromium document or pane that already has focus,
        focused_element (id from find_elements) sends one up/down arrow and checks the scroll position.
        Neither option requests focus, clicks, or automatically tries the other method."""
        if focused_element is not None:
            if region is not None or x is not None or y is not None:
                raise ValueError('focused_element cannot be combined with region or x/y')
            return uia.scroll_key(window, focused_element, direction, amount, mode)
        return desk.scroll(x, y, direction, amount, window, mode, region)

    # -- keyboard ----------------------------------------------------------------------
    @tool()
    def type_text(text: str, window: Window = None, mode: str = 'auto', control: int | None = None) -> dict:
        """Type text as keystrokes (any Unicode; newlines press Enter) into the focused control, or into
        `control`. For more than a few words use element_action(set_value) or set_text instead (instant, cannot
        garble); type_text is for short input and for apps that react to each key. In background mode (the default with a window) it goes to the window's focused control without
        focusing the window: no need to focus or click the field first.
        Real (foreground) typing goes as fast as the app takes it (~2 ms per character) in most apps; text
        boxes on the text services framework (Windows 11 Notepad, UWP/WinUI) need ~12 ms per character
        ("paced" in the result). Check the result with element_text: background typing can be ignored."""
        return desk.type_text(text, window, mode, control)

    @tool()
    def key(keys: str, repeat: int = 1, hold: float = 0.0, window: Window = None, mode: str = 'auto',
            control: int | None = None) -> dict:
        """Press a key or chord: "enter", "ctrl+s", "alt+f4", "win+r", "shift+tab", "f5", "a".
        repeat presses it again; hold keeps it down for that many seconds. With real input (foreground)
        each press lasts at least 0.05 s and chord keys go down 20 ms apart, so apps that poll the
        keyboard each frame (games) see it."""
        return desk.key(keys, repeat, hold, window, mode, control)

    @tool()
    def set_text(text: str, window: str | int, control: int | None = None) -> dict:
        """Replace the whole text of an edit control (the focused one, or `control`) in one step: the way to
        enter several lines or a long value (Notepad's editor, a text box, a file-name box), instant, in the
        background, never garbled. Prefer it (or element_action set_value) to type_text for more than a few
        words, also when asked to "type". A rare app that tracks keystrokes itself may miss it: check with
        element_text, and fall back to clipboard_write + key("ctrl+v")."""
        return desk.set_text(text, window, control)

    # -- windows ------------------------------------------------------------------------
    @tool()
    def window_action(window: str | int, action: str, x: int | None = None, y: int | None = None,
                      width: int | None = None, height: int | None = None) -> dict:
        """focus | minimize | maximize | restore | show | show_noactivate | hide | close | move | resize |
        move_resize | topmost | not_topmost. move/resize take screen pixels (x, y, width, height)."""
        return desk.window_action(window, action, x, y, width, height)

    # -- system ----------------------------------------------------------------------------
    @tool()
    def clipboard_read() -> dict:
        """The clipboard's text (and the file paths when files were copied)."""
        import win32clipboard as cb
        out: dict[str, Any] = {'text': None}
        cb.OpenClipboard()
        try:
            if cb.IsClipboardFormatAvailable(cb.CF_UNICODETEXT):
                out['text'] = cb.GetClipboardData(cb.CF_UNICODETEXT)
            if cb.IsClipboardFormatAvailable(cb.CF_HDROP):
                out['files'] = list(cb.GetClipboardData(cb.CF_HDROP))
        finally:
            cb.CloseClipboard()
        return out

    @tool()
    def clipboard_write(text: str) -> dict:
        """Put text on the clipboard. With key("ctrl+v") it enters a block of text at the cursor in one step,
        where set_value/set_text cannot reach the field or the text must not replace the rest."""
        import win32clipboard as cb
        cb.OpenClipboard()
        try:
            cb.EmptyClipboard()
            cb.SetClipboardData(cb.CF_UNICODETEXT, text)
        finally:
            cb.CloseClipboard()
        return {'ok': True, 'chars': len(text)}

    @tool()
    async def run_command(command: str, shell: str = 'powershell', cwd: str | None = None,
                          timeout: float = 120, admin: bool = False) -> dict:
        """Run a command and return its output. shell: powershell | pwsh | cmd | none (command is an
        executable path with arguments). It runs with this server's privileges: the user's own, unless they
        chose full admin rights in setup (get_status reports `admin_mode`). admin=True runs it as
        administrator as that choice allows: off refuses; prompt shows the user a UAC prompt for this one
        command (they may decline: `declined` in the result); full runs it without asking. Ask for admin only
        when the command needs it."""
        from . import win32
        if admin and not win32.is_admin():
            from . import admin as admin_rights
            return await asyncio.to_thread(admin_rights.run_command, command, shell, cwd, timeout)
        return await _run_command(command, shell, cwd, timeout)

    @tool()
    def launch(target: str, arguments: str = '', cwd: str | None = None, elevated: bool = False,
               show: str = 'normal') -> dict:
        """Open an app, file, folder or URL like the Run dialog. elevated=True starts it as administrator as
        the user's admin choice allows: off refuses, prompt shows a UAC prompt, full needs none. show: normal | minimized | maximized | hidden. Returns the windows
        that appear within a few seconds for follow-up actions."""
        return _launch(desk, target, arguments, cwd, elevated, show)

    @tool()
    def list_processes(query: str | None = None, limit: int = 200) -> dict:
        """Running processes (pid, name, exe, user, memory MB), filtered by name/exe substring."""
        return {'processes': _processes(query, limit)}

    @tool()
    def kill_process(pid: int, tree: bool = False) -> dict:
        """Terminate a process (and its children with tree=True). Elevated processes need an elevated server."""
        import psutil
        p = psutil.Process(pid)
        victims = (p.children(recursive=True) if tree else []) + [p]
        for v in victims:
            try:
                v.terminate()
            except psutil.NoSuchProcess:
                pass
        gone, alive = psutil.wait_procs(victims, timeout=3)
        for v in alive:
            v.kill()
        return {'terminated': [v.pid for v in victims]}

    @tool()
    def playwright_env() -> dict:
        """Playwright scripts against ok-use's own persistent browser (the way for web tasks that do not need
        the user's own tabs or logins): the Python interpreter, installed browsers, running sessions and an
        example. Do not use it to attach to the user's own browser (restart + approval each time): work on that
        window with element_text / find_elements / element_action instead."""
        from . import browser
        return browser.playwright_env()

    @tool()
    async def wait(seconds: float = 1.0) -> dict:
        """Wait (up to 60 s), e.g. for an app to load before the next screenshot."""
        await asyncio.sleep(max(0.0, min(60.0, seconds)))
        return {'waited': seconds}

    @tool()
    async def batch(steps: list[dict], stop_on_error: bool = True) -> list:
        """Run several ok-use tools in ONE call, in order. Use it for every sequence you can predict: fill a
        form's fields and press Submit, press a run of calculator keys, click several targets, type then press
        a key. Each step is {"tool": "<tool name>", ...that tool's arguments}, e.g.
        [{"tool": "element_action", "element": "e5", "action": "set_value", "value": "Ada"},
         {"tool": "element_action", "element": "e9", "action": "invoke"},
         {"tool": "element_text", "element": "e12"}].
        A step may be {"tool": "wait", "seconds": 0.5}. Screenshots and zooms in the batch are returned at the
        end. Every separate tool call costs a model round trip that re-reads the whole conversation, so one
        batch of 10 steps is far cheaper and faster than 10 calls. Stops at the first failing step unless
        stop_on_error=False; the result says which steps ran."""
        results, images = [], []
        for i, step in enumerate(steps or []):
            step = dict(step)
            name = step.pop('tool', None) or step.pop('name', None)
            args = step.pop('args', None) or step
            fn = tools.get(name or '')
            if fn is None or name == 'batch':
                results.append({'step': i, 'tool': name, 'error': f'unknown tool {name!r}'})
                if stop_on_error:
                    break
                continue
            try:
                # the same argument validation and coercion as a direct call ("1234" -> 1234 for an int), and
                # sync tools on a worker thread as MCP runs them, so the event loop is not blocked
                meta = mcp._tool_manager.get_tool(name).fn_metadata
                out = await meta.call_fn(fn, asyncio.iscoroutinefunction(fn), meta.validate_arguments(args))
            except Exception as e:  # noqa: BLE001
                results.append({'step': i, 'tool': name, 'error': f'{type(e).__name__}: {e}'})
                if stop_on_error:
                    break
                continue
            if isinstance(out, list):  # screenshot / zoom: [Image, info json]
                images.extend(x for x in out if isinstance(x, Image))
                info = next((x for x in out if isinstance(x, str)), None)
                results.append({'step': i, 'tool': name, 'result': json.loads(info) if info else 'image'})
            else:
                results.append({'step': i, 'tool': name, 'result': out})
        summary = {'ran': len(results), 'of': len(steps or []), 'steps': results}
        return [*images, json.dumps(summary, ensure_ascii=False, default=str)]

    return mcp


async def _run_command(command: str, shell: str, cwd: str | None, timeout: float) -> dict:
    if shell in ('powershell', 'pwsh'):
        exe = 'powershell.exe' if shell == 'powershell' else 'pwsh.exe'
        args = [exe, '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-Command',
                '[Console]::OutputEncoding=[Text.Encoding]::UTF8; ' + command]
        proc = await asyncio.create_subprocess_exec(*args, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                                    stdin=subprocess.DEVNULL, creationflags=0x08000000)
    elif shell == 'cmd':
        proc = await asyncio.create_subprocess_shell(command, cwd=cwd, stdout=subprocess.PIPE,
                                                     stderr=subprocess.PIPE, stdin=subprocess.DEVNULL,
                                                     creationflags=0x08000000)
    elif shell == 'none':
        proc = await asyncio.create_subprocess_exec(*_split(command), cwd=cwd, stdout=subprocess.PIPE,
                                                    stderr=subprocess.PIPE, stdin=subprocess.DEVNULL,
                                                    creationflags=0x08000000)
    else:
        raise ValueError('shell must be powershell, pwsh, cmd or none')
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout)
    except asyncio.TimeoutError:
        import psutil
        try:
            for c in psutil.Process(proc.pid).children(recursive=True):
                c.kill()
        except psutil.Error:
            pass
        proc.kill()
        out, err = await proc.communicate()
        return {'exit_code': None, 'timed_out': True, 'stdout': _decode(out)[-20000:], 'stderr': _decode(err)[-5000:]}
    return {'exit_code': proc.returncode, 'stdout': _decode(out)[-20000:], 'stderr': _decode(err)[-5000:]}


def _split(command: str) -> list[str]:
    import ctypes
    argc = ctypes.c_int()
    fn = ctypes.windll.shell32.CommandLineToArgvW
    fn.restype = ctypes.POINTER(ctypes.c_wchar_p)
    argv = fn(command, ctypes.byref(argc))
    try:
        return [argv[i] for i in range(argc.value)]
    finally:
        ctypes.windll.kernel32.LocalFree(argv)


def _decode(data: bytes) -> str:
    for enc in ('utf-8', 'mbcs'):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode('utf-8', 'replace')


def _launch(desk, target: str, arguments: str, cwd: str | None, elevated: bool, show: str) -> dict:
    import time

    from . import win32
    shows = {'normal': 1, 'minimized': 7, 'maximized': 3, 'hidden': 0}
    if show not in shows:
        raise ValueError(f'show must be one of {list(shows)}')
    if elevated and not win32.is_admin():
        from . import admin
        admin.refuse_if_off('launch(elevated=True)')
    before = set(win32.enum_windows())
    win32.shell_execute(target, arguments, cwd, 'runas' if elevated and not win32.is_admin() else 'open',
                        shows[show])
    new: list[int] = []
    for _ in range(30):
        time.sleep(0.2)
        new = [h for h in win32.enum_windows() if h not in before and win32.window_text(h)]
        if new:
            time.sleep(0.3)
            new = [h for h in win32.enum_windows() if h not in before and win32.window_text(h)]
            break
    return {'launched': target, 'elevated': elevated or win32.is_admin(),
            'new_windows': [desk.describe(h) for h in new]}


def _processes(query: str | None, limit: int) -> list[dict]:
    import psutil
    q = (query or '').lower()
    out = []
    for p in psutil.process_iter(['pid', 'name', 'exe', 'username', 'memory_info']):
        i = p.info
        name, exe = i.get('name') or '', i.get('exe') or ''
        if q and q not in name.lower() and q not in exe.lower():
            continue
        mem = i.get('memory_info')
        out.append({'pid': i['pid'], 'name': name, 'exe': exe, 'user': i.get('username'),
                    'memory_mb': round(mem.rss / 2**20, 1) if mem else None})
        if len(out) >= limit:
            break
    return out


# -- transports / CLI -----------------------------------------------------------------------
def _state_path() -> Path:
    from . import settings
    return settings.PATH.parent / 'server.json'


def _token(cli_token: str | None) -> str:
    if cli_token:
        return cli_token
    if os.environ.get('OKUSE_TOKEN'):
        return os.environ['OKUSE_TOKEN']
    import secrets

    from . import settings
    cfg = settings.load()
    if not cfg.get('token'):
        cfg['token'] = secrets.token_urlsafe(32)
        settings.save(cfg)
    return cfg['token']


def _log(*parts):
    stream = sys.stderr or sys.stdout
    if stream:
        print(*parts, file=stream, flush=True)


class _Activity:
    """ASGI middleware that tracks in-flight requests and the time of the last one (for idle shutdown)."""

    def __init__(self, app):
        import time
        self.app, self.inflight, self.last = app, 0, time.monotonic()
        self.on_shutdown = None

    async def __call__(self, scope, receive, send):
        import time
        if scope['type'] != 'http':
            return await self.app(scope, receive, send)
        if scope.get('path') == '/shutdown' and scope.get('method') == 'POST' and self.on_shutdown:
            # `ok-use stop` (behind the bearer check): an upgrade must not replace files under a running server
            from starlette.responses import PlainTextResponse
            await PlainTextResponse('stopping')(scope, receive, send)
            self.on_shutdown()
            return
        self.inflight += 1
        try:
            await self.app(scope, receive, send)
        finally:
            self.inflight -= 1
            self.last = time.monotonic()


def serve_http(port: int, token: str, idle_timeout: float = 0):
    import time

    import uvicorn
    from mcp.server.transport_security import TransportSecuritySettings

    from .http import BearerAuth, bind
    from . import win32

    sock = bind(port)
    port = sock.getsockname()[1]
    mcp = build_server()
    import logging
    logging.getLogger('mcp').setLevel(logging.WARNING)  # stateless mode logs every request at INFO
    security = TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=[f'127.0.0.1:{port}', f'localhost:{port}'],
        allowed_origins=[f'http://127.0.0.1:{port}', f'http://localhost:{port}'])
    # Stateless: every request stands alone, so the stdio bridge survives a server restart.
    activity = _Activity(mcp.streamable_http_app(json_response=True, stateless_http=True,
                                                 transport_security=security))
    app = BearerAuth(activity, token)
    url = f'http://127.0.0.1:{port}/mcp'
    record = _state_path()
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text(json.dumps({'url': url, 'token': token, 'pid': os.getpid(), 'elevated': win32.is_admin()},
                                 indent=2), encoding='utf-8')
    _log(f'{NAME} MCP listening on {url} ({"elevated" if win32.is_admin() else "not elevated"}); '
         f'connection record: {record}' + (f'; exits after {idle_timeout:.0f}s idle' if idle_timeout else ''))
    server = uvicorn.Server(uvicorn.Config(app, host='127.0.0.1', port=port, log_level='warning',
                                           access_log=False, log_config=None))

    def stop():
        _log('stop requested, exiting')
        server.should_exit = True
    activity.on_shutdown = stop

    async def watch_idle():
        while not server.should_exit:
            await asyncio.sleep(min(30.0, idle_timeout / 4))
            if activity.inflight == 0 and time.monotonic() - activity.last > idle_timeout:
                _log(f'idle for {idle_timeout:.0f}s, exiting')
                server.should_exit = True

    async def main():
        watcher = asyncio.create_task(watch_idle()) if idle_timeout > 0 else None
        try:
            await server.serve(sockets=[sock])
        finally:
            if watcher:
                watcher.cancel()

    try:
        asyncio.run(main())
    finally:
        try:
            if json.loads(record.read_text(encoding='utf-8')).get('pid') == os.getpid():
                record.unlink()
        except (OSError, ValueError):
            pass


def client_config() -> dict:
    from .install import server_entry
    command, args = server_entry()
    return {'mcpServers': {NAME: {'command': command, 'args': args}}}


def _relaunch_elevated(argv: list[str]):
    from . import win32
    args = [a for a in argv if a != '--elevate']
    if '--http' not in args:
        args.append('--http')
    params = subprocess.list2cmdline(['-m', 'ok_use', *args])
    win32.shell_execute(sys.executable, params, str(Path.home()), 'runas', 1)
    _log(f'Started an elevated {NAME} server in a new console window. Its URL and token are written to '
         f'{_state_path()}.')


def _log_to_file():
    """pythonw (the scheduled task) has no console: send stdout/stderr to %APPDATA%\\ok-use\\server.log."""
    if sys.stderr is not None and sys.stdout is not None:
        return
    path = _state_path().with_name('server.log')
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() and path.stat().st_size > 1_000_000:
            path.replace(path.with_suffix('.log.1'))
        f = open(path, 'a', encoding='utf-8', buffering=1)
    except OSError:
        return
    sys.stderr = sys.stderr or f
    sys.stdout = sys.stdout or f


COMMANDS = ['serve', 'setup', 'uninstall', 'status', 'update', 'skill', 'config', 'stop', 'install-task',
            'uninstall-task']


def main(argv: list[str] | None = None) -> int:
    _log_to_file()
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ['browser']:
        from . import browser
        return browser.main(argv[1:])
    parser = argparse.ArgumentParser(prog='ok-use', description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('command', nargs='?', choices=COMMANDS, default='serve')
    parser.add_argument('--local', action='store_true',
                        help='stdio: serve in this process even when the elevated task is installed')
    parser.add_argument('--http', action='store_true', help='serve streamable HTTP instead of stdio')
    parser.add_argument('--port', type=int, default=DEFAULT_PORT, help=f'HTTP port (default {DEFAULT_PORT})')
    parser.add_argument('--token', help='bearer token (default: generated once and kept in the settings)')
    parser.add_argument('--elevate', action='store_true', help='relaunch as administrator (implies --http)')
    parser.add_argument('--idle-timeout', type=int, default=None,
                        help='HTTP: exit after this many idle seconds (0 = never; the task uses 1800)')
    parser.add_argument('--admin', choices=['off', 'prompt', 'full'],
                        help='setup: administrator rights. off: none (default); prompt: a UAC prompt for each '
                             'admin command; full: the elevated task, no prompts, any program running as you can '
                             'reach admin rights (default: ask when run interactively, else keep the previous '
                             'choice, first time off)')
    parser.add_argument('--no-admin', action='store_true', help=argparse.SUPPRESS)  # old spelling of --admin off
    parser.add_argument('--at-logon', action='store_true', help='setup: with --admin full, also start the elevated server at logon')
    parser.add_argument('--agent', action='append', choices=['claude', 'codex', 'antigravity'],
                        help='setup: configure only this agent (repeatable; default: every one found)')
    parser.add_argument('--keep-builtin', action='store_true',
                        help='setup: keep the built-in computer use (Claude Code tools, Codex plugins) enabled')
    parser.add_argument('--auto-update', choices=['fixes', 'off'],
                        help='setup/update: install bug-fix (patch) releases automatically, or not (default: ask '
                             'when run interactively, else off)')
    parser.add_argument('--auto-approve', choices=['yes', 'no'],
                        help='setup: let Claude Code and Codex run ok-use tools without asking each time (default: '
                             'ask when run interactively, else keep the previous choice, first time no)')
    parser.add_argument('--install', metavar='VERSION', nargs='?', const='patch',
                        help='update: install the latest patch now (or VERSION) once no agent uses ok-use')
    parser.add_argument('--user', help=argparse.SUPPRESS)
    parser.add_argument('--result', help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    idle = 1800 if args.idle_timeout is None else args.idle_timeout

    from . import install
    if args.command == 'setup':
        return install.setup(args.port, idle, 'off' if args.no_admin else args.admin, args.at_logon, args.agent, not args.keep_builtin,
                             args.auto_update, args.auto_approve)
    if args.command == 'update':
        return install.update_command(args.auto_update, args.install)
    if args.command == 'skill':
        print('\n'.join(install.install_skills()))
        return 0
    if args.command == 'stop':
        from .bridge import stop_all
        stopped, lines = stop_all()
        print('\n'.join(lines))
        return 0 if stopped else 1
    if args.command == 'uninstall':
        return install.uninstall()
    if args.command == 'status':
        return install.status()
    if args.command == 'config':
        print(json.dumps(client_config(), indent=2))
        return 0
    if args.command == 'install-task':
        return install.install_task(args.port, idle, args.user, args.at_logon, args.result)
    if args.command == 'uninstall-task':
        return install.uninstall_task(args.result)
    from . import win32
    if args.elevate and not win32.is_admin():
        _relaunch_elevated(argv)
        return 0
    if args.http or args.elevate:
        serve_http(args.port, _token(args.token), args.idle_timeout or 0)
    else:
        from .bridge import run_stdio
        run_stdio(local=args.local)
    return 0
