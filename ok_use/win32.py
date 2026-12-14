"""Thin ctypes layer over the Win32 APIs the desktop MCP server needs.

Coordinates here are always physical pixels: the process is made per-monitor DPI aware on import.
Screen coordinates are virtual-desktop coordinates (the primary monitor's top-left is 0,0);
window coordinates are relative to the window's client area.
"""
from __future__ import annotations

import ctypes
import os
import time
from ctypes import wintypes
from dataclasses import dataclass

user32 = ctypes.WinDLL('user32', use_last_error=True)
gdi32 = ctypes.WinDLL('gdi32', use_last_error=True)
kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
shell32 = ctypes.WinDLL('shell32', use_last_error=True)
advapi32 = ctypes.WinDLL('advapi32', use_last_error=True)
dwmapi = ctypes.WinDLL('dwmapi')

HWND, HDC, HBITMAP, HANDLE = wintypes.HWND, wintypes.HDC, wintypes.HBITMAP, wintypes.HANDLE
LPARAM, WPARAM, UINT, BOOL, DWORD, LONG = (wintypes.LPARAM, wintypes.WPARAM, wintypes.UINT,
                                         wintypes.BOOL, wintypes.DWORD, wintypes.LONG)
ULONG_PTR = ctypes.c_size_t
POINT, RECT = wintypes.POINT, wintypes.RECT


def _sig(fn, restype, *argtypes):
    fn.restype = restype
    fn.argtypes = argtypes
    return fn


# -- signatures ----------------------------------------------------------------
WNDENUMPROC = ctypes.WINFUNCTYPE(BOOL, HWND, LPARAM)
MONITORENUMPROC = ctypes.WINFUNCTYPE(BOOL, HANDLE, HDC, ctypes.POINTER(RECT), LPARAM)
_sig(user32.EnumWindows, BOOL, WNDENUMPROC, LPARAM)
_sig(user32.EnumChildWindows, BOOL, HWND, WNDENUMPROC, LPARAM)
_sig(user32.EnumDisplayMonitors, BOOL, HDC, ctypes.POINTER(RECT), MONITORENUMPROC, LPARAM)
_sig(user32.GetWindowTextLengthW, ctypes.c_int, HWND)
_sig(user32.GetWindowTextW, ctypes.c_int, HWND, wintypes.LPWSTR, ctypes.c_int)
_sig(user32.GetClassNameW, ctypes.c_int, HWND, wintypes.LPWSTR, ctypes.c_int)
_sig(user32.GetWindowThreadProcessId, DWORD, HWND, ctypes.POINTER(DWORD))
_sig(user32.IsWindow, BOOL, HWND)
_sig(user32.IsWindowVisible, BOOL, HWND)
_sig(user32.IsWindowEnabled, BOOL, HWND)
_sig(user32.IsIconic, BOOL, HWND)
_sig(user32.IsZoomed, BOOL, HWND)
_sig(user32.GetWindowRect, BOOL, HWND, ctypes.POINTER(RECT))
_sig(user32.GetClientRect, BOOL, HWND, ctypes.POINTER(RECT))
_sig(user32.ClientToScreen, BOOL, HWND, ctypes.POINTER(POINT))
_sig(user32.ScreenToClient, BOOL, HWND, ctypes.POINTER(POINT))
_sig(user32.MapWindowPoints, ctypes.c_int, HWND, HWND, ctypes.POINTER(POINT), UINT)
_sig(user32.ChildWindowFromPointEx, HWND, HWND, POINT, UINT)
_sig(user32.GetForegroundWindow, HWND)
_sig(user32.SetForegroundWindow, BOOL, HWND)
_sig(user32.BringWindowToTop, BOOL, HWND)
_sig(user32.ShowWindow, BOOL, HWND, ctypes.c_int)
_sig(user32.SetWindowPos, BOOL, HWND, HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, UINT)
_sig(user32.GetAncestor, HWND, HWND, UINT)
_sig(user32.WindowFromPoint, HWND, POINT)
_sig(user32.GetWindow, HWND, HWND, UINT)
_sig(user32.GetWindowLongPtrW, ctypes.c_ssize_t, HWND, ctypes.c_int)
_sig(user32.PostMessageW, BOOL, HWND, UINT, WPARAM, LPARAM)
_sig(user32.SendMessageTimeoutW, LPARAM, HWND, UINT, WPARAM, LPARAM, UINT, UINT, ctypes.POINTER(ULONG_PTR))
_sig(user32.AttachThreadInput, BOOL, DWORD, DWORD, BOOL)
_sig(user32.GetCursorPos, BOOL, ctypes.POINTER(POINT))
_sig(user32.SetCursorPos, BOOL, ctypes.c_int, ctypes.c_int)
_sig(user32.GetSystemMetrics, ctypes.c_int, ctypes.c_int)
_sig(user32.GetDC, HDC, HWND)
_sig(user32.ReleaseDC, ctypes.c_int, HWND, HDC)
_sig(user32.PrintWindow, BOOL, HWND, HDC, UINT)
_sig(user32.MapVirtualKeyW, UINT, UINT, UINT)
_sig(user32.VkKeyScanW, ctypes.c_short, wintypes.WCHAR)
_sig(user32.GetDpiForWindow, UINT, HWND)
_sig(user32.GetParent, HWND, HWND)
_sig(user32.GetDlgCtrlID, ctypes.c_int, HWND)
_sig(user32.GetComboBoxInfo, BOOL, HWND, ctypes.c_void_p)
_sig(gdi32.CreateCompatibleDC, HDC, HDC)
_sig(gdi32.CreateCompatibleBitmap, HBITMAP, HDC, ctypes.c_int, ctypes.c_int)
_sig(gdi32.SelectObject, HANDLE, HDC, HANDLE)
_sig(gdi32.BitBlt, BOOL, HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, HDC, ctypes.c_int,
     ctypes.c_int, DWORD)
