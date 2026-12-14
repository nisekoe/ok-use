"""Desktop-free regressions for background scrolling (#5)."""
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from ok_use import win32 as w
from ok_use.control import Desktop, Frame
from ok_use.uia import Uia, UiaError


class WheelRegion(unittest.TestCase):
    def setUp(self):
        self.desk = Desktop.__new__(Desktop)
        self.desk.lock = threading.RLock()
        self.desk.frames = {10: Frame(width=400, height=300, scale=.5)}
        self.desk.resolve = Mock(return_value=10)
        self.desk._child_at = Mock(return_value=(11, 0, 0))
        self.enterContext(patch.object(w, 'modal_popup', return_value=0))
        self.enterContext(patch.object(w, 'class_name', return_value='Chrome_WidgetWin_1'))
        self.enterContext(patch.object(w, 'cloak_state', return_value=0))
        self.enterContext(patch.object(w, 'window_dpi_factor', return_value=1))
        self.enterContext(patch.object(w, 'user32')).IsIconic.return_value = False
        self.rect = self.enterContext(patch.object(w, 'client_rect', return_value=(-500, 20, 400, 300)))
        self.hit = self.enterContext(patch.object(w, 'wheel_hits', return_value=True))
        self.post = self.enterContext(patch('ok_use.control._post'))

    def scroll(self, **kw):
        return self.desk.scroll(**dict({'window': 10, 'region': [20, 10, 100, 120], 'amount': 1}, **kw))

    def test_exposed_centre_at_negative_screen_x(self):
        self.assertEqual(self.scroll()['point'], [70, 70])
        self.hit.assert_called_with(10, -360, 160)
        self.post.assert_called_once_with(11, w.WM_MOUSEWHEEL, 0xff88 << 16, w.make_lparam(-360, 160))

    def test_only_samples_within_the_supplied_pane(self):
        def hit(hwnd, x, y):
            self.assertTrue(-460 <= x < -260 and 40 <= y < 280)
            return y >= 236
        self.hit.side_effect = hit
        x, y = self.scroll()['point']
        self.assertTrue(20 <= x < 120 and 108 <= y < 130)
        self.post.assert_called_once()

    def test_no_blind_post_or_fallback(self):
        self.hit.return_value = False
        with self.assertRaisesRegex(ValueError, 'nothing posted'):
            self.scroll()
        self.post.assert_not_called()

    def test_recheck_before_post(self):
        self.hit.side_effect = [True, False]
        with self.assertRaisesRegex(ValueError, 'changed'):
            self.scroll()
        self.post.assert_not_called()

    def test_invalid_or_stale_region(self):
        for kw in ({'region': [-1, 0, 10, 10]}, {'region': [0, 0, 201, 1]}, {'region': [0, 0, 0, 1]},
                   {'region': [1, 2, 3]}, {'region': [1, 1, float('nan'), 1]}, {'mode': 'foreground'},
                   {'amount': 2}, {'x': 1, 'y': 1}):
            with self.subTest(kw=kw), self.assertRaises(ValueError):
                self.scroll(**kw)
        self.rect.return_value = (0, 0, 800, 600)
        with self.assertRaises(ValueError):
            self.scroll()
        self.post.assert_not_called()

    def test_exact_coordinates_keep_existing_behavior(self):
        self.hit.return_value = False
        self.desk.scroll(x=2, y=3, window=10, amount=2)
        self.hit.assert_not_called()
        self.assertEqual(self.post.call_count, 2)


