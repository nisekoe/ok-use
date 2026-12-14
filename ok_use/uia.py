"""Windows UI Automation: read and operate an app's accessibility tree.

The cheap path for apps that expose one (Win32, WinForms, WPF, WinUI/UWP, Explorer, Office, Qt 6, Chromium
and Electron apps, browsers): a filtered list of elements costs tens of tokens where a screenshot costs
1,500-2,500, works on covered windows, and actions need no coordinates. Games and custom-drawn apps expose
no tree; they need screenshots.

Reading is fully in the background, and so are actions: UI Automation's own action methods make Windows
activate the target window, so `act` uses paths that never touch the foreground (window messages for
classic Win32 controls, MSAA for everything else that exposes it, which includes Chromium pages) and uses
UI Automation patterns only when the caller allows a focus change.

All COM calls run on one dedicated thread (MCP tools run on varying worker threads). A call that does not
return in time (a button that opened a modal dialog blocks some providers) abandons that thread and starts
a new one, so later calls still work.
"""
from __future__ import annotations

import concurrent.futures
import itertools
import queue
import sys
import threading
import time
from collections import OrderedDict

from . import win32 as w

# Control types (UIA_*ControlTypeId) by the names agents pass as `role`.
ROLES = {
    'button': 50000, 'calendar': 50001, 'checkbox': 50002, 'combobox': 50003, 'edit': 50004,
    'hyperlink': 50005, 'link': 50005, 'image': 50006, 'listitem': 50007, 'list': 50008, 'menu': 50009,
    'menubar': 50010, 'menuitem': 50011, 'progressbar': 50012, 'radiobutton': 50013, 'scrollbar': 50014,
    'slider': 50015, 'spinner': 50016, 'statusbar': 50017, 'tab': 50018, 'tabitem': 50019, 'text': 50020,
    'toolbar': 50021, 'tooltip': 50022, 'tree': 50023, 'treeitem': 50024, 'custom': 50025, 'group': 50026,
    'thumb': 50027, 'datagrid': 50028, 'dataitem': 50029, 'document': 50030, 'splitbutton': 50031,
    'window': 50032, 'pane': 50033, 'header': 50034, 'headeritem': 50035, 'table': 50036, 'titlebar': 50037,
    'separator': 50038, 'semanticzoom': 50039, 'appbar': 50040,
}
ROLE_NAMES = {v: k for k, v in ROLES.items() if k != 'link'}
RANGE_ROLES = {'slider', 'progressbar', 'scrollbar', 'spinner'}
# find_elements with at most this many results may be showing only the title bar (system menu, minimize,
# maximize, close): then check for classic child controls that UIA missed (issue #6)
TITLEBAR_ONLY = 5
NATIVE_CLASSES = ('edit', 'button', 'static', 'combobox', 'listbox', 'syslistview32', 'systreeview32',
                  'richedit', 'msctls_', 'windowsforms')
INTERACTIVE = {50000, 50002, 50003, 50004, 50005, 50007, 50011, 50013, 50015, 50016, 50019, 50024, 50029,
               50031, 50030}

# Property ids
P_RECT, P_CONTROLTYPE, P_NAME, P_ENABLED, P_AUTOMATIONID, P_OFFSCREEN = 30001, 30003, 30005, 30010, 30011, 30022
P_FRAMEWORK, P_VALUE, P_VALUE_READONLY, P_EXPAND, P_SELECTED, P_TOGGLE = 30024, 30045, 30046, 30070, 30079, 30086
P_RANGE_VALUE, P_NATIVE_HWND, P_HAS_INVOKE = 30047, 30020, 30031
P_ARIA_PROPERTIES = 30102
# Is<Pattern>Available: state properties return defaults (toggle "indeterminate") on elements without the pattern
P_HAS_EXPAND, P_HAS_RANGE, P_HAS_SELITEM, P_HAS_TOGGLE, P_HAS_VALUE = 30028, 30033, 30036, 30041, 30043
CACHED = (P_RECT, P_CONTROLTYPE, P_NAME, P_ENABLED, P_AUTOMATIONID, P_VALUE, P_RANGE_VALUE, P_EXPAND, P_SELECTED,
          P_TOGGLE, P_HAS_EXPAND, P_HAS_RANGE, P_HAS_SELITEM, P_HAS_TOGGLE, P_HAS_VALUE)
# Pattern ids
PAT_INVOKE, PAT_VALUE, PAT_RANGE, PAT_EXPAND, PAT_SELITEM = 10000, 10002, 10003, 10005, 10010
PAT_TEXT, PAT_TOGGLE, PAT_SCROLLITEM, PAT_LEGACY = 10014, 10015, 10017, 10018
SCOPE_DESCENDANTS = 4
CALL_TIMEOUT = 15.0
ACTION_TIMEOUT = 6.0
CACHE_MAX = 3000

ACTIONS = ('invoke', 'toggle', 'select', 'expand', 'collapse', 'set_value', 'scroll_into_view', 'focus')


POPUP_MAX = 3  # owned popups searched along with a window
QT_COMBO_MAX_ROWS = 1000  # rows walked with the arrow keys before giving up


class UiaError(RuntimeError):
    pass


class NoBackgroundPath(UiaError):
    """A background path did not apply the action; with allow_focus_change the UI Automation fallback may."""


class _Worker:
    """One MTA thread that owns the COM calls."""

    def __init__(self):
        self.jobs: queue.Queue = queue.Queue()
        self.retired = False
        ready: concurrent.futures.Future = concurrent.futures.Future()
        threading.Thread(target=self._run, args=(ready,), daemon=True, name='ok-use-uia').start()
        self.mod, self.auto = ready.result(30)

    def _run(self, ready):
        try:
            import ctypes
            ctypes.windll.ole32.CoInitializeEx(None, 0)  # COINIT_MULTITHREADED
            if 'comtypes' not in sys.modules:
                sys.coinit_flags = 0  # comtypes initializes COM on import: keep this thread MTA
            import logging
            logging.getLogger('comtypes').setLevel(logging.WARNING)  # its cache messages are INFO
            import comtypes.client
            mod = comtypes.client.GetModule('UIAutomationCore.dll')
            auto = comtypes.client.CreateObject(mod.CUIAutomation, interface=mod.IUIAutomation)
            ready.set_result((mod, auto))
        except BaseException as e:  # noqa: BLE001
            ready.set_exception(e)
            return
        while not self.retired:
            fn, fut = self.jobs.get()
            if fut.set_running_or_notify_cancel():
                try:
                    fut.set_result(fn())
                except BaseException as e:  # noqa: BLE001
                    fut.set_exception(e)

    def call(self, fn, timeout: float):
        fut: concurrent.futures.Future = concurrent.futures.Future()
        self.jobs.put((fn, fut))
        return fut.result(timeout)