_sig(gdi32.DeleteObject, BOOL, HANDLE)
_sig(gdi32.DeleteDC, BOOL, HDC)
_sig(kernel32.GetCurrentThreadId, DWORD)
_sig(kernel32.GetCurrentProcess, HANDLE)
_sig(kernel32.OpenProcess, HANDLE, DWORD, BOOL, DWORD)
_sig(kernel32.CloseHandle, BOOL, HANDLE)
_sig(kernel32.ProcessIdToSessionId, BOOL, DWORD, ctypes.POINTER(DWORD))
_sig(advapi32.OpenProcessToken, BOOL, HANDLE, DWORD, ctypes.POINTER(HANDLE))
_sig(advapi32.GetTokenInformation, BOOL, HANDLE, ctypes.c_int, ctypes.c_void_p, DWORD, ctypes.POINTER(DWORD))
_sig(advapi32.GetSidSubAuthorityCount, ctypes.POINTER(ctypes.c_ubyte), ctypes.c_void_p)
_sig(advapi32.GetSidSubAuthority, ctypes.POINTER(DWORD), ctypes.c_void_p, DWORD)
_sig(dwmapi.DwmGetWindowAttribute, ctypes.c_long, HWND, DWORD, ctypes.c_void_p, DWORD)
_sig(shell32.IsUserAnAdmin, BOOL)


def _make_dpi_aware():
    try:
        if user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):  # PER_MONITOR_AWARE_V2
            return
    except AttributeError:
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except (AttributeError, OSError):
        user32.SetProcessDPIAware()


_make_dpi_aware()


class WinError(RuntimeError):
    pass


def _check(ok, what: str):
    if not ok:
        err = ctypes.get_last_error()
        raise WinError(f'{what} failed: {ctypes.FormatError(err).strip()} ({err})')
    return ok


# -- process / privilege ------------------------------------------------------------
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
TOKEN_QUERY = 0x0008
TokenElevation, TokenIntegrityLevel = 20, 25
INTEGRITY = {0x0000: 'untrusted', 0x1000: 'low', 0x2000: 'medium', 0x2100: 'medium+', 0x3000: 'high',
             0x4000: 'system', 0x5000: 'protected'}


def is_admin() -> bool:
    try:
        return bool(shell32.IsUserAnAdmin())
    except OSError:
        return False


def process_token_info(pid: int | None = None) -> dict:
    """Elevation and integrity level of a process (this one when pid is None).

    Values are None when the process cannot be opened (typically a protected or SYSTEM process
    seen from a non-elevated caller)."""
    info = {'elevated': None, 'integrity': None}
    proc = kernel32.GetCurrentProcess() if pid is None else kernel32.OpenProcess(
        PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not proc:
        return info
    token = HANDLE()
    try:
        if not advapi32.OpenProcessToken(proc, TOKEN_QUERY, ctypes.byref(token)):
            return info
        try:
            elevation, size = DWORD(), DWORD()
            if advapi32.GetTokenInformation(token, TokenElevation, ctypes.byref(elevation), 4, ctypes.byref(size)):
                info['elevated'] = bool(elevation.value)
            buf = ctypes.create_string_buffer(64)
            if advapi32.GetTokenInformation(token, TokenIntegrityLevel, buf, 64, ctypes.byref(size)):
                sid = ctypes.cast(buf, ctypes.POINTER(ctypes.c_void_p))[0]
                count = advapi32.GetSidSubAuthorityCount(sid)[0]
                level = advapi32.GetSidSubAuthority(sid, count - 1)[0]
                info['integrity'] = INTEGRITY.get(level, hex(level))
        finally:
            kernel32.CloseHandle(token)
    finally:
        if pid is not None:
            kernel32.CloseHandle(proc)
    return info


def session_id(pid: int | None = None) -> int:
    sid = DWORD()
    kernel32.ProcessIdToSessionId(pid or os.getpid(), ctypes.byref(sid))
    return sid.value


def shell_execute(file: str, params: str = '', cwd: str | None = None, verb: str = 'open', show: int = 1) -> int:
    """ShellExecuteW; verb 'runas' asks for elevation (UAC). Returns the result code (> 32 on success)."""
    fn = _sig(shell32.ShellExecuteW, HANDLE, HWND, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPCWSTR,
              wintypes.LPCWSTR, ctypes.c_int)
    rc = int(fn(None, verb, file, params or None, cwd, show) or 0)
    if rc <= 32:
        raise WinError(f'ShellExecute({verb} {file}) failed with code {rc}'
                       + (' (the UAC prompt was declined)' if rc == 5 else ''))
    return rc


class SHELLEXECUTEINFOW(ctypes.Structure):
    _fields_ = [('cbSize', DWORD), ('fMask', ctypes.c_ulong), ('hwnd', HWND), ('lpVerb', wintypes.LPCWSTR),
                ('lpFile', wintypes.LPCWSTR), ('lpParameters', wintypes.LPCWSTR),
                ('lpDirectory', wintypes.LPCWSTR), ('nShow', ctypes.c_int), ('hInstApp', HANDLE),
                ('lpIDList', ctypes.c_void_p), ('lpClass', wintypes.LPCWSTR), ('hkeyClass', HANDLE),
                ('dwHotKey', DWORD), ('hIconOrMonitor', HANDLE), ('hProcess', HANDLE)]


def run_elevated(file: str, params: str = '', cwd: str | None = None, show: int = 0) -> int:
    """Run `file` as administrator (one UAC prompt), wait for it and return its exit code."""
    _sig(shell32.ShellExecuteExW, BOOL, ctypes.POINTER(SHELLEXECUTEINFOW))
    _sig(kernel32.WaitForSingleObject, DWORD, HANDLE, DWORD)
    _sig(kernel32.GetExitCodeProcess, BOOL, HANDLE, ctypes.POINTER(DWORD))
    info = SHELLEXECUTEINFOW()
    info.cbSize = ctypes.sizeof(info)
    info.fMask = 0x40 | 0x100  # SEE_MASK_NOCLOSEPROCESS | SEE_MASK_NOASYNC
    info.lpVerb, info.lpFile, info.lpParameters, info.lpDirectory, info.nShow = 'runas', file, params or None, cwd, show
    if not shell32.ShellExecuteExW(ctypes.byref(info)):
        err = ctypes.get_last_error()
        raise WinError('the UAC prompt was declined' if err == 1223 else f'ShellExecuteEx failed ({err})')
    if not info.hProcess:
        raise WinError('the elevated process did not start')
    try:
        kernel32.WaitForSingleObject(info.hProcess, 0xFFFFFFFF)
        code = DWORD()
        kernel32.GetExitCodeProcess(info.hProcess, ctypes.byref(code))
        return code.value
    finally:
        kernel32.CloseHandle(info.hProcess)


# -- monitors -------------------------------------------------------------------------
@dataclass
class Monitor:
    index: int
    left: int
    top: int
    width: int
    height: int
    primary: bool

    def as_dict(self):
        return self.__dict__.copy()


def monitors() -> list[Monitor]:
    found: list[tuple[int, int, int, int]] = []

    def cb(_h, _dc, rect, _l):
        r = rect.contents
        found.append((r.left, r.top, r.right - r.left, r.bottom - r.top))
        return True

    user32.EnumDisplayMonitors(None, None, MONITORENUMPROC(cb), 0)
    # Primary first, then left to right.
    found.sort(key=lambda m: (not (m[0] == 0 and m[1] == 0), m[0], m[1]))
    return [Monitor(i, *m, primary=(m[0] == 0 and m[1] == 0)) for i, m in enumerate(found)]


def virtual_screen() -> tuple[int, int, int, int]:
    return tuple(user32.GetSystemMetrics(i) for i in (76, 77, 78, 79))  # type: ignore[return-value]


def cursor_pos() -> tuple[int, int]:
    p = POINT()
    user32.GetCursorPos(ctypes.byref(p))
    return p.x, p.y


# -- windows ----------------------------------------------------------------------
GA_ROOT = 2
GWL_STYLE, GWL_EXSTYLE = -16, -20
WS_EX_TOPMOST, WS_EX_TOOLWINDOW = 0x8, 0x80
DWMWA_EXTENDED_FRAME_BOUNDS, DWMWA_CLOAKED = 9, 14


def window_text(hwnd) -> str:
    n = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(hwnd, buf, n + 1)
    return buf.value


def class_name(hwnd) -> str:
    buf = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, buf, 256)
    return buf.value


