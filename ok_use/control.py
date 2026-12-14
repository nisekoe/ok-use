"""Computer-use style desktop control: screenshots, mouse, keyboard, windows, processes.

Two targets:
  * the screen (window=None): real input through SendInput, coordinates in the frame of the
    latest screen screenshot;
  * a window (window="..."): coordinates in the frame of the latest screenshot of that window's
    client area. mode="background" (the default for a window) posts messages to the window and
    captures it with PrintWindow, so it can be covered or on another desktop position and the user
    keeps their mouse and keyboard; mode="foreground" focuses it and uses real input.
"""
from __future__ import annotations

import ctypes
import io
import math
import threading
import time
from dataclasses import dataclass

import psutil

from . import win32 as w

MAX_PIXELS = 1_150_000
MODES = ('auto', 'background', 'foreground')
INTEGRITY_RANK = {'untrusted': 0, 'low': 1, 'medium': 2, 'medium+': 2, 'high': 3, 'system': 4, 'protected': 5}


@dataclass
class Frame:
    """Maps screenshot pixels to real pixels: real = origin + image / scale."""
    left: int = 0
    top: int = 0
    width: int = 0
    height: int = 0
    scale: float = 1.0

    def to_real(self, x: float, y: float) -> tuple[int, int]:
        return self.left + round(x / self.scale), self.top + round(y / self.scale)

    def to_image(self, x: int, y: int) -> tuple[int, int]:
        return round((x - self.left) * self.scale), round((y - self.top) * self.scale)


