"""No console windows from Fletchery's children, and stepping aside while a listed game runs (2026-11-16).
No agents or network."""
import os
import subprocess
import sys
import unittest
from unittest.mock import patch

import nowindow


class FlagTests(unittest.TestCase):
    def test_no_window_is_added_unless_a_console_was_asked_for(self):
        self.assertEqual(nowindow.flags_for(0), nowindow.CREATE_NO_WINDOW | nowindow.BELOW_NORMAL_PRIORITY)
        self.assertEqual(nowindow.flags_for(0x00004000), 0x00004000 | nowindow.CREATE_NO_WINDOW)   # below normal kept
        self.assertEqual(nowindow.flags_for(0x00000010), 0x00000010 | nowindow.BELOW_NORMAL_PRIORITY)
        self.assertEqual(nowindow.flags_for(0x00000008 | 0x200), 0x00000008 | 0x200 | nowindow.BELOW_NORMAL_PRIORITY)

    def test_explicit_child_priority_is_preserved(self):
        for priority in (0x20, 0x40, 0x80, 0x100, 0x4000, 0x8000):
            with self.subTest(priority=priority):
                self.assertEqual(nowindow.flags_for(priority), priority | nowindow.CREATE_NO_WINDOW)

    @unittest.skipUnless(os.name == "nt", "Windows only")
    def test_backend_is_normal_but_its_children_stay_below_normal(self):
        # Run in another process so this test does not change the test runner's priority.
        code = (
            "import cli, ctypes, subprocess, sys; cli.dashboard_priority(); "
            "print(ctypes.windll.kernel32.GetPriorityClass(ctypes.c_void_p(-1))); "
            "child = subprocess.run([sys.executable, '-c', "
            "'import ctypes; print(ctypes.windll.kernel32.GetPriorityClass(ctypes.c_void_p(-1)))'], "
            "capture_output=True, text=True, check=True); print(child.stdout.strip())"
        )
        result = subprocess.run([sys.executable, '-u', '-c', code], cwd=os.path.dirname(__file__),
                                capture_output=True, text=True, check=True)
        self.assertEqual(result.stdout.split(), ['32', '16384'], result.stderr)

    @unittest.skipUnless(os.name == "nt", "Windows only")
    def test_install_patches_popen_and_children_still_run(self):
        self.assertTrue(nowindow.install())
        self.assertTrue(nowindow.install())   # twice is harmless
        out = subprocess.run([sys.executable, "-c", "print('ok')"], capture_output=True, text=True)
        self.assertEqual(out.stdout.strip(), "ok")

    def test_node_worker_hides_windows_the_same_way(self):
        import node_worker
        if os.name == "nt":
            self.assertTrue(getattr(subprocess.Popen, "_fletchery_no_window", False))
        self.assertEqual(node_worker.CREATE_NO_WINDOW, nowindow.CREATE_NO_WINDOW)


class YieldTests(unittest.TestCase):
    def test_busy_with_names_the_first_listed_program_running(self):
        names = {"wow.exe", "explorer.exe"}
        self.assertEqual(nowindow.busy_with(["Minecraft.exe", "Wow.exe"], names), "Wow.exe")
        self.assertEqual(nowindow.busy_with(["Minecraft.exe"], names), "")
        self.assertEqual(nowindow.busy_with([], names), "")
        self.assertEqual(nowindow.busy_with(None, names), "")

    def test_running_names_sees_this_python(self):
        names = nowindow.running_names()
        if not names:
            self.skipTest("process list unavailable here")
        self.assertIn(os.path.basename(sys.executable).lower(), names)

    def test_node_stats_show_paused_while_a_listed_game_runs(self):
        import node_worker
        cfg = {"heavyLeaseFile": "", "workRoot": "."}
        with patch("node_worker.yield_holder", side_effect=["Wow.exe", ""]):
            st = node_worker.stats({**cfg, "yieldTo": ["Wow.exe"]})
            self.assertNotIn("yield", node_worker.stats({**cfg, "yieldTo": ["no-such-game.exe"]}))
        self.assertTrue(st["paused"])
        self.assertTrue(st["pause_file"])      # counted like a person's pause: the coordinator never sees it free
        self.assertEqual(st["yield"], "Wow.exe")


if __name__ == "__main__":
    unittest.main()