def window_pid(hwnd) -> tuple[int, int]:
    pid = DWORD()
    tid = user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value, tid


def is_cloaked(hwnd) -> bool:
    v = DWORD()
    return dwmapi.DwmGetWindowAttribute(hwnd, DWMWA_CLOAKED, ctypes.byref(v), 4) == 0 and bool(v.value)


DWM_CLOAKED_SHELL = 2  # the shell hides it: on another virtual desktop (or a suspended UWP app)


def cloak_state(hwnd) -> int | None:
    """DWMWA_CLOAKED bits (0 = not cloaked; 1 app, 2 shell, 4 inherited), or None when unknown: a destroyed
    window or a failed query is never reported as uncloaked."""
    if not user32.IsWindow(hwnd):
        return None
    v = DWORD()
    if dwmapi.DwmGetWindowAttribute(hwnd, DWMWA_CLOAKED, ctypes.byref(v), 4) != 0:
        return None
    return int(v.value)


CLOAKED_NOTE = ('This window is on another virtual desktop (cloaked by the shell), though it reports visible and '
                'not minimized. There, Chromium and Electron apps stop drawing and update their accessibility '
                'tree late: a screenshot can be an old frame, web content can be missing from find_elements, and '
                'a changed title bar does not prove the page changed. Check results by reading state, or ask the '
                'user to move the window to the current desktop.')


def cloaked_note(hwnd) -> str | None:
    bits = cloak_state(hwnd)
    return CLOAKED_NOTE if bits and bits & DWM_CLOAKED_SHELL else None


def window_rect(hwnd) -> tuple[int, int, int, int]:
    """Visible frame bounds (without the invisible resize borders) as left, top, width, height."""
    r = RECT()
    if dwmapi.DwmGetWindowAttribute(hwnd, DWMWA_EXTENDED_FRAME_BOUNDS, ctypes.byref(r), ctypes.sizeof(r)) != 0:
        user32.GetWindowRect(hwnd, ctypes.byref(r))
    return r.left, r.top, r.right - r.left, r.bottom - r.top


def client_rect(hwnd) -> tuple[int, int, int, int]:
    """Client area in screen coordinates: left, top, width, height."""
    r = RECT()
    _check(user32.GetClientRect(hwnd, ctypes.byref(r)), 'GetClientRect')
    p = POINT(0, 0)
    user32.ClientToScreen(hwnd, ctypes.byref(p))
    return p.x, p.y, r.right, r.bottom


_sig(user32.MonitorFromWindow, HANDLE, HWND, DWORD)


