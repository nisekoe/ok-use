"""The ok-use agent skill: written by `ok-use setup` to ~/.claude/skills/ok-use/SKILL.md.

It teaches an agent to drive the Windows desktop with short Python scripts through ok_use.client, for the
multi-step work where one MCP call per action costs a model round trip each. The interpreter path is filled
in at install time.
"""
from __future__ import annotations

import re

NAME = 'ok-use'

TEMPLATE = r'''---
name: ok-use
description: Automate or inspect Windows desktop apps and windows (native apps, games, the user's own browser) by writing short Python scripts against ok-use, instead of one ok-use MCP call per action. Use for multi-step sequences (fill several fields then submit, read a dialog then click, repeat until a state appears), for reading app text without screenshots, and whenever a step must be checked right before the action that depends on it.
---

<!-- ok-use-skill: {version} | {python} -->

# ok-use desktop scripts

Run scripts with ok-use's Python (it has ok-use and its dependencies installed):

```
{python} script.py
```

Write the script to a scratch/temp folder, not into the user's project. Print what you need to see;
keep the output small (it is what enters your context).

For a fixed sequence with no logic between the steps (fill these fields then press Submit, press these
buttons, click these points), the MCP tool `batch` does it in one call without a script:
`batch(steps=[{{"tool": "element_action", "element": "e5", "action": "set_value", "value": "Ada"}}, ...])`.
Write a script when the steps depend on what you read in between.

## The API

```python
from ok_use.client import connect, ToolError

ok = connect()        # the elevated server if the user chose full admin rights, else in-process
```

Every ok-use MCP tool is a method with the same name and keyword arguments, returning the tool's JSON result
as a dict (a tool error raises `ToolError`). The ones you need most:

| Call | Returns |
| --- | --- |
| `ok.list_windows(query="notepad")` | `{{"windows": [{{hwnd, title, process, class, ...}}]}}` |
| `ok.inspect_window(window=...)` | `{{"kind": ..., "plan": [...]}}`: which approach fits this app |
| `ok.find_elements(window=..., name=..., role="button\|edit\|...", interactive_only=True, include_offscreen=True)` | `{{"elements": ['e12 button "Save" @[x, y, w, h] value="..." on ...']}}` |
| `ok.element_action(element="e12", action="invoke\|toggle\|select\|expand\|collapse\|set_value", value=...)` | the element's new state; background by default, unsupported controls raise an error |
| `ok.element_text(window=...)` or `(element="e12")` | `{{"text": ...}}`: page text, a field's value, a dialog's labels |
| `ok.screenshot(window=..., max_size=800, path="shot.png")` | info dict; the image is written to `path`: open it with your file-reading tool to look |
| `ok.click(x=, y=, window=, mode="background"\|"foreground")`, `ok.type_text(text=, window=, mode=)`, `ok.key(keys="ctrl+s", window=)`, `ok.scroll(...)`, `ok.drag(...)` | coordinate input, in the frame of the latest screenshot of that window |
| `ok.wait(seconds=1)`, `ok.launch(target=...)`, `ok.window_action(window=, action="close")` | |

`window` is an hwnd, a title substring, `"pid:1234"` or `"process:notepad.exe"`.
Element ids (`e12`) come from `find_elements`; look them up again after the UI changes. Look an element
up by `name=` (and `role=`): a list without a filter stops at `max_results` (40), and a helper that searches
it misses later elements.

- **Drop-down lists (combo boxes):** pick an item by its text on the combobox itself,
  `ok.element_action(element=<combobox>, action="select", value="Norway")`. Do not expand the list and
  hunt for the item.
- **"would bring its window to the front":** some elements (UWP/WinUI apps such as Calculator, some list
  items) have no background path, and `element_action` raises this `ToolError`. Do not automatically retry
  with `allow_focus_change=True`, `action="focus"`, or foreground keyboard input. When the user requests
  background operation, keep that constraint: try another background method or report the unsupported step.
  Only use `allow_focus_change=True` when foreground operation is acceptable to the user.
- **Background scroll:** for one wheel notch, `ok.scroll(window=h, mode="background", amount=1,
  region=[x, y, width, height])` samples exposed points inside that pane. Verify movement. For an
  already focused Chromium scroll container with a readable position, use `focused_element="e12"`
  instead of `region` for one checked Down or Up arrow. Omit x/y in both cases. Stop on an error
  after input. Avoid blind retries, clicks and focus changes.
- **Checking a result:** read it as text (`find_elements` values, `element_text` of the field or window)
  rather than a screenshot.

## Entering text

More than a few words (several lines, a path, a form value): set it in one step with
`ok.element_action(element=..., action="set_value", value=...)` or `ok.set_text(text=..., window=...)` (the
focused edit control), also when the task says "type". The setter verifies the resulting value and raises
if the provider ignores it; check the form before submitting. If neither reaches the field, or the text goes in at the cursor:
`ok.clipboard_write(text=...)` then `ok.key(keys="ctrl+v", window=...)`. Keep `type_text` for short input and
for apps that react to each keystroke.

## Choose the method per app

Call `inspect_window` once per new app and follow its `plan`:

- **Accessible apps** (Win32, WinForms, WPF, WinUI, Explorer, Office, Qt 6, Electron): `find_elements` +
  `element_action` + `element_text`. No coordinates, works on covered windows, costs far less than images.
- **Games and custom-drawn apps** (no accessibility tree): `screenshot` (small `max_size`), then
  `click`/`key`/`type_text`/`drag`; `mode="foreground"` when background input has no effect.
- **The user's own browser**: `element_text` / `find_elements` / `element_action` on its window. Never
  restart it or attach a debugger to it. For other web work use ok-use's own Playwright browser
  (`ok.playwright_env()` explains it).

## Patterns

Check right before acting, in the same script, so nothing can change in between:

```python
from ok_use.client import connect
import re, sys

ok = connect()
want = {{"Name": "ok-use", "Owner": "ok-oldking"}}
fields = {{}}
for line in ok.find_elements(window="Edge", role="edit", include_offscreen=True)["elements"]:
    for label in want:
        if f'"{{label}}' in line:
            fields[label] = line.split()[0]
for label, value in want.items():
    ok.element_action(element=fields[label], action="set_value", value=value)
current = {{l: re.search(r'value="([^"]*)"', ok.find_elements(window="Edge", name=l, role="edit",
           include_offscreen=True)["elements"][0]) for l in want}}
if any(m is None or m.group(1) != want[l] for l, m in current.items()):
    sys.exit(f"not submitted, values differ: {{current}}")
button = ok.find_elements(window="Edge", name="Submit", role="button", include_offscreen=True)["elements"][0]
print(ok.element_action(element=button.split()[0], action="invoke"))
```

Wait for a state instead of sleeping blindly:

```python
import time
for _ in range(20):
    if ok.find_elements(window="Setup", name="Finish", role="button")["elements"]:
        break
    time.sleep(0.5)
```

Look at a screen only when needed, small:

```python
info = ok.screenshot(window="Game", max_size=640, path="game.png")
print(info["image_size"])   # then open game.png to see it
```

## Rules

- Do not type passwords or other secrets, and do not submit forms the user did not ask for.
- A background-only request forbids automatic foreground fallbacks. Unsupported controls must produce
  a clear stop, not a focus/clipboard/foreground-key retry. Never focus a browser just to fill a field.
- Other agents may use the same desktop: keep foreground actions short.
'''


STAMP = re.compile(r'<!-- ok-use-skill: (\S+) \| (.+?) -->')


def render(python: str, version: str) -> str:
    return TEMPLATE.format(python=python, version=version)


def stamp(text: str) -> tuple[str, str] | None:
    """(version, python) recorded in an installed SKILL.md."""
    m = STAMP.search(text)
    return (m.group(1), m.group(2)) if m else None
