"""The backend starts at normal priority on the fast cores, then returns to below normal after its first page."""
import os
import subprocess
import sys
import unittest

HERE = os.path.dirname(__file__)
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import cli  # noqa: E402


class FakeTimer:
    def __init__(self, seconds, fn):
        self.seconds = seconds
        self.fn = fn
        self.daemon = False
        self.started = False
        self.cancelled = False

    def start(self):
        self.started = True

    def cancel(self):
        self.cancelled = True

    def fire(self):
        self.fn()


class StartupPriorityTests(unittest.TestCase):
    def make(self):
        calls = {"boost": 0, "rest": 0}
        timers = []

        def factory(seconds, fn):
            timer = FakeTimer(seconds, fn)
            timers.append(timer)
            return timer

        priority = cli.StartupPriority(timer_factory=factory,
                                      boost=lambda: calls.__setitem__("boost", calls["boost"] + 1),
                                      rest=lambda: calls.__setitem__("rest", calls["rest"] + 1))
        return priority, calls, timers

    def test_start_boosts_and_arms_the_two_minute_limit(self):
        priority, calls, timers = self.make()
        self.assertIs(priority.start(), priority)
        self.assertEqual(calls, {"boost": 1, "rest": 0})
        self.assertEqual(len(timers), 1)
        self.assertEqual(timers[0].seconds, 120)
        self.assertTrue(timers[0].daemon)
        self.assertTrue(timers[0].started)

    def test_first_answer_returns_to_below_normal_once(self):
        priority, calls, timers = self.make()
        priority.start()
        self.assertTrue(priority.answered())
        self.assertEqual(calls, {"boost": 1, "rest": 1})
        self.assertTrue(timers[0].cancelled)
        self.assertFalse(priority.answered())
        self.assertEqual(calls["rest"], 1)

    def test_two_minute_limit_returns_to_below_normal_once(self):
        priority, calls, timers = self.make()
        priority.start()
        timers[0].fire()
        self.assertEqual(calls["rest"], 1)
        self.assertFalse(priority.answered())
        self.assertEqual(calls["rest"], 1)

    @unittest.skipUnless(os.name == "nt", "Windows only")
    def test_priority_classes_on_windows(self):
        code = ("import cli, ctypes; k=ctypes.windll.kernel32; cli.dashboard_priority(); "
                "print(k.GetPriorityClass(ctypes.c_void_p(-1))); cli.rest_priority(); "
                "print(k.GetPriorityClass(ctypes.c_void_p(-1)))")
        out = subprocess.run([sys.executable, "-u", "-c", code], cwd=HERE, capture_output=True, text=True, check=True)
        self.assertEqual(out.stdout.split(), ["32", "16384"], out.stderr)


if __name__ == "__main__":
    unittest.main()