def window_dpi_factor(hwnd) -> float:
    """Logical pixels per physical pixel for a window: 1.0 for DPI-aware windows, e.g. 0.667 for a
    DPI-unaware window on a 150% monitor. PrintWindow renders and posted messages use logical pixels."""
    try:
        win_dpi = user32.GetDpiForWindow(hwnd)
        mon = user32.MonitorFromWindow(hwnd, 2)  # MONITOR_DEFAULTTONEAREST
        dx, dy = UINT(), UINT()
        if not win_dpi or ctypes.windll.shcore.GetDpiForMonitor(mon, 0, ctypes.byref(dx), ctypes.byref(dy)) != 0:
            return 1.0
        return win_dpi / dx.value if dx.value else 1.0
    except (AttributeError, OSError):
        return 1.0


def enum_windows(include_hidden: bool = False) -> list[int]:
    """Top-level windows in z-order (topmost first)."""
    out: list[int] = []

    def cb(hwnd, _l):
        if include_hidden or (user32.IsWindowVisible(hwnd) and not is_cloaked(hwnd)):
            out.append(hwnd)
        return True

    user32.EnumWindows(WNDENUMPROC(cb), 0)
    return out


def enum_children(hwnd) -> list[int]:
    out: list[int] = []

    def cb(h, _l):
        out.append(h)
        return True

    user32.EnumChildWindows(hwnd, WNDENUMPROC(cb), 0)
    return out


GW_OWNER = 4
POPUP_NOISE = {'tooltips_class32', 'ime', 'msctfime ui', 'sysshadow', 'comboboxlistshadow'}


def owned_popups(hwnd) -> list[int]:
    """Visible top-level windows owned by hwnd (directly or through another owned window): dialogs, sign-in
    and sync prompts, menus, a native select's drop-down. Topmost first. They are separate windows, so the
    owner's accessibility tree and screenshots do not include them."""
    hwnd = user32.GetAncestor(hwnd, GA_ROOT) or hwnd
    out = []
    for h in enum_windows():
        if h == hwnd or class_name(h).lower() in POPUP_NOISE:
            continue
        o, depth = user32.GetWindow(h, GW_OWNER), 0
        while o and o != hwnd and depth < 8:
            o, depth = user32.GetWindow(o, GW_OWNER), depth + 1
        if o == hwnd:
            _l, _t, cw, ch = window_rect(h)
            if cw > 4 and ch > 4:
                out.append(h)
    return out


def modal_popup(hwnd) -> int:
    """The owned popup that blocks hwnd, when hwnd is disabled because a modal dialog is open; else 0."""
    hwnd = user32.GetAncestor(hwnd, GA_ROOT) or hwnd
    if user32.IsWindowEnabled(hwnd):
        return 0
    for h in owned_popups(hwnd):
        if user32.IsWindowEnabled(h):
            return h
    return 0


def popup_info(h) -> dict:
    return {'window': h, 'title': window_text(h), 'class': class_name(h)}


def is_window(hwnd) -> bool:
    return bool(hwnd) and bool(user32.IsWindow(hwnd))


def foreground_window() -> int:
    return user32.GetForegroundWindow() or 0


def focus_window(hwnd) -> bool:
    """Bring a top-level window to the foreground, working around the foreground lock."""
    hwnd = user32.GetAncestor(hwnd, GA_ROOT) or hwnd
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
    if foreground_window() == hwnd:
        return True
    # Synthetic input makes this process the last input source, which unlocks SetForegroundWindow.
    # Try a zero-distance mouse move first: it has no side effects. An Alt tap is the stronger, older
    # trick but opens the menu bar or keytips of the app in front, so it is only the fallback.
    unlocks = ([_mouse_input(MOUSEEVENTF['move'], 0, 0)], [_key_input(0x12, False), _key_input(0x12, True)])
    for unlock in unlocks:
        _send_inputs(unlock)
        if _set_foreground(hwnd):
            return True
    return False


def _set_foreground(hwnd) -> bool:
    fg = foreground_window()
    me = kernel32.GetCurrentThreadId()
    fg_tid = window_pid(fg)[1] if fg else 0
    target_tid = window_pid(hwnd)[1]
    attached = []
    for tid in {fg_tid, target_tid} - {0, me}:
        if user32.AttachThreadInput(me, tid, True):
            attached.append(tid)
    try:
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
    finally:
        for tid in attached:
            user32.AttachThreadInput(me, tid, False)
    for _ in range(20):
        if foreground_window() == hwnd:
            return True
        time.sleep(0.01)
    return foreground_window() == hwnd


SW = {'minimize': 6, 'maximize': 3, 'restore': 9, 'show': 5, 'hide': 0, 'show_noactivate': 4}
SWP_NOSIZE, SWP_NOMOVE, SWP_NOZORDER, SWP_NOACTIVATE = 0x1, 0x2, 0x4, 0x10
HWND_TOPMOST, HWND_NOTOPMOST = HWND(-1), HWND(-2)
WM_CLOSE = 0x0010


def show_window(hwnd, how: str):
    user32.ShowWindow(hwnd, SW[how])


def set_window_pos(hwnd, x=None, y=None, w=None, h=None, topmost: bool | None = None):
    flags = SWP_NOACTIVATE
    if x is None or y is None:
        flags |= SWP_NOMOVE
    if w is None or h is None:
        flags |= SWP_NOSIZE
    after = None
    if topmost is None:
        flags |= SWP_NOZORDER
    else:
        after = HWND_TOPMOST if topmost else HWND_NOTOPMOST
    _check(user32.SetWindowPos(hwnd, after, x or 0, y or 0, w or 0, h or 0, flags), 'SetWindowPos')


def is_topmost(hwnd) -> bool:
    return bool(user32.GetWindowLongPtrW(hwnd, GWL_EXSTYLE) & WS_EX_TOPMOST)


GW_HWNDPREV = 3