class Desktop:
    def __init__(self):
        self.frames: dict[int, Frame] = {}  # 0 = screen, else hwnd
        self.lock = threading.RLock()
        self.me = w.process_token_info()
        self.held: dict[int, dict] = {}  # buttons pressed with mouse_down: hwnd (0 = real input) -> state

    # -- targets ------------------------------------------------------------------
    def resolve(self, window: str | int | None) -> int:
        """hwnd for a window reference: a handle (123 / 0x7b / hwnd:123), pid:N, process:name.exe,
        or a case-insensitive title substring (topmost match first)."""
        if window is None or window == '' or window == 0:
            return 0
        if isinstance(window, int):
            hwnd = window
        else:
            ref = str(window).strip()
            low = ref.lower()
            hwnd = 0
            for prefix in ('hwnd:', ''):
                body = low[len(prefix):] if low.startswith(prefix) else None
                if body is None:
                    continue
                try:
                    hwnd = int(body, 16) if body.startswith('0x') else int(body) if body.isdigit() else 0
                except ValueError:
                    hwnd = 0
                if hwnd:
                    break
            if not hwnd:
                hwnd = self._find(low)
        if not w.is_window(hwnd):
            raise ValueError(f'no window {window!r}; call list_windows')
        return hwnd

    def _find(self, low: str) -> int:
        candidates = w.enum_windows()
        if low.startswith('pid:'):
            pid = int(low[4:])
            match = [h for h in candidates if w.window_pid(h)[0] == pid and w.window_text(h)]
        elif low.startswith('process:'):
            name = low[8:]
            match = [h for h in candidates if w.window_text(h) and _proc_name(w.window_pid(h)[0]).lower()
                     in (name, name + '.exe')]
        else:
            if low.startswith('title:'):
                low = low[6:]
            match = [h for h in candidates if low in w.window_text(h).lower()]
        if not match:
            raise ValueError(f'no visible window matches {low!r}; call list_windows')
        return match[0]

    def describe(self, hwnd: int) -> dict:
        pid, _tid = w.window_pid(hwnd)
        token = w.process_token_info(pid)
        info = {
            'hwnd': hwnd, 'title': w.window_text(hwnd), 'class': w.class_name(hwnd), 'pid': pid,
            'process': _proc_name(pid), 'rect': list(w.window_rect(hwnd)),
            'visible': bool(w.user32.IsWindowVisible(hwnd)), 'minimized': bool(w.user32.IsIconic(hwnd)),
            'maximized': bool(w.user32.IsZoomed(hwnd)), 'foreground': w.foreground_window() == hwnd,
            'topmost': w.is_topmost(hwnd), 'elevated': token['elevated'], 'integrity': token['integrity'],
            'cloaked': w.cloak_state(hwnd),
        }
        if info['cloaked'] and info['cloaked'] & w.DWM_CLOAKED_SHELL:
            info['other_virtual_desktop'] = True
        try:
            info['client'] = list(w.client_rect(hwnd))
        except w.WinError:
            pass
        info['controllable'] = self._controllable(token)
        return info

    def _controllable(self, token: dict) -> bool:
        if token['integrity'] is None:
            return bool(self.me.get('elevated'))
        return INTEGRITY_RANK.get(token['integrity'], 9) <= INTEGRITY_RANK.get(self.me['integrity'] or 'medium', 2)

    def _mode(self, hwnd: int, mode: str) -> str:
        if mode not in MODES:
            raise ValueError(f'mode must be one of {MODES}')
        if mode == 'auto':
            return 'background' if hwnd else 'foreground'
        if mode == 'background' and not hwnd:
            raise ValueError('background mode needs a window')
        if mode == 'background':
            blocker = w.modal_popup(hwnd)
            if blocker:  # posted input reaches a disabled window and would bypass the app's dialog
                raise ValueError(f'window {hwnd} is blocked by modal popup {blocker} ({w.window_text(blocker)!r}): '
                                 f'answer it first (find_elements(window={blocker}) or window={blocker})')
        return mode

    def _frame(self, hwnd: int) -> Frame:
        return self.frames.get(hwnd) or Frame()

    def _screen_point(self, hwnd: int, x: float, y: float) -> tuple[int, int]:
        """Frame coordinates of a target to real screen coordinates."""
        rx, ry = self._frame(hwnd).to_real(x, y)
        if hwnd:
            cl, ct, _cw, _ch = w.client_rect(hwnd)
            f = w.window_dpi_factor(hwnd)
            return cl + round(rx / f), ct + round(ry / f)
        return rx, ry

    def _client_point(self, hwnd: int, x: float, y: float) -> tuple[int, int]:
        """Frame coordinates to the window's logical client coordinates (what its messages use)."""
        return self._frame(hwnd).to_real(x, y)

    @staticmethod
    def _child_at(hwnd: int, cx: int, cy: int) -> tuple[int, int, int]:
        """Innermost child under a logical client point, and the point in that child's logical coordinates."""
        f = w.window_dpi_factor(hwnd)
        target, px, py = w.deepest_child(hwnd, round(cx / f), round(cy / f))
        return target, round(px * f), round(py * f)

    @staticmethod
    def _capture_client(hwnd: int, method: str = 'auto'):
        """The client area as a PIL image in the window's logical pixels, and the method used."""
        from PIL import Image

        cl, ct, cw, ch = w.client_rect(hwnd)
        f = w.window_dpi_factor(hwnd)
        lw, lh = max(1, round(cw * f)), max(1, round(ch * f))
        if method in ('auto', 'printwindow'):
            raw = w.capture_window(hwnd, lw, lh)
            if method == 'printwindow' or not _all_black(raw):
                return Image.frombuffer('RGB', (lw, lh), raw, 'raw', 'BGRX', 0, 1), 'printwindow'
        raw = w.capture_screen(cl, ct, cw, ch)
        img = Image.frombuffer('RGB', (cw, ch), raw, 'raw', 'BGRX', 0, 1)
        if (lw, lh) != (cw, ch):
            img = img.resize((lw, lh), Image.LANCZOS)
        return img, 'screen'

    def _prepare_foreground(self, hwnd: int):
        if hwnd and not w.focus_window(hwnd):
            raise w.WinError(f'could not bring window {hwnd} to the foreground; try mode="background" or '
                             'window_action(action="focus")')

    # -- screenshots ----------------------------------------------------------------
    def screenshot(self, window=None, monitor: int | None = None, max_size: int = 1568, fmt: str = 'png',
                   method: str = 'auto') -> tuple[bytes, dict]:
        from PIL import Image

        hwnd = self.resolve(window)
        with self.lock:
            if hwnd:
                if w.user32.IsIconic(hwnd):
                    raise w.WinError('the window is minimized and cannot be captured; restore it with '
                                     'window_action(action="show_noactivate") to keep focus where it is')
                img, used = self._capture_client(hwnd, method)
                real = Frame(0, 0, img.width, img.height)
            else:
                m = None if monitor == -1 else _pick(w.monitors(), monitor or 0)
                if m is None:
                    vl, vt, vw, vh = w.virtual_screen()
                    real = Frame(vl, vt, vw, vh)
                else:
                    real = Frame(m.left, m.top, m.width, m.height)
                raw = w.capture_screen(real.left, real.top, real.width, real.height)
                used = 'screen'
                img = Image.frombuffer('RGB', (real.width, real.height), raw, 'raw', 'BGRX', 0, 1)
            scale = _fit_scale(real.width, real.height, max_size)
            if scale < 1:
                img = img.resize((max(1, round(real.width * scale)), max(1, round(real.height * scale))),
                                 Image.LANCZOS)
                scale = img.width / real.width
            real.scale = scale
            self.frames[hwnd] = real
        data = _encode(img, fmt)
        info = {'target': 'screen' if not hwnd else f'window {hwnd}', 'image_size': [img.width, img.height],
                'real_size': [real.width, real.height], 'scale': round(scale, 4), 'method': used}
        if hwnd:
            info['window'] = {'hwnd': hwnd, 'title': w.window_text(hwnd)}
            popups = w.owned_popups(hwnd)
            if popups:
                # A window capture shows only this window: list the dialogs on top of it, which the image lacks.
                info['popups'] = []
                for p in popups[:3]:
                    entry = w.popup_info(p)
                    pl, pt, pw, ph = w.window_rect(p)
                    entry['rect'] = self.screen_rect_to_frame(hwnd, pl, pt, pl + pw, pt + ph)
                    info['popups'].append(entry)
                info['popup_note'] = ('popups owned by this window are open and not in this image; rects are in '
                                      'this frame. screenshot(window=<popup window>) or find_elements to see them.')
                if w.modal_popup(hwnd):
                    info['popup_note'] += ' The window is blocked by a modal popup.'
            note = w.cloaked_note(hwnd)
            if note:
                info['cloaked_note'] = note
            f = w.window_dpi_factor(hwnd)
            if abs(f - 1) > 0.01:
                info['dpi_virtualized'] = f'DPI-unaware window: real_size is its logical size ({round(1 / f, 2)}x on screen)'
        else:
            info['origin'] = [real.left, real.top]
            cx, cy = w.cursor_pos()
            if real.left <= cx < real.left + real.width and real.top <= cy < real.top + real.height:
                info['cursor'] = list(real.to_image(cx, cy))
        return data, info

    def zoom(self, region: list[float], window=None, max_size: int = 1568, fmt: str = 'png') -> tuple[bytes, dict]:
        """Capture [x, y, width, height] of the target's current frame at full detail. The frame is not changed."""
        from PIL import Image

        hwnd = self.resolve(window)
        x, y, rw, rh = region
        frame = self._frame(hwnd)
        lx, ty = frame.to_real(x, y)
        rx, by = frame.to_real(x + rw, y + rh)
        if hwnd:
            img = self._capture_client(hwnd)[0].crop((lx, ty, rx, by))
        else:
            raw = w.capture_screen(lx, ty, rx - lx, by - ty)
            img = Image.frombuffer('RGB', (rx - lx, by - ty), raw, 'raw', 'BGRX', 0, 1)
        scale = _fit_scale(img.width, img.height, max_size)
        if scale < 1:
            img = img.resize((max(1, round(img.width * scale)), max(1, round(img.height * scale))), Image.LANCZOS)
        return _encode(img, fmt), {'region': region, 'real_region': [lx, ty, rx - lx, by - ty],
                                   'image_size': [img.width, img.height]}

    # -- mouse ------------------------------------------------------------------------
    def click(self, x=None, y=None, button='left', clicks=1, window=None, mode='auto', modifiers=None) -> dict:
        if button not in ('left', 'right', 'middle'):
            raise ValueError('button must be left, right or middle')
        hwnd = self.resolve(window)
        mode = self._mode(hwnd, mode)
        mods = w.parse_keys(modifiers) if modifiers else []
        with self.lock:
            if mode == 'background':
                if x is None or y is None:
                    raise ValueError('background clicks need x and y')
                cx, cy = self._client_point(hwnd, x, y)
                target, tx, ty = self._child_at(hwnd, cx, cy)
                down, up, dbl, mk = w.BUTTON_MSGS[button]
                mk |= (0x4 if 0x10 in mods else 0) | (0x8 if 0x11 in mods else 0)
                lp = w.make_lparam(tx, ty)
                _post(target, w.WM_MOUSEMOVE, 0, lp)
                for i in range(clicks):
                    _post(target, dbl if i % 2 == 1 else down, mk, lp)
                    _post(target, up, mk & ~w.BUTTON_MSGS[button][3], lp)
                time.sleep(0.05)  # posted input is async; let focus changes land before the next action
                return {'mode': mode, 'hwnd': hwnd, 'control': target, 'control_class': w.class_name(target),
                        'client_point': [cx, cy]}
            self._prepare_foreground(hwnd)
            if x is not None and y is not None:
                _move_and_hover(*self._screen_point(hwnd, x, y))
            sx, sy = w.cursor_pos()
            for vk in mods:
                w._send_inputs([w._key_input(vk, False)])
                time.sleep(w.CHORD_GAP)
            try:
                for i in range(clicks):
                    w.mouse_button(button, True)
                    # Stay down long enough for apps that poll the button each frame; a double click
                    # keeps both clicks well inside the system double-click time.
                    time.sleep(w.KEY_HOLD if clicks == 1 else 0.03)
                    w.mouse_button(button, False)
                    if i + 1 < clicks:
                        time.sleep(0.04)
            finally:
                w._send_inputs([w._key_input(vk, True) for vk in reversed(mods)])
            return {'mode': mode, 'screen_point': [sx, sy]}

    def mouse_move(self, x, y, window=None, mode='auto') -> dict:
        hwnd = self.resolve(window)
        mode = self._mode(hwnd, mode)
        with self.lock:
            if mode == 'background':
                cx, cy = self._client_point(hwnd, x, y)
                held = self.held.get(hwnd)
                if held:  # a button is down: keep moving inside the control that got the press
                    target, dx, dy = held['control'], held['dx'], held['dy']
                    _post(target, w.WM_MOUSEMOVE, self._held_mk(hwnd), w.make_lparam(cx + dx, cy + dy))
                    return {'mode': mode, 'control': target, 'buttons_down': sorted(held['buttons'])}
                target, tx, ty = self._child_at(hwnd, cx, cy)
                _post(target, w.WM_MOUSEMOVE, 0, w.make_lparam(tx, ty))
                return {'mode': mode, 'control': target}
            self._prepare_foreground(hwnd)
            sx, sy = self._screen_point(hwnd, x, y)
            if self.held.get(0):  # dragging with real input: glide so the app sees the motion
                _glide(w.cursor_pos(), (sx, sy), 0.15)
            else:
                w.mouse_move(sx, sy)
            return {'mode': mode, 'screen_point': [sx, sy]}

    def _held_mk(self, key: int) -> int:
        held = self.held.get(key)
        return sum(w.BUTTON_MSGS[b][3] for b in held['buttons']) if held else 0

    def mouse_button(self, action: str, button='left', x=None, y=None, window=None, mode='auto') -> dict:
        """Press (action='down') or release (action='up') a button, for custom drags."""
        if button not in w.BUTTON_MSGS:
            raise ValueError('button must be left, right or middle')
        hwnd = self.resolve(window)
        mode = self._mode(hwnd, mode)
        down_msg, up_msg, _dbl, flag = w.BUTTON_MSGS[button]
        with self.lock:
            if mode == 'background':
                if x is None or y is None:
                    raise ValueError('background mouse_down/up need x and y')
                cx, cy = self._client_point(hwnd, x, y)
                held = self.held.get(hwnd)
                if action == 'down':
                    if not held:
                        target, tx, ty = self._child_at(hwnd, cx, cy)
                        held = self.held[hwnd] = {'control': target, 'dx': tx - cx, 'dy': ty - cy, 'buttons': set()}
                    held['buttons'].add(button)
                    target, lp = held['control'], w.make_lparam(cx + held['dx'], cy + held['dy'])
                    _post(target, w.WM_MOUSEMOVE, self._held_mk(hwnd) & ~flag, lp)
                    _post(target, down_msg, self._held_mk(hwnd), lp)
                else:
                    if held:
                        held['buttons'].discard(button)
                        target, lp = held['control'], w.make_lparam(cx + held['dx'], cy + held['dy'])
                        _post(target, w.WM_MOUSEMOVE, self._held_mk(hwnd) | flag, lp)
                        _post(target, up_msg, self._held_mk(hwnd), lp)
                        if not held['buttons']:
                            del self.held[hwnd]
                    else:
                        target, tx, ty = self._child_at(hwnd, cx, cy)
                        _post(target, up_msg, 0, w.make_lparam(tx, ty))
                return {'mode': mode, 'control': target}
            self._prepare_foreground(hwnd)
            if x is not None and y is not None:
                sx, sy = self._screen_point(hwnd, x, y)
                if action == 'up' and self.held.get(0):
                    _glide(w.cursor_pos(), (sx, sy), 0.15)
                    _hover(sx, sy)
                else:
                    w.mouse_move(sx, sy)
            if action == 'down':
                time.sleep(0.03)
                w.mouse_button(button, True)
                self.held.setdefault(0, {'buttons': set()})['buttons'].add(button)
            else:
                w.mouse_button(button, False)
                held = self.held.get(0)
                if held:
                    held['buttons'].discard(button)
                    if not held['buttons']:
                        del self.held[0]
            return {'mode': mode, 'screen_point': list(w.cursor_pos())}

    def drag(self, start_x, start_y, x, y, button='left', window=None, mode='auto', duration=0.6,
             modifiers=None, hold=0.15) -> dict:
        """Press at the start point, move to the end point and release.

        auto mode uses real input (foreground) even for a window: drag and drop between controls or
        windows (OLE, DragDetect, Explorer, Chromium) reads the real mouse state and ignores posted
        messages. mode="background" posts the drag to the control under the start point. That works
        only where the app takes the button state from the message (many games, custom-drawn views).
        It fails where the app calls SetCapture (Windows drops a background capture because the real
        button is up: common-control sliders stop early), runs a modal loop on the real mouse (scroll
        bars, title bars) or checks GetKeyState (Tk)."""
        if button not in w.BUTTON_MSGS:
            raise ValueError('button must be left, right or middle')
        hwnd = self.resolve(window)
        mode = 'foreground' if mode == 'auto' else self._mode(hwnd, mode)
        mods = w.parse_keys(modifiers) if modifiers else []
        duration = max(0.05, float(duration))
        down_msg, up_msg, _dbl, flag = w.BUTTON_MSGS[button]
        with self.lock:
            if mode == 'background':
                p0 = self._client_point(hwnd, start_x, start_y)
                p1 = self._client_point(hwnd, x, y)
                target, tx, ty = self._child_at(hwnd, *p0)
                # Keep the whole drag in the control that got the press, like mouse capture would.
                dx, dy = tx - p0[0], ty - p0[1]
                mk = flag | (0x4 if 0x10 in mods else 0) | (0x8 if 0x11 in mods else 0)

                def at(px, py):
                    return w.make_lparam(round(px) + dx, round(py) + dy)

                _post(target, w.WM_MOUSEMOVE, mk & ~flag, at(*p0))
                _post(target, down_msg, mk, at(*p0))
                time.sleep(hold)
                for px, py in _path(p0, p1, duration):
                    _post(target, w.WM_MOUSEMOVE, mk, at(px, py))
                    time.sleep(_STEP)
                for px, py in _jitter(p1):
                    _post(target, w.WM_MOUSEMOVE, mk, at(px, py))
                    time.sleep(0.03)
                _post(target, up_msg, mk & ~flag, at(*p1))
                time.sleep(0.05)
                return {'mode': mode, 'control': target, 'control_class': w.class_name(target),
                        'from': list(p0), 'to': list(p1)}
            self._prepare_foreground(hwnd)
            s0 = self._screen_point(hwnd, start_x, start_y)
            s1 = self._screen_point(hwnd, x, y)
            w.mouse_move(*s0)
            time.sleep(0.05)  # let the app see the hover before the press
            w._send_inputs([w._key_input(vk, False) for vk in mods])
            pressed = False
            try:
                w.mouse_button(button, True)
                pressed = True
                time.sleep(hold)  # press-and-hold: many controls start a drag only after a short hold
                _glide(s0, s1, duration)
                _hover(*s1)  # drop targets (OLE DragOver) need a few moves over them before the drop
            finally:
                if pressed:
                    w.mouse_button(button, False)
                w._send_inputs([w._key_input(vk, True) for vk in reversed(mods)])
            time.sleep(0.05)
            end = w.cursor_pos()
            out = {'mode': mode, 'from': list(s0), 'to': list(s1)}
            if abs(end[0] - s1[0]) > 2 or abs(end[1] - s1[1]) > 2:
                out['warning'] = f'the cursor ended at {list(end)}, not at the target'
            return out

    def _wheel_point(self, hwnd, region):
        """Choose an exposed point inside the caller's [x, y, width, height], in screenshot pixels."""
        if len(region) != 4 or not all(math.isfinite(v) for v in region):
            raise ValueError('region must be [x, y, width, height]')
        x, y, width, height = region
        cl, ct, cw, ch = rect = w.client_rect(hwnd)
        frame = self._frame(hwnd)
        if (not w.user32.IsWindowVisible(hwnd) or w.user32.IsIconic(hwnd)
                or w.cloak_state(hwnd) != 0 or w.window_dpi_factor(hwnd) != 1
                or (frame.width and (cw, ch) != (frame.width, frame.height))):
            raise ValueError('region needs a visible, DPI-aware window with unchanged client size')
        if not (0 <= x < x + width <= round(cw * frame.scale)
                and 0 <= y < y + height <= round(ch * frame.scale)):
            raise ValueError('region must fit inside the window frame')
        # Centre first. Never guess across a pane boundary or move the mouse.
        offsets = (0.5, 0.25, 0.75, 0.1, 0.9, 0.03, 0.97)
        for ux, uy in sorted(((i, j) for i in offsets for j in offsets),
                             key=lambda p: (p[0] - .5)**2 + (p[1] - .5)**2):
            px, py = math.floor(x + width * ux), math.floor(y + height * uy)
            if x <= px < x + width and y <= py < y + height:
                cx, cy = frame.to_real(px, py)
                if (0 <= cx < cw and 0 <= cy < ch and w.wheel_hits(hwnd, cl + cx, ct + cy)):
                    return px, py, rect
        raise ValueError('no exposed wheel point found in region; nothing posted')

    def scroll(self, x=None, y=None, direction='down', amount=3, window=None, mode='auto', region=None) -> dict:
        if direction not in ('up', 'down', 'left', 'right'):
            raise ValueError('direction must be up, down, left or right')
        hwnd = self.resolve(window)
        mode = self._mode(hwnd, mode)
        if region is not None and (mode != 'background' or x is not None or y is not None or amount != 1):
            raise ValueError('region requires background mode, amount=1 and no x/y')
        delta = 120 * int(amount) * (1 if direction in ('up', 'right') else -1)
        vertical = direction in ('up', 'down')
        with self.lock:
            if mode == 'background':
                if region is not None:
                    x, y, rect = self._wheel_point(hwnd, region)
                if x is None or y is None:
                    raise ValueError('background scroll needs x and y')
                cx, cy = self._client_point(hwnd, x, y)
                target, _tx, _ty = self._child_at(hwnd, cx, cy)
                cl, ct, _cw, _ch = w.client_rect(hwnd)
                f = w.window_dpi_factor(hwnd)
                if region is not None and (rect != (cl, ct, _cw, _ch) or f != 1
                                           or not w.wheel_hits(hwnd, cl + cx, ct + cy)):
                    raise ValueError('window or hit target changed; nothing posted')
                lp = w.make_lparam(round(cl * f) + cx, round(ct * f) + cy)  # wheel messages carry screen coordinates
                for _ in range(int(amount)):
                    step = 120 if delta > 0 else -120
                    _post(target, w.WM_MOUSEWHEEL if vertical else w.WM_MOUSEHWHEEL, (step & 0xFFFF) << 16, lp)
                out = {'mode': mode, 'control': target}
                if region is not None:
                    out['point'] = [x, y]
                if w.class_name(hwnd).startswith('Chrome_WidgetWin'):
                    out['note'] = ('Wheel posted. Chromium can ignore a covered point. Check the intended pane '
                                   'before more input. Use region with amount=1 to sample exposed points, or '
                                   'focused_element for a focused pane. Plain pagedown follows focus.')
                return out
            self._prepare_foreground(hwnd)
            if x is not None and y is not None:
                _move_and_hover(*self._screen_point(hwnd, x, y))
            # One wheel event per notch: many apps and games count events, not the delta.
            step = 120 if delta > 0 else -120
            for i in range(int(amount)):
                if i:
                    time.sleep(0.02)
                w.mouse_wheel(dy=step if vertical else 0, dx=0 if vertical else step)
            return {'mode': mode, 'screen_point': list(w.cursor_pos())}

    def screen_to_frame(self, hwnd: int, sx: int, sy: int) -> tuple[int, int]:
        """Physical screen pixels to the target's screenshot frame (client pixels before any screenshot)."""
        if not hwnd:
            return self._frame(0).to_image(sx, sy)
        cl, ct, _cw, _ch = w.client_rect(hwnd)
        f = w.window_dpi_factor(hwnd)
        return self._frame(hwnd).to_image(round((sx - cl) * f), round((sy - ct) * f))

    def screen_rect_to_frame(self, hwnd: int, left: int, top: int, right: int, bottom: int) -> list[int]:
        x0, y0 = self.screen_to_frame(hwnd, left, top)
        x1, y1 = self.screen_to_frame(hwnd, right, bottom)
        return [x0, y0, x1 - x0, y1 - y0]

    def frame_note(self, hwnd: int) -> str:
        if hwnd in self.frames:
            return 'rects are [x, y, w, h] in this window\'s latest screenshot frame (usable with click)'
        return ('rects are [x, y, w, h] in client pixels; take a screenshot of the window before clicking '
                'by coordinates (it sets the frame)')

    def cursor_position(self, window=None) -> dict:
        hwnd = self.resolve(window)
        sx, sy = w.cursor_pos()
        if hwnd:
            cl, ct, _cw, _ch = w.client_rect(hwnd)
            f = w.window_dpi_factor(hwnd)
            ix, iy = self._frame(hwnd).to_image(round((sx - cl) * f), round((sy - ct) * f))
        else:
            ix, iy = self._frame(0).to_image(sx, sy)
        return {'x': ix, 'y': iy, 'screen': [sx, sy]}

    # -- keyboard ---------------------------------------------------------------------
    def type_text(self, text: str, window=None, mode='auto', control: int | None = None) -> dict:
        hwnd = self.resolve(window)
        mode = self._mode(hwnd, mode)
        with self.lock:
            if mode == 'background':
                target = control or w.focused_control(hwnd)
                # RichEdit-based editors (Windows 11 Notepad) ignore a posted '\r' character: the lines ran
                # together. They get Enter as the key itself (TranslateMessage makes the '\r' from it). Others
                # keep the '\r' character: a posted Enter key goes through the app's IsDialogMessage, which
                # presses a dialog's default button instead of breaking the line.
                rich = 'richedit' in w.class_name(target).lower()
                for ch in text.replace('\r\n', '\n'):
                    if ch == '\n' and rich:
                        _post(target, w.WM_KEYDOWN, 0x0D, w.key_lparam(0x0D, False))
                        _post(target, w.WM_KEYUP, 0x0D, w.key_lparam(0x0D, True))
                        continue
                    for unit in w._utf16('\r' if ch == '\n' else ch):
                        _post(target, w.WM_CHAR, unit, 1)
                return {'mode': mode, 'control': target, 'control_class': w.class_name(target), 'chars': len(text)}
            self._prepare_foreground(hwnd)
            fg = w.foreground_window()
            focus = w.focused_control(fg) if fg else 0
            paced = w.needs_paced_typing(focus)
            w.type_unicode(text, focus, paced)
            return {'mode': mode, 'chars': len(text), 'control_class': w.class_name(focus) if focus else None,
                    'paced': paced}

    def key(self, keys: str, repeat: int = 1, hold: float = 0.0, window=None, mode='auto',
            control: int | None = None) -> dict:
        hwnd = self.resolve(window)
        mode = self._mode(hwnd, mode)
        repeat = max(1, min(100, int(repeat)))
        with self.lock:
            if mode == 'background':
                vks = w.parse_keys(keys)
                target = control or w.focused_control(hwnd)
                alt = 0x12 in vks or 0xA4 in vks or 0xA5 in vks
                down_msg, up_msg = (w.WM_SYSKEYDOWN, w.WM_SYSKEYUP) if alt else (w.WM_KEYDOWN, w.WM_KEYUP)
                for _ in range(repeat):
                    for vk in vks:
                        _post(target, down_msg, vk, w.key_lparam(vk, False, alt))
                    if hold:
                        time.sleep(hold)
                    for vk in reversed(vks):
                        _post(target, up_msg, vk, w.key_lparam(vk, True, alt))
                note = ('modifier keys are only posted as messages; apps that read the live keyboard state '
                        'ignore them in background mode') if any(vk in w.MODIFIER_VKS for vk in vks) else None
                out = {'mode': mode, 'control': target, 'control_class': w.class_name(target)}
                if note:
                    out['note'] = note
                return out
            self._prepare_foreground(hwnd)
            w.key_events(w.parse_keys(keys), repeat, hold)
            return {'mode': mode}

    def set_text(self, text: str, window=None, control: int | None = None) -> dict:
        """Replace a control's whole text with WM_SETTEXT (edit boxes, labels). Works in the background."""
        hwnd = self.resolve(window)
        if not hwnd:
            raise ValueError('set_text needs a window')
        target = control or w.focused_control(hwnd)
        if w.is_combo(target):  # the focus is reported on the combo, not its edit
            target = w.combo_edit(target) or target
        ok = w.set_edit_text(target, text)
        return {'control': target, 'control_class': w.class_name(target), 'ok': bool(ok)}

    # -- windows ----------------------------------------------------------------------
    def list_windows(self, query: str | None = None, include_hidden: bool = False) -> list[dict]:
        out = []
        q = (query or '').lower()
        for hwnd in w.enum_windows(include_hidden):
            title = w.window_text(hwnd)
            if not title and not include_hidden:
                continue
            if w.user32.GetWindowLongPtrW(hwnd, w.GWL_EXSTYLE) & w.WS_EX_TOOLWINDOW and not include_hidden:
                continue
            if q:
                pid = w.window_pid(hwnd)[0]
                if q not in title.lower() and q not in _proc_name(pid).lower() and q not in w.class_name(hwnd).lower():
                    continue
            out.append(self.describe(hwnd))
        return out

    def list_controls(self, window, max_items: int = 300) -> list[dict]:
        hwnd = self.resolve(window)
        frame = self._frame(hwnd)
        cl, ct, _cw, _ch = w.client_rect(hwnd)
        f = w.window_dpi_factor(hwnd)
        out = []
        for child in w.enum_children(hwnd)[:max_items]:
            l, t, cw, ch = w.window_rect(child)
            x0, y0 = frame.to_image(round((l - cl) * f), round((t - ct) * f))
            x1, y1 = frame.to_image(round((l - cl + cw) * f), round((t - ct + ch) * f))
            out.append({'control': child, 'class': w.class_name(child), 'text': w.control_text(child, 200),
                        'visible': bool(w.user32.IsWindowVisible(child)),
                        'enabled': bool(w.user32.IsWindowEnabled(child)), 'rect': [x0, y0, x1 - x0, y1 - y0]})
        return out

    def window_action(self, window, action: str, x=None, y=None, width=None, height=None) -> dict:
        hwnd = self.resolve(window)
        if action == 'focus':
            ok = w.focus_window(hwnd)
            if not ok:
                raise w.WinError('Windows refused to bring the window to the foreground')
        elif action in w.SW:
            w.show_window(hwnd, action)
        elif action == 'close':
            _post(hwnd, w.WM_CLOSE)
        elif action in ('move', 'resize', 'move_resize'):
            w.set_window_pos(hwnd, x, y, width, height)
        elif action in ('topmost', 'not_topmost'):
            w.set_window_pos(hwnd, topmost=action == 'topmost')
        else:
            raise ValueError('action must be focus, minimize, maximize, restore, show, show_noactivate, hide, '
                             'close, move, resize, move_resize, topmost or not_topmost')
        time.sleep(0.05)
        if action in ('move', 'resize', 'move_resize', 'maximize', 'restore'):
            self.frames.pop(hwnd, None)  # the client size changed; the next screenshot sets a new frame
        return self.describe(hwnd) if w.is_window(hwnd) else {'hwnd': hwnd, 'closed': True}

    # -- status ---------------------------------------------------------------------------
    def status(self) -> dict:
        import getpass
        import os
        import sys
        fg = w.foreground_window()
        return {
            'user': getpass.getuser(), 'pid': os.getpid(), 'python': sys.executable,
            'elevated': self.me['elevated'], 'integrity': self.me['integrity'], 'admin': w.is_admin(),
            'session_id': w.session_id(),
            'monitors': [m.as_dict() for m in w.monitors()], 'virtual_screen': list(w.virtual_screen()),
            'cursor': list(w.cursor_pos()),
            'foreground': self.describe(fg) if fg else None,
            'admin_mode': _admin_mode(),
            'note': None if self.me['elevated'] else
            'Not elevated: windows of elevated apps (controllable=false) cannot receive input, and run_command '
            'runs without admin rights. run_command(admin=True) follows admin_mode: off refuses, prompt asks the '
            'user with UAC. Only the user can change admin_mode (ok-use setup --admin).',
        }