class ScrollKey(unittest.TestCase):
    def setUp(self):
        self.desk = Mock(lock=threading.RLock())
        self.desk.resolve.return_value = 10
        self.desk.key.return_value = {'mode': 'background', 'control': 10}
        self.ui = Uia(self.desk)
        self.el = Mock(CurrentFrameworkId='Chrome', CurrentIsOffscreen=False, CurrentIsEnabled=True,
                       CurrentControlType=50026, CurrentAriaRole='region', CurrentHasKeyboardFocus=True)
        self.el.CurrentBoundingRectangle = SimpleNamespace(left=10, top=10, right=300, bottom=200)
        self.ui.cache['e1'] = self.el, 10
        self.enterContext(patch('ok_use.uia.time.sleep'))
        self.enterContext(patch.object(w, 'class_name', return_value='Chrome_WidgetWin_1'))
        self.enterContext(patch.object(w, 'cloak_state', return_value=0))
        self.enterContext(patch.object(w, 'user32')).IsIconic.return_value = False
        self.focus = self.enterContext(patch.object(w, 'focused_control', return_value=10))

    def run_key(self, positions, **kwargs):
        def read(fn, **kw):
            pos = positions.pop(0) if len(positions) > 1 else positions[0]
            pat = self.el.GetCurrentPattern.return_value.QueryInterface.return_value
            pat.CurrentVerticalScrollPercent, pat.CurrentVerticalViewSize = pos, 20
            return fn(Mock(), Mock())
        self.ui._call = read
        args = dict(window=10, element='e1', direction='down', amount=1, mode='auto')
        return self.ui.scroll_key(**(args | kwargs))

    def test_one_arrow_after_stable_focus(self):
        out = self.run_key([10, 10, 12, 12, 18, 18, 18])
        self.assertEqual((out['before'], out['after'], out['verified']), (10, 18, True))
        self.desk.key.assert_called_once_with('down', window=10, mode='background', control=10)

    def test_mismatch_or_unstable_state_rejected_before_key(self):
        for args in ({'amount': 2}, {'direction': 'left'}, {'mode': 'foreground'}):
            with self.subTest(args=args), self.assertRaises(ValueError):
                self.run_key([20], **args)
        for seq in ([100], [30, 35], [-1]):
            with self.assertRaises(UiaError):
                self.run_key(seq)
        with self.assertRaises(UiaError):
            self.run_key([0], direction='up')
        self.desk.resolve.return_value = 20
        with self.assertRaises(UiaError):
            self.run_key([20])
        self.desk.key.assert_not_called()

    def test_wrong_focus_or_input_field_never_receives_keys(self):
        self.focus.return_value = 0
        with self.assertRaises(UiaError):
            self.run_key([20])
        self.focus.return_value = 10
        for name, value in [('CurrentHasKeyboardFocus', False), ('CurrentControlType', 50004),
                            ('CurrentAriaRole', 'textbox'), ('CurrentIsOffscreen', True)]:
            with self.subTest(name=name), patch.object(self.el, name, value), self.assertRaises(UiaError):
                self.run_key([20])
        self.desk.key.assert_not_called()

    def test_ignored_or_reversed_scroll_reports_already_posted(self):
        for seq in ([10], [10, 10, 5], [10, 10, 15, 13]):
            with self.assertRaisesRegex(UiaError, 'key posted but'):
                self.run_key(seq)
            self.desk.key.assert_called_once()
            self.desk.key.reset_mock()


class ScrollAPI(unittest.TestCase):
    def setUp(self):
        from ok_use.client import Client

        self.desk = self.enterContext(patch('ok_use.control.Desktop')).return_value
        self.desk.scroll.return_value = {'mode': 'background'}
        self.arrow = self.enterContext(patch.object(Uia, 'scroll_key', return_value={'verified': True}))
        self.client = Client(local=True)

    def test_options_reach_their_respective_paths(self):
        args = dict(window=10, amount=1, mode='background')
        self.client.scroll(**args, region=[1, 2, 3, 4])
        self.desk.scroll.assert_called_once_with(None, None, 'down', 1, 10, 'background', [1, 2, 3, 4])
        self.arrow.assert_not_called()
        out = self.client.scroll(**args, focused_element='e1')
        self.arrow.assert_called_once_with(10, 'e1', 'down', 1, 'background')
        self.assertTrue(out['verified'])
        self.desk.scroll.assert_called_once()

    def test_conflicting_targets_are_rejected(self):
        from ok_use.client import ToolError

        for extra in (dict(x=1, y=2), dict(region=[1, 2, 3, 4])):
            with self.assertRaises(ToolError):
                self.client.scroll(window=10, amount=1, focused_element='e1', **extra)
        self.arrow.assert_not_called()
        self.desk.scroll.assert_not_called()