def keep_behind_foreground(popup, window) -> bool:
    """Put a popup the background window opened directly above that window instead of above every app.

    Qt shows combo box lists and menus as unowned topmost windows, so a list opened in a covered window
    appeared on top of the user's app. Nothing changes while `window` is the foreground window."""
    window = user32.GetAncestor(window, GA_ROOT) or window
    if not popup or foreground_window() == window:
        return False
    above = user32.GetWindow(window, GW_HWNDPREV)
    if above == popup:
        return False
    # Placed after a non-topmost window, a topmost window loses its topmost status.
    after = HWND_NOTOPMOST if not above or is_topmost(above) else HWND(above)
    return bool(user32.SetWindowPos(popup, after, 0, 0, 0, 0, SWP_NOSIZE | SWP_NOMOVE | SWP_NOACTIVATE))


def qt_popups(window) -> list[int]:
    """Visible Qt popup windows (combo box lists, menus) of the thread that owns `window`. Qt does not make
    them owned windows, so owned_popups misses them."""
    tid = window_pid(window)[1]
    return [h for h in enum_windows() if window_pid(h)[1] == tid and 'QWindowPopup' in class_name(h)]


def post(hwnd, msg: int, wparam: int = 0, lparam: int = 0):
    _check(user32.PostMessageW(hwnd, msg, wparam, lparam), 'PostMessage')


def send(hwnd, msg: int, wparam: int = 0, lparam: int = 0, timeout_ms: int = 2000) -> int:
    result = ULONG_PTR()
    _check(user32.SendMessageTimeoutW(hwnd, msg, wparam, lparam, 0x0002, timeout_ms, ctypes.byref(result)),
           'SendMessageTimeout')
    return result.value


def set_edit_text(edit, text: str) -> int:
    """Replace an edit box's text (WM_SETTEXT) and, when the edit sits inside a combo box, send the combo's
    owner the CBN_EDITCHANGE that typing sends. Owners that track the text through that notification (the
    File name box of the Open/Save As dialogs) otherwise keep the old text: Save wrote to the old file."""
    buf = ctypes.create_unicode_buffer(text)
    ok = send(edit, WM_SETTEXT, 0, ctypes.addressof(buf))
    combo = user32.GetParent(edit)
    if combo and is_combo(combo):
        owner = user32.GetParent(combo)
        if owner:
            cid = user32.GetDlgCtrlID(combo) & 0xFFFF
            send(owner, 0x0111, (5 << 16) | cid, combo)  # WM_COMMAND, CBN_EDITCHANGE
    return ok


def _combo_class(hwnd) -> str:
    """'combobox' or 'comboboxex32' for combo boxes (WinForms 'WindowsForms10.COMBOBOX.app...' included), else ''."""
    cls = class_name(hwnd).lower()
    if cls.startswith('windowsforms10.'):
        cls = cls.split('.')[1]
    return cls if cls in ('combobox', 'comboboxex32') else ''


def is_combo(hwnd) -> bool:
    return bool(_combo_class(hwnd))


def combo_edit(combo) -> int | None:
    """The edit box inside an editable combo box (None for a drop-down list). ComboBoxEx32 (the File name box
    of the Open/Save As dialogs) wraps a ComboBox: its edit comes from CBEM_GETEDITCONTROL."""
    if _combo_class(combo) == 'comboboxex32':
        return send(combo, 0x0407) or None  # CBEM_GETEDITCONTROL (WM_USER + 7)
    info = COMBOBOXINFO()
    info.cbSize = ctypes.sizeof(COMBOBOXINFO)
    # a drop-down list reports the combo itself as its item window: it has no edit
    if user32.GetComboBoxInfo(combo, ctypes.byref(info)) and info.hwndItem and int(info.hwndItem) != int(combo):
        return int(info.hwndItem)
    return None


class COMBOBOXINFO(ctypes.Structure):
    _fields_ = [('cbSize', wintypes.DWORD), ('rcItem', wintypes.RECT), ('rcButton', wintypes.RECT),
                ('stateButton', wintypes.DWORD), ('hwndCombo', wintypes.HWND), ('hwndItem', wintypes.HWND),
                ('hwndList', wintypes.HWND)]


def control_text(hwnd, limit: int = 2000) -> str:
    """A control's text via WM_GETTEXT (GetWindowText cannot read edit controls of other processes)."""
    result = ULONG_PTR()
    if not user32.SendMessageTimeoutW(hwnd, 0x000E, 0, 0, 0x0002, 500, ctypes.byref(result)):  # WM_GETTEXTLENGTH
        return window_text(hwnd)
    n = min(int(result.value), limit)
    buf = ctypes.create_unicode_buffer(n + 1)
    if not user32.SendMessageTimeoutW(hwnd, 0x000D, n + 1, ctypes.addressof(buf), 0x0002, 500,  # WM_GETTEXT
                                      ctypes.byref(result)):
        return window_text(hwnd)
    return buf.value


def wheel_hits(hwnd, x: int, y: int) -> bool:
    """Best-effort root hit test at the signed screen coordinates carried by a wheel message."""
    if not (-32768 <= x <= 32767 and -32768 <= y <= 32767):
        return False
    hit = user32.WindowFromPoint(POINT(x, y))
    return bool(hit and user32.GetAncestor(hit, GA_ROOT) == hwnd)


def deepest_child(hwnd, cx: int, cy: int) -> tuple[int, int, int]:
    """The innermost visible, enabled child under client point (cx, cy) of hwnd, and the point in
    that child's client coordinates."""
    cur, x, y = hwnd, cx, cy
    for _ in range(32):
        child = user32.ChildWindowFromPointEx(cur, POINT(x, y), 0x1 | 0x2 | 0x4)  # skip invisible/disabled/transparent
        if not child or child == cur:
            break
        p = POINT(x, y)
        user32.MapWindowPoints(cur, child, ctypes.byref(p), 1)
        cur, x, y = child, p.x, p.y
    return cur, x, y