def _admin_mode() -> str:
    from . import admin
    return admin.mode()


_STEP = 1 / 120  # seconds between drag moves


def _drag_threshold() -> int:
    """Pixels the mouse must move with a button down before Windows (DragDetect, OLE) calls it a drag."""
    return max(w.user32.GetSystemMetrics(68), w.user32.GetSystemMetrics(69), 4)  # SM_CXDRAG, SM_CYDRAG


def _path(p0, p1, duration: float):
    """Points from p0 to p1: first a step just past the drag threshold, then an eased glide."""
    import math
    (x0, y0), (x1, y1) = p0, p1
    dist = math.hypot(x1 - x0, y1 - y0)
    if dist < 1:
        return [p1]
    points = []
    nudge = _drag_threshold() + 2
    if dist > nudge * 2:  # cross the drag threshold early and slowly, like a hand does
        for i in (1, 2, 3):
            f = nudge * i / 3 / dist
            points.append((x0 + (x1 - x0) * f, y0 + (y1 - y0) * f))
    start = nudge / dist if dist > nudge * 2 else 0
    steps = max(4, min(240, int(duration / _STEP)))
    for i in range(1, steps + 1):
        t = i / steps
        e = start + (1 - start) * (t * t * (3 - 2 * t))  # smoothstep: slow start and end
        points.append((x0 + (x1 - x0) * e, y0 + (y1 - y0) * e))
    return points