class Uia:
    def __init__(self, desktop):
        self.desk = desktop
        self.lock = threading.Lock()
        self.worker: _Worker | None = None
        self.cache: OrderedDict[str, tuple] = OrderedDict()  # id -> (element, top-level hwnd)
        self.ids = itertools.count(1)

    # -- plumbing ---------------------------------------------------------------------
    def _call(self, fn, timeout: float = CALL_TIMEOUT):
        with self.lock:
            if self.worker is None:
                self.worker = _Worker()
            worker = self.worker
        try:
            return worker.call(lambda: fn(worker.mod, worker.auto), timeout)
        except concurrent.futures.TimeoutError:
            with self.lock:
                worker.retired = True
                if self.worker is worker:
                    self.worker = None
            raise TimeoutError(f'UI Automation did not return within {timeout:.0f}s: the app is busy or showed a '
                               'modal dialog. Take a screenshot to see its state.') from None

    def _remember(self, el, hwnd: int) -> str:
        eid = f'e{next(self.ids)}'
        self.cache[eid] = (el, hwnd)
        while len(self.cache) > CACHE_MAX:
            self.cache.popitem(last=False)
        return eid

    def _element(self, eid: str):
        try:
            return self.cache[eid]
        except KeyError:
            raise UiaError(f'unknown element {eid!r}: ids come from find_elements and expire; '
                           'call find_elements again') from None

    @staticmethod
    def _value(v):
        return v if isinstance(v, (str, int, float, bool)) else None  # "not supported" comes back as an object

    def _line(self, eid: str, el, hwnd: int, cached: bool = True) -> str:
        g = (lambda p: self._value(el.GetCachedPropertyValue(p))) if cached else \
            (lambda p: self._value(el.GetCurrentPropertyValue(p)))
        role = ROLE_NAMES.get(g(P_CONTROLTYPE) or 0, 'element')
        name = (g(P_NAME) or '').strip().replace('\n', ' ')
        parts = [eid, role]
        if name:
            parts.append('"' + (name if len(name) <= 80 else name[:77] + '...') + '"')
        aid = g(P_AUTOMATIONID)
        if aid and not name:
            parts.append(f'id={aid}')
        rect = el.CachedBoundingRectangle if cached else el.CurrentBoundingRectangle
        if rect.right > rect.left and rect.bottom > rect.top:
            parts.append('@' + str(self.desk.screen_rect_to_frame(hwnd, rect.left, rect.top, rect.right, rect.bottom)))
        value = g(P_VALUE) if g(P_HAS_VALUE) else None
        number = g(P_RANGE_VALUE) if g(P_HAS_RANGE) else None
        # A slider's number is its value: Chromium's text value can stay at the initial value after the slider
        # moves (issue #4), so the number wins for slider-like roles and whenever there is no text.
        if number is not None and (role in RANGE_ROLES or not value):
            parts.append(f'value={number:g}')
        elif value:
            value = str(value).replace('\n', ' ')
            parts.append('value="' + (value if len(value) <= 60 else value[:57] + '...') + '"')
        toggle = g(P_TOGGLE) if g(P_HAS_TOGGLE) else None
        if toggle in (0, 1, 2):
            parts.append(('off', 'on', 'mixed')[toggle])
        if g(P_HAS_SELITEM) and g(P_SELECTED):
            parts.append('selected')
        expand = g(P_EXPAND) if g(P_HAS_EXPAND) else None
        if expand in (0, 1):  # 2 = partially expanded, 3 = leaf: not useful
            parts.append(('collapsed', 'expanded')[expand])
        if g(P_ENABLED) is False:
            parts.append('disabled')
        return ' '.join(parts)

    # -- find ---------------------------------------------------------------------------
    def find(self, window, name: str | None = None, role: str | None = None, automation_id: str | None = None,
             interactive_only: bool = False, within: str | None = None, max_results: int = 40,
             include_offscreen: bool = False) -> dict:
        if within:
            root_el, hwnd = self._element(within)
        else:
            hwnd = self.desk.resolve(window)
            if not hwnd:
                raise ValueError('find_elements needs a window (or `within` an element id)')
            root_el = None
        roles = []
        for r in (role or '').replace(',', '|').split('|'):
            r = r.strip().lower().replace(' ', '').replace('_', '')
            if r:
                if r not in ROLES:
                    raise ValueError(f'unknown role {r!r}; use one of: {", ".join(sorted(ROLES))}')
                roles.append(ROLES[r])
        max_results = max(1, min(500, int(max_results)))

        def run(mod, auto, root_hwnd=None):
            root = auto.ElementFromHandle(root_hwnd) if root_hwnd else root_el or auto.ElementFromHandle(hwnd)
            conds = []
            types = roles or (sorted(INTERACTIVE) if interactive_only else [])
            if types:
                c = auto.CreatePropertyCondition(P_CONTROLTYPE, types[0])
                for t in types[1:]:
                    c = auto.CreateOrCondition(c, auto.CreatePropertyCondition(P_CONTROLTYPE, t))
                conds.append(c)
            if automation_id:
                conds.append(auto.CreatePropertyCondition(P_AUTOMATIONID, automation_id))
            substring_in_python = False
            if name:
                try:  # PropertyConditionFlags_IgnoreCase | MatchSubstring (Windows 10 1809+)
                    conds.append(auto.CreatePropertyConditionEx(P_NAME, name, 3))
                except Exception:  # noqa: BLE001
                    substring_in_python = True
            if not include_offscreen:
                conds.append(auto.CreatePropertyCondition(P_OFFSCREEN, False))
            cond = None
            for c in conds:
                cond = c if cond is None else auto.CreateAndCondition(cond, c)
            if cond is None:
                cond = auto.CreateTrueCondition()
            req = auto.CreateCacheRequest()
            for p in CACHED:
                req.AddProperty(p)
            found = root.FindAllBuildCache(SCOPE_DESCENDANTS, cond, req)
            framework = self._value(root.CurrentFrameworkId) or ''
            out, total = [], found.Length if found else 0
            matched = 0
            for i in range(total):
                el = found.GetElement(i)
                ctype = self._value(el.CachedControlType) or 0
                ename = self._value(el.CachedName) or ''
                if substring_in_python and name.lower() not in ename.lower():
                    continue
                if not (types or automation_id or name) and not ename.strip() and ctype not in INTERACTIVE:
                    continue  # unnamed layout panes and groups: noise
                matched += 1
                if len(out) < max_results:
                    out.append((el, ctype))
            return framework, matched, out

        framework, matched, found = self._call(run)
        top = w.user32.GetAncestor(hwnd, 2) or hwnd
        lines = [self._line(self._remember(el, top), el, top) for el, _ in found]
        result = {'window': top, 'framework': framework, 'matched': matched, 'elements': lines}
        if matched > len(lines):
            result['truncated'] = f'showing {len(lines)} of {matched}; narrow with name/role or raise max_results'
        result['coordinates'] = self.desk.frame_note(top)
        popups = [] if within else w.owned_popups(top)[:POPUP_MAX]
        if popups:
            # Dialogs and prompts the window owns are separate windows: search them too, so a popup that
            # sits on top of the target (or blocks it) is never invisible to the caller.
            result['popups'] = []
            for p in popups:
                entry = w.popup_info(p)
                try:
                    _fw, p_matched, p_found = self._call(lambda mod, auto, p=p: run(mod, auto, p))
                    entry['elements'] = [self._line(self._remember(el, p), el, p) for el, _ in p_found]
                    if p_matched > len(p_found):
                        entry['truncated'] = f'showing {len(p_found)} of {p_matched}'
                except Exception as e:  # noqa: BLE001  (a popup closing mid-search)
                    entry['error'] = str(e)[:120]
                result['popups'].append(entry)
            blocker = w.modal_popup(top)
            result['popup_note'] = (
                (f'window {top} is blocked by modal popup {blocker}: act on that popup first. ' if blocker else
                 'popups are open on top of this window. ') +
                'Popup element ids work with element_action and element_text; their rects are in each popup\'s '
                'own frame (screenshot(window=<popup window>) before clicking by coordinates).')
        unfiltered = not (name or role or automation_id or within)
        native = self._native_controls(top) if unfiltered and matched <= TITLEBAR_ONLY else 0
        if native > matched:
            result['hint'] = (f'The accessibility tree shows little, but the window has {native} classic Win32 '
                              'controls: list_controls(window=...) lists them, and their handles work as `control` '
                              'with set_text, type_text and key. A posted message only proves delivery: read the '
                              'control or app state back to confirm the action took effect.')
        elif not lines and not popups and unfiltered:
            result['hint'] = ('This window exposes no accessibility elements (a game, a custom-drawn or '
                              'GPU-rendered app): use screenshot with click/key/type_text.')
        note = None if within else w.cloaked_note(top)
        if note:
            result['cloaked_note'] = note
        return result

    def _native_controls(self, hwnd: int) -> int:
        """How many visible standard Win32 controls (edit, button, list, ...) the window has as children."""
        try:
            children = w.enum_children(hwnd)[:300]
        except Exception:  # noqa: BLE001
            return 0
        return sum(1 for c in children if w.user32.IsWindowVisible(c)
                   and any(k in w.class_name(c).lower() for k in NATIVE_CLASSES))

    # -- act ----------------------------------------------------------------------------
    def scroll_key(self, window, element: str, direction: str, amount: int, mode: str) -> dict:
        """One background arrow on a focused Chromium scroll container. Never change focus or retry."""
        if direction not in ('up', 'down') or amount != 1 or mode not in ('auto', 'background'):
            raise ValueError('focused_element requires background mode, amount=1 and direction up or down')
        el, hwnd = self._element(element)
        if (self.desk.resolve(window) != hwnd or not w.class_name(hwnd).startswith('Chrome_WidgetWin')
                or not w.user32.IsWindowVisible(hwnd) or w.user32.IsIconic(hwnd) or w.cloak_state(hwnd) != 0):
            raise UiaError('focused_element needs its own visible, non-minimized Chromium window')

        def read(mod, auto):
            if (el.CurrentFrameworkId != 'Chrome' or el.CurrentIsOffscreen or not el.CurrentIsEnabled
                    or el.CurrentControlType not in (ROLES['group'], ROLES['document'])
                    or el.CurrentAriaRole not in ('region', 'group', 'document')
                    or not el.CurrentHasKeyboardFocus):
                raise UiaError('the scroll container itself must have keyboard focus')
            obj = el.GetCurrentPattern(10004)  # UIA_ScrollPatternId
            if not obj:
                raise UiaError('focused_element does not expose a scroll position')
            pat = obj.QueryInterface(mod.IUIAutomationScrollPattern)
            pos, view = pat.CurrentVerticalScrollPercent, pat.CurrentVerticalViewSize
            if not (0 <= pos <= 100 and 0 < view < 100):
                raise UiaError('no usable vertical scroll range')
            r = el.CurrentBoundingRectangle
            if r.right <= r.left or r.bottom <= r.top or not el.CurrentHasKeyboardFocus:
                raise UiaError('scroll target lost its bounds or focus')
            return pos, view, (r.left, r.top, r.right, r.bottom)

        # Only queries run on the UIA worker. A timed-out query must never deliver a late key.
        sign = 1 if direction == 'down' else -1
        before, view, box = self._call(read)
        time.sleep(0.1)
        if self._call(read) != (before, view, box):
            raise UiaError('focused_element is still moving; no key posted')
        if (sign > 0 and before >= 100) or (sign < 0 and before <= 0):
            raise UiaError('focused_element is at its boundary; no key posted')
        checked = time.monotonic()
        with self.desk.lock:
            if time.monotonic() - checked > 0.1:
                raise UiaError('focus check expired while waiting for the desktop; no key posted')
            target = w.focused_control(hwnd, strict=True)
            if not target or w.class_name(target) not in ('Chrome_WidgetWin_1', 'Chrome_RenderWidgetHostHWND'):
                raise UiaError('keyboard focus does not belong to the browser content; no key posted')
            out = self.desk.key(direction, window=hwnd, mode='background', control=target)
        out.update(key=direction, focused_element=element, before=before, verified=False)
        previous = before
        # Smooth scrolling can pause between updates. Wait for the last few samples to agree.
        steady = 0
        for i in range(12):
            time.sleep(0.1)
            try:
                pos, size, rect = self._call(read, timeout=1.0)
            except Exception:  # the key has already been posted
                break
            out['after'] = pos
            if (rect != box or size != view or w.focused_control(hwnd, strict=True) != target
                    or (pos - previous) * sign < 0):
                break
            steady = steady + 1 if pos == previous and pos != before else 0
            if i >= 3 and steady >= 2:
                out['verified'] = True
                return out
            previous = pos
        # Raise so batch(stop_on_error=True) cannot continue on an unconfirmed scroll.
        raise UiaError('key posted but scroll movement unconfirmed; inspect the pane before any further input')

    def act(self, element: str, action: str, value: str | float | None = None,
            allow_focus_change: bool = False) -> dict:
        """Operate an element without taking the foreground from the user.

        UI Automation's own action methods (Invoke, SetValue, ...) make Windows activate the target window,
        so they are only a fallback, used when allow_focus_change is True. The background paths:
        1. classic Win32 controls: window messages (BM_CLICK, WM_SETTEXT);
        2. anything with an MSAA object (Chromium pages, browsers, most frameworks): IAccessible
           accDoDefaultAction / put_accValue on the element, found by position and name.
        """
        action = (action or '').lower().replace(' ', '_')
        if action in ('click', 'press', 'activate'):
            action = 'invoke'
        if action not in ACTIONS:
            raise ValueError(f'action must be one of {", ".join(ACTIONS)}')
        if action == 'set_value' and value is None:
            raise ValueError('set_value needs `value`')
        el, hwnd = self._element(element)
        blocker = w.modal_popup(hwnd) if action not in ('focus', 'scroll_into_view') else 0
        if blocker:
            # Window messages and MSAA reach a disabled window too, which would bypass the app's dialog.
            raise UiaError(f'window {hwnd} is blocked by modal popup {blocker} ({w.window_text(blocker)!r}): '
                           f'answer it first, e.g. find_elements(window={blocker}), then act on this window')
        if action == 'select' and value is not None and \
                self._call(lambda mod, auto: el.CurrentControlType) != ROLES['combobox']:
            raise UiaError('select(value=...) requires a combobox; select the option element directly')
        if action == 'invoke' and self._call(lambda mod, auto: self._select_only(el)):
            # Calculator's mode menu: "invoke" on these items reported success and changed nothing, and
            # agents spent several calls finding that "select" works.
            action = 'select'
        before = w.foreground_window()
        used, restored = None, False
        try:
            if action != 'focus':
                # When this process owns the foreground (a script whose own window is in front, or the
                # caller's foreground rights), Windows lets the provider take the foreground: Chromium
                # activated its window when an element in a never-focused page took focus. Lock it for
                # the duration; the call fails harmlessly when this process has no such rights.
                locked = bool(w.user32.LockSetForegroundWindow(1))  # LSFW_LOCK
                try:
                    used = self._call(lambda mod, auto: self._background(mod, el, hwnd, action, value),
                                      ACTION_TIMEOUT)
                    if used:
                        time.sleep(0.15)  # posted and MSAA actions are asynchronous: keep the lock meanwhile
                except NoBackgroundPath:
                    if not allow_focus_change:
                        raise
                    used = None  # explicitly permitted: let UI Automation try
                finally:
                    if locked:
                        w.user32.LockSetForegroundWindow(2)  # LSFW_UNLOCK
            if used is None:
                if not allow_focus_change:
                    raise UiaError(f'{action} on {element} would bring its window to the front: '
                                   'no verified background path. Use a different background action or stop; '
                                   'do not automatically retry with allow_focus_change=True.')
                if action == 'select' and value is not None:
                    raise UiaError('this control has no background selection path for the requested value; '
                                   'find the exact option and select that element instead')
                used = self._call(lambda mod, auto: self._uia_pattern(mod, el, action, value), ACTION_TIMEOUT)
                time.sleep(0.15)
        except Exception as e:
            if 'ELEMENTNOTAVAILABLE' in str(e).upper() or '-2147220991' in str(e):
                raise UiaError(f'{element} is gone (the UI changed); call find_elements again') from e
            raise
        finally:
            if action != 'focus':
                restored = self._restore(before, hwnd)
        if restored and not allow_focus_change:
            raise UiaError(f'{action} on {element} may already have taken effect, but the accessibility provider '
                           'unexpectedly activated its window (the previous window was restored). Check the '
                           'element state before doing anything else; do not repeat the action or retry it '
                           'in the foreground.')
        try:
            state = self._call(lambda mod, auto: self._line(element, el, hwnd, cached=False))
        except Exception:  # noqa: BLE001  (the element may be gone after a click that changed the UI)
            state = None
        out = {'ok': True, 'action': action, 'via': used, 'element': state}
        if restored:
            out['foreground_restored'] = True
        if w.foreground_window() != before and not restored and action != 'focus':
            out['note'] = 'the foreground window changed during the action'
        popups = w.owned_popups(hwnd)
        if popups:  # the action opened a dialog, or one was already open on top of the window
            out['popups'] = [w.popup_info(p) for p in popups[:POPUP_MAX]]
        return out

    # Win32 control classes driven with messages (no activation)
    _BUTTON_CLASSES = ('button',)
    _EDIT_CLASSES = ('edit', 'richedit20w', 'richedit50w', 'richedit20a', 'richeditd2dpt')  # last: Win11 Notepad

    @staticmethod
    def _base_class(cls: str) -> str:
        """The Win32 class a control is built on: WinForms names them 'WindowsForms10.EDIT.app.0.<hash>',
        which matched none of the classes below, so WinForms text boxes and buttons had no background path."""
        cls = cls.lower()
        if cls.startswith('windowsforms10.'):
            return cls.split('.')[1]
        return cls

    def _only_edit_child(self, hwnd: int) -> int | None:
        """The single edit-class window directly inside `hwnd`, if there is exactly one."""
        import ctypes
        import ctypes.wintypes as wt
        found = []

        @ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
        def cb(h, _):
            if (w.user32.GetParent(h) or 0) == hwnd and self._base_class(w.class_name(h)) in self._EDIT_CLASSES:
                found.append(int(h))
            return True
        w.user32.EnumChildWindows(hwnd, cb, 0)
        return found[0] if len(found) == 1 else None

    def _select_only(self, el) -> bool:
        """A list/tab/tree item that can be selected but has no Invoke pattern: selecting is its click.
        Items with Invoke (Explorer's files: invoke opens) keep invoke."""
        try:
            if el.CurrentControlType not in (ROLES['listitem'], ROLES['tabitem'], ROLES['treeitem']):
                return False
            return bool(el.GetCurrentPropertyValue(P_HAS_SELITEM)) and \
                not bool(el.GetCurrentPropertyValue(P_HAS_INVOKE))
        except Exception:  # noqa: BLE001
            return False

    def _background(self, mod, el, top: int, action: str, value):
        """Try the paths that never activate the window; return how it was done, or None."""
        if el.GetCurrentPropertyValue(P_ENABLED) is False:
            raise UiaError('this element is disabled')
        if action == 'set_value' and el.GetCurrentPropertyValue(P_VALUE_READONLY) is True:
            raise UiaError('this field is read-only')
        own = self._value(el.CurrentNativeWindowHandle) or 0
        if own:
            cls = self._base_class(w.class_name(own))
            if cls in self._BUTTON_CLASSES and action in ('invoke', 'toggle', 'select'):
                w.post(own, 0x00F5)  # BM_CLICK: buttons, check boxes, radio buttons
                return 'BM_CLICK'
            if w.is_combo(own) and action in ('set_value', 'select') and value is not None:
                edit = w.combo_edit(own) if action == 'set_value' else None
                try:
                    # an editable combo takes the text exactly: a prefix match picked another item ('report'
                    # chose the history entry 'report-final.txt' and Save overwrote it)
                    return self._combo_select(own, str(value), prefix=not edit)
                except UiaError:
                    if not edit:  # a drop-down list: only its items can be chosen
                        raise
                    w.set_edit_text(edit, str(value))  # an editable combo takes any text, as typed
                    self._wait_value(lambda: w.control_text(edit, self._readback_limit(value)), str(value))
                    return 'WM_SETTEXT + CBN_EDITCHANGE'
            if action == 'set_value':
                target = own if cls in self._EDIT_CLASSES else self._only_edit_child(own)
                if target:  # a spin box (WinForms NumericUpDown) is a container around one edit box
                    w.set_edit_text(target, str(value))
                    self._wait_value(lambda: w.control_text(target, self._readback_limit(value)), str(value))
                    return 'WM_SETTEXT'
        if action == 'select' and value is None and not own and el.CurrentFrameworkId == 'Qt':
            # An item of an open Qt combo list: selecting it only highlights it, and its default action
            # ("Double Click") changes nothing. Pick it on its combo box instead.
            combo = self._qt_combo_of(el)
            if combo is not None:
                found = self._msaa_object(combo, top)
                if found:
                    return self._qt_combo(combo, *found, self._value(el.CurrentName) or '', top)
        if action == 'select' and value is None and not own:
            listbox = self._listbox_under(el, top)
            if listbox:
                how = self._listbox_select(listbox, self._value(el.CurrentName) or '')
                if how:
                    return how
        if action not in ('invoke', 'toggle', 'select', 'expand', 'collapse', 'set_value'):
            return None
        found = self._msaa_object(el, top)
        if not found:
            return None
        acc, child = found
        if el.CurrentFrameworkId == 'Chrome' and el.CurrentControlType == ROLES['combobox'] and \
                action in ('invoke', 'expand') and el.GetCurrentPropertyValue(P_EXPAND) != 1:
            # The native select popup can activate an otherwise covered browser. select(value=...)
            # has a closed-list path; opening a popup belongs in the explicit foreground fallback.
            return None
        if action == 'set_value':
            # The raw __com__ setter returns an HRESULT without raising on failure. Use the checked
            # indexed property and wait for Chromium's asynchronous renderer update before claiming success.
            acc.accValue[child] = str(value)
            self._wait_value(lambda: acc.accValue(child), str(value))
            return 'MSAA put_accValue'
        if action == 'select':
            if value is not None:
                if el.CurrentControlType != ROLES['combobox']:
                    raise UiaError('select(value=...) requires a combobox; select the option element directly')
                return self._msaa_combo(el, acc, child, str(value), top)
            if el.GetCurrentPropertyValue(P_HAS_SELITEM) and el.GetCurrentPropertyValue(P_SELECTED):
                return 'already selected'
            if not el.GetCurrentPropertyValue(P_HAS_SELITEM):
                raise NoBackgroundPath('this element exposes no selection state; cannot verify selection')
            if el.CurrentFrameworkId == 'Chrome':
                # Chromium accSelect(TAKESELECTION | TAKEFOCUS) only focuses the item. Its default
                # action actually selects tabs/options, without UIA's automatic window activation.
                acc.accDoDefaultAction(child)
                how = 'MSAA accDoDefaultAction'
            else:
                acc.accSelect(0x2, child)  # TAKESELECTION only; never request global focus
                how = 'MSAA accSelect'
            self._wait_value(lambda: bool(el.GetCurrentPropertyValue(P_SELECTED)), True)
            return how
        if action in ('expand', 'collapse'):
            expected = 1 if action == 'expand' else 0
            if not el.GetCurrentPropertyValue(P_HAS_EXPAND):
                return None
            if el.GetCurrentPropertyValue(P_EXPAND) == expected:
                return 'already ' + action + 'd'
            acc.accDoDefaultAction(child)
            self._wait_value(lambda: el.GetCurrentPropertyValue(P_EXPAND), expected)
            if expected:
                self._lower_qt_popups(el, top)
            return 'MSAA accDoDefaultAction'
        acc.accDoDefaultAction(child)
        if el.CurrentControlType == ROLES['combobox'] and el.GetCurrentPropertyValue(P_HAS_EXPAND):
            self._lower_qt_popups(el, top)  # invoking a combo box opens its list
        return 'MSAA accDoDefaultAction'

    @staticmethod
    def _lower_qt_popups(el, top: int, timeout: float = 0.5):
        """A Qt list opened in a covered window must not stay above the user's app. Qt shows it after the
        MSAA action returns, so wait for it briefly."""
        if el.CurrentFrameworkId != 'Qt':
            return
        deadline = time.monotonic() + timeout
        while True:
            popups = w.qt_popups(top)
            if popups or time.monotonic() >= deadline:
                break
            time.sleep(0.02)
        for popup in popups:
            w.keep_behind_foreground(popup, top)

    def _qt_combo_of(self, el):
        """The combo box whose open list contains this list item, or None."""
        if el.CurrentControlType != ROLES['listitem']:
            return None
        walker = self.worker.auto.ControlViewWalker
        node = el
        for _ in range(4):
            node = walker.GetParentElement(node)
            if not node:
                return None
            if node.CurrentControlType == ROLES['combobox']:
                return node
        return None

    def _qt_combo(self, el, acc, child, text: str, top: int) -> str:
        """Pick a Qt combo box item in the background, as a keyboard user does: open the list, move the
        current row with arrow keys and commit it with Enter. Qt ignores put_accValue on a combo box, and
        selecting an item element only highlights it: the combo box kept its value."""
        if acc.accValue(child) == text:
            return 'already selected'
        opened = el.GetCurrentPropertyValue(P_EXPAND) != 1
        if opened:
            acc.accDoDefaultAction(child)  # "Press": opens the list without activating the window
            self._wait_value(lambda: el.GetCurrentPropertyValue(P_EXPAND), 1,
                             error='the combo box list did not open')
            self._lower_qt_popups(el, top)
        popup = 0
        try:
            cond = self.worker.auto.CreatePropertyCondition(P_CONTROLTYPE, ROLES['listitem'])

            def items():  # Qt exposes only the rows in view: read them again after every move
                found = el.FindAll(SCOPE_DESCENDANTS, cond)
                return [found.GetElement(i) for i in range(found.Length if found else 0)]

            def names():
                return [self._value(item.CurrentName) or '' for item in items()]

            def current():  # the highlighted row, (name, top edge): its top changes when rows repeat a name
                for item in items():
                    if item.GetCurrentPropertyValue(P_SELECTED):
                        return self._value(item.CurrentName) or '', item.CurrentBoundingRectangle.top
                return None

            visible = names()
            if visible.count(text) > 1:
                raise UiaError(f'this combo box has {visible.count(text)} items named {text!r}; '
                               'pick by position with the keyboard instead')
            for item in items():
                if (self._value(item.CurrentName) or '') == text and \
                        item.GetCurrentPropertyValue(P_ENABLED) is False:
                    raise UiaError(f'the item {text!r} is disabled')
            popups = w.qt_popups(top)
            if len(popups) != 1:
                raise NoBackgroundPath(f'expected one open Qt list window, found {len(popups)}')
            popup = popups[0]

            def press(vk):
                w.post(popup, w.WM_KEYDOWN, vk, w.key_lparam(vk, False))
                w.post(popup, w.WM_KEYUP, vk, w.key_lparam(vk, True))

            # The highlight can differ from the row Enter commits (selecting an item element only moves the
            # highlight). Home moves both to the first row; each Down then moves both to the next one.
            before = current()
            press(0x24)  # VK_HOME
            try:
                self._wait_value(lambda: current() != before, True, timeout=0.4)
            except NoBackgroundPath:
                pass  # it was already on the first row
            for _ in range(QT_COMBO_MAX_ROWS):
                row = current()
                if row is not None and row[0] == text:
                    break
                press(0x28)  # VK_DOWN
                try:
                    self._wait_value(lambda: current() != row, True)
                except NoBackgroundPath:
                    raise UiaError(f'the combo box has no enabled item {text!r}; items in view: '
                                   f'{visible[:30]}') from None
            else:
                raise NoBackgroundPath(f'did not reach {text!r} within {QT_COMBO_MAX_ROWS} items')
            press(0x0D)  # VK_RETURN commits the current row and closes the list
            self._wait_value(lambda: acc.accValue(child), text)
        except BaseException:
            if opened and popup and w.is_window(popup) and w.user32.IsWindowVisible(popup):
                w.post(popup, w.WM_KEYDOWN, 0x1B, w.key_lparam(0x1B, False))  # Esc: close the list unchanged
                w.post(popup, w.WM_KEYUP, 0x1B, w.key_lparam(0x1B, True))
            raise
        return 'Qt combo list keys'

    @staticmethod
    def _readback_limit(value) -> int:
        """Rich edits return each LF as CRLF, so a read capped at the sent length cuts the text short."""
        return 2 * len(str(value)) + 16

    @staticmethod
    def _wait_value(read, expected, timeout: float = 0.8,
                    error: str = 'the accessibility action did not apply the requested value/state; '
                                 'no foreground typing was attempted'):
        """Accessibility actions can return S_OK before applying the change, or do nothing at all."""
        def normalized(value):
            return value.replace('\r\n', '\n') if isinstance(value, str) else value
        deadline = time.monotonic() + timeout
        while True:
            if normalized(read()) == normalized(expected):
                return
            if time.monotonic() >= deadline:
                raise NoBackgroundPath(error)
            time.sleep(0.04)

    @staticmethod
    def _msaa_children(root):
        """Bounded descendants, including Chromium's native select popup outside the combo's rectangle."""
        import ctypes
        import comtypes.client
        from comtypes.automation import VARIANT
        iface = comtypes.client.GetModule('oleacc.dll').IAccessible
        pending, seen = [(root, 0)], 0
        while pending and seen < 256:
            node, depth = pending.pop(0)
            n = min(int(node.accChildCount), 512)
            if not n:
                continue
            arr, got = (VARIANT * n)(), ctypes.c_long()
            ctypes.oledll.oleacc.AccessibleChildren(node, 0, n, arr, ctypes.byref(got))
            for i in range(got.value):
                obj = arr[i].value
                if obj is None:
                    continue
                acc, child = (node, obj) if isinstance(obj, int) else (obj.QueryInterface(iface), 0)
                seen += 1
                yield acc, child
                if child == 0 and depth < 8:
                    pending.append((acc, depth + 1))

    @staticmethod
    def _has_focus(el, acc, child) -> bool:
        try:
            if el.CurrentHasKeyboardFocus:
                return True
        except Exception:  # noqa: BLE001
            pass
        try:
            return bool(int(acc.accState(child)) & 0x4)  # STATE_SYSTEM_FOCUSED
        except Exception:  # noqa: BLE001
            return False

    def _msaa_combo(self, el, acc, child, text, top):
        if el.CurrentFrameworkId == 'Qt':
            return self._qt_combo(el, acc, child, text, top)
        if el.CurrentFrameworkId != 'Chrome':
            # WPF and others: closed items are not in the tree and their MSAA combo has no value
            # (accValue raised "Member not found").
            raise NoBackgroundPath('this combo box has no verified background selection path')
        if acc.accValue(child) == text:
            return 'already selected'
        options = [(a, c) for a, c in self._msaa_children(acc) if a.accRole(c) in (12, 34)]
        matches = [(a, c) for a, c in options if a.accName(c) == text]
        if len(matches) > 1 or (options and not matches):
            raise UiaError(f'expected one option {text!r} inside this combo box, found {len(matches)}; '
                           'find the exact option explicitly instead')
        if matches:
            item, cid = matches[0]
            item.accDoDefaultAction(cid)
            how = 'MSAA combo option'
        else:
            # Opening Chromium's native popup can activate the OS window. Use its closed-list
            # typeahead instead. Editable ARIA autocomplete fields need an actual option action:
            # their search text alone would falsely look like a selected value.
            aria = str(self._value(el.GetCurrentPropertyValue(P_ARIA_PROPERTIES)) or '').lower()
            if any('autocomplete=' + kind in aria for kind in ('list', 'both', 'inline')) or \
                    any(a.accRole(c) == 42 for a, c in self._msaa_children(acc)):
                raise UiaError('select the exact autocomplete option; typing search text is not a selection')
            before = w.foreground_window()
            acc.accSelect(0x1, child)  # local DOM focus, not UIA SetFocus
            if w.foreground_window() == top and before != top:
                raise UiaError('this provider activated its window while focusing the combo box')
            # Background typing goes to whatever has focus in the page: never type unless it is this combo.
            self._wait_value(lambda: self._has_focus(el, acc, child), True,
                             error='could not focus the combo box in the background; nothing was typed')
            time.sleep(1.1)  # let a previous native typeahead session expire
            self.desk.type_text(text, window=top, mode='background')
            how = 'MSAA combo typeahead'
        self._wait_value(lambda: acc.accValue(child), text)
        return how

    def _listbox_under(self, el, top: int) -> int:
        """The classic list box (Win32, WinForms ListBox) a list item belongs to: its items have no window and
        no background MSAA path, but the list box takes selection messages."""
        if el.CurrentControlType != ROLES['listitem']:
            return 0
        rect = el.CurrentBoundingRectangle
        if rect.right <= rect.left or rect.bottom <= rect.top:
            return 0
        cx, cy = (rect.left + rect.right) // 2, (rect.top + rect.bottom) // 2
        # Match window rectangles (the same physical screen pixels as UIA's) rather than hit-testing client
        # points, which need DPI conversion for DPI-unaware apps such as WinForms.
        for hwnd in w.enum_children(top):
            if self._base_class(w.class_name(hwnd)) == 'listbox' and w.user32.IsWindowVisible(hwnd):
                x, y, cw, ch = w.window_rect(hwnd)
                if x <= cx < x + cw and y <= cy < y + ch:
                    return hwnd
        return 0

    @staticmethod
    def _listbox_select(listbox: int, text: str) -> str | None:
        """Select a list box item by its exact text with LB_SETCURSEL/LB_SETSEL and send the LBN_SELCHANGE a
        click sends (only list boxes with LBS_NOTIFY send it). None when the text is not an item (owner-drawn
        lists without strings)."""
        import ctypes
        buf = ctypes.create_unicode_buffer(text)
        err = ctypes.c_size_t(-1).value  # LB_ERR as an unsigned LRESULT
        idx = w.send(listbox, 0x01A2, err, ctypes.addressof(buf))  # LB_FINDSTRINGEXACT from the start
        if idx == err:
            return None
        style = w.user32.GetWindowLongW(listbox, -16)  # GWL_STYLE
        if w.send(listbox, 0x0187, idx):  # LB_GETSEL
            return 'already selected'
        if style & (0x0008 | 0x0800):  # LBS_MULTIPLESEL | LBS_EXTENDEDSEL
            w.send(listbox, 0x0185, 1, idx)  # LB_SETSEL
        else:
            w.send(listbox, 0x0186, idx)  # LB_SETCURSEL
        if style & 0x0001:  # LBS_NOTIFY
            parent = w.user32.GetParent(listbox)
            if parent:
                cid = w.user32.GetDlgCtrlID(listbox) & 0xFFFF
                w.send(parent, 0x0111, (1 << 16) | cid, listbox)  # WM_COMMAND, LBN_SELCHANGE
        if not w.send(listbox, 0x0187, idx):
            raise NoBackgroundPath('the list box did not select the item')
        return 'LB_SETCURSEL'

    @staticmethod
    def _combo_select(combo: int, text: str, prefix: bool = True) -> str:
        """Pick a combo box item by its text with messages: no dropdown, no focus, and the app gets the same
        CBN_SELCHANGE a user's pick sends (classic Win32 and WinForms ComboBox, DropDownList included).
        Agents otherwise expand the list and hunt for the item element, which took several attempts."""
        import ctypes
        buf = ctypes.create_unicode_buffer(text)
        err = ctypes.c_size_t(-1).value  # CB_ERR as an unsigned LRESULT
        idx = w.send(combo, 0x0158, err, ctypes.addressof(buf))  # CB_FINDSTRINGEXACT from the start
        if idx == err and prefix:
            idx = w.send(combo, 0x014C, err, ctypes.addressof(buf))  # CB_FINDSTRING: prefix match
        if idx == err:
            n = w.send(combo, 0x0146)  # CB_GETCOUNT
            raise UiaError(f'the combo box has no item {text!r} ({n} items); read them with find_elements '
                           'after expanding it, or element_text')
        w.send(combo, 0x014E, idx)  # CB_SETCURSEL (sends no notification by itself)
        parent = w.user32.GetParent(combo)
        if parent:
            cid = w.user32.GetDlgCtrlID(combo) & 0xFFFF
            w.send(parent, 0x0111, (1 << 16) | cid, combo)  # WM_COMMAND, CBN_SELCHANGE
        return 'CB_SETCURSEL'

    def _msaa_object(self, el, top: int):
        """The element's MSAA object, found from the window under it by matching position and name."""
        import ctypes

        import comtypes.client
        from comtypes.automation import VARIANT
        rect = el.CurrentBoundingRectangle
        if rect.right <= rect.left or rect.bottom <= rect.top:
            return None
        target = (rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top)
        name = self._value(el.CurrentName) or ''
        cx, cy = (rect.left + rect.right) // 2, (rect.top + rect.bottom) // 2
        IAcc = comtypes.client.GetModule('oleacc.dll').IAccessible
        hwnds = []
        cl, ct, _cw, _ch = w.client_rect(top)
        f = w.window_dpi_factor(top)
        child_hwnd, _x, _y = w.deepest_child(top, round((cx - cl) * f), round((cy - ct) * f))
        for h in (child_hwnd, top):
            if h and h not in hwnds:
                hwnds.append(h)

        def close(loc):
            return all(abs(a - b) <= 2 for a, b in zip(loc, target))

        # First descend only toward the element; then, for elements outside their containers' boxes
        # (position: fixed headers, such as Baidu's search box once a query is typed), search everything.
        for prune, h in [(True, h) for h in hwnds] + [(False, h) for h in hwnds]:
            root = ctypes.POINTER(IAcc)()
            try:
                ctypes.oledll.oleacc.AccessibleObjectFromWindow(h, 0xFFFFFFFC, ctypes.byref(IAcc._iid_),
                                                                ctypes.byref(root))  # OBJID_CLIENT
            except OSError:
                continue
            queue, seen = [root], 0
            while queue and seen < 4000:
                node = queue.pop(0)
                seen += 1
                try:
                    n = node.accChildCount
                except Exception:  # noqa: BLE001
                    continue
                if not n:
                    continue
                arr = (VARIANT * n)()
                got = ctypes.c_long()
                try:
                    ctypes.oledll.oleacc.AccessibleChildren(node, 0, n, arr, ctypes.byref(got))
                except OSError:
                    continue
                for i in range(got.value):
                    v = arr[i].value
                    if v is None:
                        continue
                    if isinstance(v, int):  # a simple child: addressed through its parent
                        obj, cid = node, v
                    else:
                        try:
                            obj, cid = v.QueryInterface(IAcc), 0
                        except Exception:  # noqa: BLE001
                            continue
                    try:
                        loc = obj.accLocation(cid)
                    except Exception:  # noqa: BLE001
                        loc = None
                    if loc and close(loc):
                        try:
                            aname = obj.accName(cid) or ''
                        except Exception:  # noqa: BLE001
                            aname = ''
                        if not name or aname == name:
                            return obj, cid
                    contains = loc and loc[0] <= cx < loc[0] + loc[2] and loc[1] <= cy < loc[1] + loc[3]
                    if cid == 0 and (contains or not loc or not loc[2] or not prune):
                        queue.append(obj)
        return None

    def _uia_pattern(self, mod, el, action: str, value):
        def pattern(pid, iface):
            p = el.GetCurrentPattern(pid)
            return p.QueryInterface(iface) if p else None

        if action == 'invoke':
            for pid, iface, how in ((PAT_INVOKE, mod.IUIAutomationInvokePattern, 'Invoke'),
                                    (PAT_TOGGLE, mod.IUIAutomationTogglePattern, 'Toggle'),
                                    (PAT_SELITEM, mod.IUIAutomationSelectionItemPattern, 'Select'),
                                    (PAT_LEGACY, mod.IUIAutomationLegacyIAccessiblePattern, 'DoDefaultAction')):
                p = pattern(pid, iface)
                if p:
                    getattr(p, how)()
                    return f'UIA {how}'
            p = pattern(PAT_EXPAND, mod.IUIAutomationExpandCollapsePattern)
            if not p:
                raise UiaError('this element cannot be invoked; click it instead (screenshot + click)')
            (p.Collapse if p.CurrentExpandCollapseState == 1 else p.Expand)()
            return 'UIA ExpandCollapse'
        if action == 'toggle':
            self._need(pattern(PAT_TOGGLE, mod.IUIAutomationTogglePattern), 'toggled').Toggle()
        elif action == 'select':
            self._need(pattern(PAT_SELITEM, mod.IUIAutomationSelectionItemPattern), 'selected').Select()
        elif action in ('expand', 'collapse'):
            p = self._need(pattern(PAT_EXPAND, mod.IUIAutomationExpandCollapsePattern), 'expanded or collapsed')
            (p.Expand if action == 'expand' else p.Collapse)()
        elif action == 'set_value':
            p = pattern(PAT_VALUE, mod.IUIAutomationValuePattern)
            if p and not p.CurrentIsReadOnly:
                p.SetValue(str(value))
            else:
                self._need(pattern(PAT_RANGE, mod.IUIAutomationRangeValuePattern), 'given a value') \
                    .SetValue(float(value))
        elif action == 'scroll_into_view':
            self._need(pattern(PAT_SCROLLITEM, mod.IUIAutomationScrollItemPattern), 'scrolled into view') \
                .ScrollIntoView()
        elif action == 'focus':
            el.SetFocus()
        return f'UIA {action}'

    @staticmethod
    def _need(p, what: str):
        if not p:
            raise UiaError(f'this element cannot be {what}; use click/key on a screenshot instead')
        return p

    @staticmethod
    def _restore(before: int, target: int) -> bool:
        """Windows brings the target forward during UIA actions: give the foreground back."""
        def root_owner(hwnd):
            return w.user32.GetAncestor(hwnd, 3) or hwnd  # GA_ROOTOWNER

        # The target, or a popup it owns (Edge opens one when its window is created), was already in
        # front: the action took nothing from the user.
        if not before or before == target or root_owner(before) == target:
            return False
        time.sleep(0.15)
        now = w.foreground_window()
        # Nothing changed; or the user switched to another app while the provider was running. Only undo
        # activation of our target (or its owned dialog), never steal focus from that third app.
        if now == before or (now != target and root_owner(now) != target):
            return False
        return w.focus_window(before) if w.is_window(before) else False

    # -- read ---------------------------------------------------------------------------
    def text(self, element: str | None = None, window=None, max_chars: int = 4000, popups: bool = True) -> dict:
        if element:
            el, hwnd = self._element(element)
        else:
            hwnd = self.desk.resolve(window)
            if not hwnd:
                raise ValueError('element_text needs an element id or a window')
            el = None
        max_chars = max(100, min(100000, int(max_chars)))

        def doc_text(e):
            p = e.GetCurrentPattern(PAT_TEXT)
            if p:
                text = p.QueryInterface(worker_mod[0].IUIAutomationTextPattern).DocumentRange.GetText(max_chars)
                if text and text.strip():
                    return text
            return None

        worker_mod = [None]

        def label_text(control_type, native, name) -> str:
            """A classic label's own text when its accessible name hides it (WinForms sets AccessibleName
            "Status" on a label that shows "Submitted 1"): UIA reports only the name. Text controls only,
            never edits, so a password box is not read."""
            if control_type != ROLES['text']:
                return ''
            native = self._value(native) or 0
            if not native:
                return ''
            text = (w.control_text(native) or '').strip()
            return text if text and text != (self._value(name) or '').strip() else ''

        def run(mod, auto):
            worker_mod[0] = mod
            target = el or auto.ElementFromHandle(hwnd)
            text = doc_text(target)
            if text:
                return 'text', text
            if el is None:  # a whole window: its document (the web page, the editor's text) first
                docs = target.FindAll(SCOPE_DESCENDANTS, auto.CreateAndCondition(
                    auto.CreatePropertyCondition(P_CONTROLTYPE, ROLES['document']),
                    auto.CreatePropertyCondition(P_OFFSCREEN, False)))
                for i in range(docs.Length if docs else 0):
                    text = doc_text(docs.GetElement(i))
                    if text:
                        return 'document', text
            value = self._value(target.GetCurrentPropertyValue(P_VALUE))
            if value:
                return 'value', value
            if el is not None:
                label = label_text(target.CurrentControlType, target.CurrentNativeWindowHandle,
                                   target.CurrentName)
                if label:
                    return 'text', label
            # A container: the visible names of what is inside it, in tree order.
            req = auto.CreateCacheRequest()
            req.AddProperty(P_NAME)
            req.AddProperty(P_CONTROLTYPE)
            req.AddProperty(P_NATIVE_HWND)
            found = target.FindAllBuildCache(SCOPE_DESCENDANTS,
                                             auto.CreatePropertyCondition(P_OFFSCREEN, False), req)
            seen, parts, size = set(), [], 0
            own = (self._value(target.CurrentName) or '').strip()
            if own:
                parts.append(own)
                seen.add(own)
            for i in range(found.Length if found else 0):
                e = found.GetElement(i)
                n = (self._value(e.CachedName) or '').strip()
                label = label_text(e.CachedControlType, e.CachedNativeWindowHandle, n)
                if label:
                    n = f'{n}: {label}' if n else label
                if n and n not in seen:
                    seen.add(n)
                    parts.append(n)
                    size += len(n) + 1
                    if size > max_chars:
                        break
            return 'names', '\n'.join(parts)

        kind, text = self._call(run)
        # U+FFFC stands for embedded objects (images, widgets) in document text: noise for an agent.
        text = '\n'.join(l.rstrip() for l in text.replace('￼', '').splitlines() if l.strip())
        out = {'source': kind, 'text': text[:max_chars]}
        if len(text) > max_chars:
            out['truncated'] = True
        if el is None and popups:
            popups = w.owned_popups(hwnd)[:POPUP_MAX]
            if popups:  # dialogs on top of the window are separate windows: read them too
                out['popups'] = []
                for p in popups:
                    entry = w.popup_info(p)
                    try:
                        entry['text'] = self.text(window=p, max_chars=min(max_chars, 2000), popups=False)['text']
                    except Exception as e:  # noqa: BLE001
                        entry['error'] = str(e)[:120]
                    out['popups'].append(entry)
        return out

    # -- inspect ------------------------------------------------------------------------
    def tree_summary(self, hwnd: int) -> dict:
        """Framework and how many named/interactive elements the window exposes (capped scan)."""
        def run(mod, auto):
            root = auto.ElementFromHandle(hwnd)
            req = auto.CreateCacheRequest()
            req.AddProperty(P_NAME)
            req.AddProperty(P_CONTROLTYPE)
            found = root.FindAllBuildCache(SCOPE_DESCENDANTS, auto.CreatePropertyCondition(P_OFFSCREEN, False), req)
            total = found.Length if found else 0
            named = interactive = 0
            for i in range(total):
                e = found.GetElement(i)
                if (self._value(e.CachedName) or '').strip():
                    named += 1
                if (self._value(e.CachedControlType) or 0) in INTERACTIVE:
                    interactive += 1
            return {'framework': self._value(root.CurrentFrameworkId) or '', 'elements': total, 'named': named,
                    'interactive': interactive}
        try:
            return self._call(run, 20)
        except Exception as e:  # noqa: BLE001
            return {'framework': '', 'elements': 0, 'named': 0, 'interactive': 0, 'error': str(e)}