class GUITHREADINFO(ctypes.Structure):
    _fields_ = [('cbSize', DWORD), ('flags', DWORD), ('hwndActive', HWND), ('hwndFocus', HWND),
                ('hwndCapture', HWND), ('hwndMenuOwner', HWND), ('hwndMoveSize', HWND),
                ('hwndCaret', HWND), ('rcCaret', RECT)]


_sig(user32.GetGUIThreadInfo, BOOL, DWORD, ctypes.POINTER(GUITHREADINFO))


def focused_control(hwnd, *, strict=False) -> int:
    """The control holding keyboard focus in hwnd's GUI thread (0 if unknown in strict mode, otherwise hwnd)."""
    gti = GUITHREADINFO(cbSize=ctypes.sizeof(GUITHREADINFO))
    if user32.GetGUIThreadInfo(window_pid(hwnd)[1], ctypes.byref(gti)) and gti.hwndFocus:
        root = user32.GetAncestor(gti.hwndFocus, GA_ROOT)
        if root == (user32.GetAncestor(hwnd, GA_ROOT) or hwnd):
            return gti.hwndFocus
    return 0 if strict else hwnd


# -- capture -------------------------------------------------------------------------
class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [('biSize', DWORD), ('biWidth', LONG), ('biHeight', LONG), ('biPlanes', wintypes.WORD),
                ('biBitCount', wintypes.WORD), ('biCompression', DWORD), ('biSizeImage', DWORD),
                ('biXPelsPerMeter', LONG), ('biYPelsPerMeter', LONG), ('biClrUsed', DWORD),
                ('biClrImportant', DWORD)]


_sig(gdi32.GetDIBits, ctypes.c_int, HDC, HBITMAP, UINT, UINT, ctypes.c_void_p, ctypes.POINTER(BITMAPINFOHEADER),
     UINT)
SRCCOPY, CAPTUREBLT = 0x00CC0020, 0x40000000
PW_CLIENTONLY, PW_RENDERFULLCONTENT = 0x1, 0x2


def _grab(width: int, height: int, paint) -> bytes:
    """Create a bitmap, let paint(memdc) draw into it, and return top-down BGRA bytes."""
    if width <= 0 or height <= 0:
        raise WinError(f'nothing to capture ({width}x{height})')
    screen_dc = user32.GetDC(None)
    mem_dc = gdi32.CreateCompatibleDC(screen_dc)
    bmp = gdi32.CreateCompatibleBitmap(screen_dc, width, height)
    old = gdi32.SelectObject(mem_dc, bmp)
    try:
        paint(mem_dc, screen_dc)
        bih = BITMAPINFOHEADER(biSize=ctypes.sizeof(BITMAPINFOHEADER), biWidth=width, biHeight=-height,
                               biPlanes=1, biBitCount=32, biCompression=0)
        buf = ctypes.create_string_buffer(width * height * 4)
        _check(gdi32.GetDIBits(mem_dc, bmp, 0, height, buf, ctypes.byref(bih), 0), 'GetDIBits')
        return buf.raw
    finally:
        gdi32.SelectObject(mem_dc, old)
        gdi32.DeleteObject(bmp)
        gdi32.DeleteDC(mem_dc)
        user32.ReleaseDC(None, screen_dc)


def capture_screen(left: int, top: int, width: int, height: int) -> bytes:
    def paint(mem_dc, screen_dc):
        _check(gdi32.BitBlt(mem_dc, 0, 0, width, height, screen_dc, left, top, SRCCOPY | CAPTUREBLT), 'BitBlt')
    return _grab(width, height, paint)


def capture_window(hwnd, width: int, height: int) -> bytes:
    """Client area through PrintWindow: works while the window is covered or off-screen (not minimized)."""
    def paint(mem_dc, _screen_dc):
        _check(user32.PrintWindow(hwnd, mem_dc, PW_CLIENTONLY | PW_RENDERFULLCONTENT), 'PrintWindow')
    return _grab(width, height, paint)