def _jitter(p):
    """A few moves around the end point, then exactly on it, so drop targets register the hover."""
    x, y = p
    return [(x + 1, y), (x, y + 1), (x - 1, y), (x, y), (x, y)]


def _glide(s0, s1, duration: float):
    """Move the real cursor from s0 to s1 along _path."""
    for px, py in _path(s0, s1, duration):
        w.mouse_move(round(px), round(py))
        time.sleep(_STEP)


def _move_and_hover(x: int, y: int):
    """Move the real cursor to (x, y) and give the app a moment to see the hover before a press or wheel."""
    if w.cursor_pos() != (x, y):
        w.mouse_move(x, y)
        time.sleep(0.03)


def _hover(x: int, y: int):
    for px, py in _jitter((x, y)):
        w.mouse_move(round(px), round(py))
        time.sleep(0.03)


def _post(hwnd, msg, wparam=0, lparam=0):
    try:
        w.post(hwnd, msg, wparam, lparam)
    except w.WinError as e:
        if '(5)' in str(e):
            raise w.WinError('access denied posting to the window (UIPI): it belongs to an elevated process. '
                             'Run this server elevated (--elevate).') from e
        raise


def _proc_name(pid: int) -> str:
    try:
        return psutil.Process(pid).name()
    except (psutil.Error, ValueError):
        return ''


def _pick(mons, index: int):
    if not 0 <= index < len(mons):
        raise ValueError(f'monitor must be 0..{len(mons) - 1} (or -1 for all); see list_monitors')
    return mons[index]


def _fit_scale(width: int, height: int, max_size: int) -> float:
    if not max_size or max_size <= 0:
        return 1.0
    return min(1.0, max_size / max(width, height), math.sqrt(MAX_PIXELS / (width * height)))


def _all_black(raw: bytes) -> bool:
    # Sample instead of scanning everything; PrintWindow failures produce a fully black bitmap.
    step = max(4, (len(raw) // 4 // 4096) * 4)
    return not any(raw[i] | raw[i + 1] | raw[i + 2] for i in range(0, len(raw) - 3, step))


def _encode(img, fmt: str) -> bytes:
    buf = io.BytesIO()
    fmt = fmt.lower()
    if fmt in ('jpg', 'jpeg'):
        img.save(buf, 'JPEG', quality=80)
    elif fmt == 'webp':
        img.save(buf, 'WEBP', quality=80)
    else:
        img.save(buf, 'PNG', optimize=False, compress_level=6)
    return buf.getvalue()