# -- input -----------------------------------------------------------------------------
class MOUSEINPUT(ctypes.Structure):
    _fields_ = [('dx', LONG), ('dy', LONG), ('mouseData', DWORD), ('dwFlags', DWORD), ('time', DWORD),
                ('dwExtraInfo', ULONG_PTR)]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [('wVk', wintypes.WORD), ('wScan', wintypes.WORD), ('dwFlags', DWORD), ('time', DWORD),
                ('dwExtraInfo', ULONG_PTR)]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [('uMsg', DWORD), ('wParamL', wintypes.WORD), ('wParamH', wintypes.WORD)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [('mi', MOUSEINPUT), ('ki', KEYBDINPUT), ('hi', HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [('type', DWORD), ('u', _INPUTUNION)]


_sig(user32.SendInput, UINT, UINT, ctypes.POINTER(INPUT), ctypes.c_int)

MOUSEEVENTF = {'move': 0x1, 'left_down': 0x2, 'left_up': 0x4, 'right_down': 0x8, 'right_up': 0x10,
               'middle_down': 0x20, 'middle_up': 0x40, 'x_down': 0x80, 'x_up': 0x100, 'wheel': 0x800,
               'hwheel': 0x1000, 'virtualdesk': 0x4000, 'absolute': 0x8000}
KEYEVENTF_EXTENDEDKEY, KEYEVENTF_KEYUP, KEYEVENTF_UNICODE = 0x1, 0x2, 0x4


def _send_inputs(inputs: list[INPUT]):
    if not inputs:
        return
    arr = (INPUT * len(inputs))(*inputs)
    sent = user32.SendInput(len(inputs), arr, ctypes.sizeof(INPUT))
    if sent != len(inputs):
        raise WinError('SendInput was blocked (UIPI: the target runs at a higher integrity level than this '
                       'server, or the secure desktop is active). Run the server elevated.')


def _mouse_input(flags: int, dx: int = 0, dy: int = 0, data: int = 0) -> INPUT:
    return INPUT(type=0, u=_INPUTUNION(mi=MOUSEINPUT(dx, dy, data & 0xFFFFFFFF, flags, 0, 0)))


def _key_input(vk: int, up: bool, scan: int = 0, unicode: bool = False) -> INPUT:
    flags = KEYEVENTF_KEYUP if up else 0
    if unicode:
        flags |= KEYEVENTF_UNICODE
        vk = 0
    else:
        scan = user32.MapVirtualKeyW(vk, 0)
        if vk in EXTENDED_VKS:
            flags |= KEYEVENTF_EXTENDEDKEY
    return INPUT(type=1, u=_INPUTUNION(ki=KEYBDINPUT(vk, scan, flags, 0, 0)))


def _abs_move(x: int, y: int) -> INPUT:
    vl, vt, vw, vh = virtual_screen()
    nx = round((x - vl) * 65535 / max(vw - 1, 1))
    ny = round((y - vt) * 65535 / max(vh - 1, 1))
    return _mouse_input(MOUSEEVENTF['move'] | MOUSEEVENTF['absolute'] | MOUSEEVENTF['virtualdesk'], nx, ny)


def mouse_move(x: int, y: int):
    _send_inputs([_abs_move(x, y)])
    user32.SetCursorPos(x, y)


def mouse_button(button: str, down: bool):
    _send_inputs([_mouse_input(MOUSEEVENTF[f'{button}_{"down" if down else "up"}'],
                               data=(1 if button == 'x' else 0))])


def mouse_wheel(dy: int = 0, dx: int = 0):
    inputs = []
    if dy:
        inputs.append(_mouse_input(MOUSEEVENTF['wheel'], data=dy))
    if dx:
        inputs.append(_mouse_input(MOUSEEVENTF['hwheel'], data=dx))
    _send_inputs(inputs)


KEY_HOLD = 0.05  # minimum time a key or button stays down: apps that poll input each frame (games) miss less
CHORD_GAP = 0.02  # between the keys of a chord, so modifiers are down before the key


def key_events(vks_down: list[int], repeat: int = 1, hold: float = 0.0):
    """Press the keys in order and release them in reverse (a chord like ctrl+shift+s)."""
    hold = max(hold, KEY_HOLD)
    for i in range(repeat):
        try:
            for j, vk in enumerate(vks_down):
                if j:
                    time.sleep(CHORD_GAP)
                _send_inputs([_key_input(vk, False)])
            time.sleep(hold)
        finally:
            for j, vk in enumerate(reversed(vks_down)):
                if j:
                    time.sleep(CHORD_GAP)
                _send_inputs([_key_input(vk, True)])
        if i + 1 < repeat:
            time.sleep(KEY_HOLD)


TYPE_PAUSE = 0.012      # paced typing: seconds between characters (5 ms garbled Windows 11 Notepad, 10 did not)
WIDE_PAUSE = 0.05       # paced typing: after a character outside the BMP (an emoji): Notepad dropped the next ones
MARK_PAUSE = 0.03       # paced typing: after punctuation and spaces (Notepad dropped the '1' of '!! 1' at 12 ms)
ENTER_PAUSE = 0.04      # paced typing: seconds before and after each Enter
SYNC_CHUNK = 4          # synced typing: characters per SendInput before waiting for the target's thread
# Focus windows of text hosts that read a Unicode packet's character only when they get to it (the text
# services framework): Windows 11 Notepad's editor, UWP/WinUI input sites. Faster than paced garbles there.
PACED_CLASSES = ('richeditd2dpt', 'windows.ui.core.corewindow', 'windows.ui.input.inputsite.windowclass',
                 'microsoft.ui.content.desktopchildsitebridge', 'inputsitewindowclass')


def needs_paced_typing(focus) -> bool:
    return bool(focus) and class_name(focus).lower() in PACED_CLASSES


def _sync_thread(hwnd, timeout_ms: int = 250):
    """Return once hwnd's thread is pumping messages again (WM_NULL round trip), so it has taken the input
    sent before; a hung app costs at most the timeout."""
    result = ULONG_PTR()
    user32.SendMessageTimeoutW(hwnd, 0, 0, 0, 0x0002, timeout_ms, ctypes.byref(result))


def type_unicode(text: str, focus=None, paced: bool = False):
    """Type text as real input: Unicode packets (VK_PACKET), which keyboard layouts and IMEs leave alone
    (real key presses went through the Chinese IME and came out as Chinese words).

    An app reads a packet's character when it gets to the message, so packets far ahead of the app garble:
    the last character repeated ("Shopping yyyyyyy"), an Enter overtaking the characters before it.
    - Most apps (Win32, WinForms, WPF, Tk, Chromium): SYNC_CHUNK characters at a time, each batch followed
      by a round trip to the focused window's thread, so typing runs as fast as the app takes it (~2 ms per
      character).
    - Text services framework hosts (`paced`, see needs_paced_typing) take input asynchronously, so no round
      trip tells when a character landed (waiting on the text length was no faster and lost characters).
      There one character goes every ~12 ms, about what Windows 11 Notepad needs, with longer pauses after
      an emoji and around each Enter. For long text there, set_text or the clipboard is faster."""
    enter = [_key_input(0x0D, False), _key_input(0x0D, True)]

    def packets(ch):
        return [k for u in _utf16(ch) for k in (_key_input(0, False, u, True), _key_input(0, True, u, True))]

    text = text.replace('\r\n', '\n')
    if not paced:
        for i in range(0, len(text), SYNC_CHUNK):  # whole characters, so a surrogate pair is never split
            _send_inputs([k for ch in text[i:i + SYNC_CHUNK] for k in (enter if ch == '\n' else packets(ch))])
            if focus:
                _sync_thread(focus)
            else:
                time.sleep(0.002)
        return
    for n, line in enumerate(text.split('\n')):
        if n:
            time.sleep(ENTER_PAUSE)
            _send_inputs(enter)
            time.sleep(ENTER_PAUSE)
        for i, ch in enumerate(line):
            _send_inputs(packets(ch))
            if i + 1 < len(line):
                time.sleep(WIDE_PAUSE if ord(ch) > 0xFFFF else TYPE_PAUSE if ch.isalnum() else MARK_PAUSE)


def _utf16(ch: str) -> list[int]:
    data = ch.encode('utf-16-le')
    return [int.from_bytes(data[i:i + 2], 'little') for i in range(0, len(data), 2)]


# Posted (background) messages
WM_MOUSEMOVE, WM_KEYDOWN, WM_KEYUP, WM_CHAR, WM_SYSKEYDOWN, WM_SYSKEYUP = 0x200, 0x100, 0x101, 0x102, 0x104, 0x105
WM_MOUSEWHEEL, WM_MOUSEHWHEEL, WM_SETTEXT = 0x20A, 0x20E, 0x000C
BUTTON_MSGS = {'left': (0x201, 0x202, 0x203, 0x1), 'right': (0x204, 0x205, 0x206, 0x2),
               'middle': (0x207, 0x208, 0x209, 0x10)}


def make_lparam(lo: int, hi: int) -> int:
    return ((hi & 0xFFFF) << 16) | (lo & 0xFFFF)


def key_lparam(vk: int, up: bool, alt: bool = False) -> int:
    scan = user32.MapVirtualKeyW(vk, 0)
    lp = 1 | (scan << 16)
    if vk in EXTENDED_VKS:
        lp |= 1 << 24
    if alt:
        lp |= 1 << 29
    if up:
        lp |= (1 << 30) | (1 << 31)
    return lp


# -- key names --------------------------------------------------------------------------
VK = {
    'backspace': 0x08, 'tab': 0x09, 'clear': 0x0C, 'enter': 0x0D, 'return': 0x0D, 'shift': 0x10, 'ctrl': 0x11,
    'control': 0x11, 'alt': 0x12, 'menu': 0x12, 'pause': 0x13, 'capslock': 0x14, 'esc': 0x1B, 'escape': 0x1B,
    'space': 0x20, 'pageup': 0x21, 'pgup': 0x21, 'pagedown': 0x22, 'pgdn': 0x22, 'end': 0x23, 'home': 0x24,
    'left': 0x25, 'up': 0x26, 'right': 0x27, 'down': 0x28, 'printscreen': 0x2C, 'prtsc': 0x2C, 'insert': 0x2D,
    'ins': 0x2D, 'delete': 0x2E, 'del': 0x2E, 'win': 0x5B, 'super': 0x5B, 'cmd': 0x5B, 'meta': 0x5B,
    'lwin': 0x5B, 'rwin': 0x5C, 'apps': 0x5D, 'contextmenu': 0x5D, 'multiply': 0x6A, 'add': 0x6B,
    'subtract': 0x6D, 'decimal': 0x6E, 'divide': 0x6F, 'numlock': 0x90, 'scrolllock': 0x91,
    'lshift': 0xA0, 'rshift': 0xA1, 'lctrl': 0xA2, 'rctrl': 0xA3, 'lalt': 0xA4, 'ralt': 0xA5,
    'volumemute': 0xAD, 'volumedown': 0xAE, 'volumeup': 0xAF, 'medianext': 0xB0, 'mediaprev': 0xB1,
    'mediastop': 0xB2, 'mediaplaypause': 0xB3, 'plus': 0xBB, 'comma': 0xBC, 'minus': 0xBD, 'period': 0xBE,
}
VK.update({f'f{i}': 0x6F + i for i in range(1, 25)})
VK.update({f'num{i}': 0x60 + i for i in range(10)})
VK.update({f'numpad{i}': 0x60 + i for i in range(10)})
EXTENDED_VKS = {0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2C, 0x2D, 0x2E, 0x5B, 0x5C, 0x5D, 0x6F, 0x90,
                0xA3, 0xA5}
MODIFIER_VKS = {0x10, 0x11, 0x12, 0x5B, 0x5C, 0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5}


def parse_keys(combo: str) -> list[int]:
    """'ctrl+shift+s' -> [VK_CONTROL, VK_SHIFT, 'S']. A single character maps through the keyboard layout."""
    combo = combo.strip()
    parts = [combo] if combo == '+' else [p for p in combo.replace(' ', '').split('+') if p] or ['+']
    vks: list[int] = []
    for part in parts:
        name = part.lower()
        if name in VK:
            vks.append(VK[name])
        elif len(part) == 1:
            scan = user32.VkKeyScanW(part)
            if scan == -1:
                raise ValueError(f'no key for {part!r} on this keyboard layout; use type_text')
            vks.append(scan & 0xFF)
            # Characters that need Shift/Ctrl/Alt on this layout (e.g. '?').
            mods = (scan >> 8) & 0xFF
            for bit, vk in ((1, 0x10), (2, 0x11), (4, 0x12)):
                if mods & bit and vk not in vks:
                    vks.insert(len(vks) - 1, vk)
        elif name.startswith('0x'):
            vks.append(int(name, 16))
        else:
            raise ValueError(f'unknown key {part!r}')
    return vks
