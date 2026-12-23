"""Runners of a machine that is off (parking.py): python fletchery/test_parking.py"""
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).parent))
from machines import Machines  # noqa: E402
from parking import Parking, own_labels  # noqa: E402

REPO = "example/harbor"


def labels(*own):
    return [{"name": n, "type": "read-only"} for n in ("self-hosted", "Windows", "X64")] + [{"name": n, "type": "custom"} for n in own]


class GitHub:
    """The runners' labels as GitHub keeps them."""
    def __init__(self, **runners):
        self.runners = {int(k[1:]): v for k, v in runners.items()}      # r7=["windows-build"]
        self.calls, self.broken, self.before = [], "", lambda method: None

    def api(self, path, method="GET", body=None):
        self.before(method)
        self.calls.append(method)
        if self.broken:
            raise RuntimeError(self.broken)
        runner = int(path.split("/")[-2])
        assert path == f"repos/{REPO}/actions/runners/{runner}/labels", path
        if runner not in self.runners:
            raise RuntimeError(f"gh api {method} {path}: gh: Not Found (HTTP 404)")
        if method == "DELETE":
            self.runners[runner] = []
        elif method == "POST":
            self.runners[runner] += [x for x in body["labels"] if x not in self.runners[runner]]
        return {"labels": labels(*self.runners[runner])}


class ParkingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.m = Machines(self.tmp.name, REPO)
        for name in ("Build-box", "Desk"):
            self.m.add_machine(name)
        self.gh = GitHub(r1=["windows-build", "gpu"], r2=["windows-light"], r3=["windows-build"])
        self.live = SimpleNamespace(reports={"Desk": {"data": {"host": "DESK-HOST"}}}, runners={})
        self.listed(r1="BUILD-BOX-windows-build", r2="Build-box-light", r3="DESK-HOST-windows-build")
        self.log = []
        self.p = self.parking()

    def tearDown(self):
        self.tmp.cleanup()

    def parking(self):
        return Parking(self.gh, self.log.append, lambda: self.m, lambda: self.live)

    def listed(self, **names):
        self.live.runners = {REPO: [{"id": int(k[1:]), "name": n, "labels": labels(*self.gh.runners.get(int(k[1:]), []))} for k, n in names.items()]}

    def test_nothing_is_asked_while_no_machine_is_off(self):
        self.p.tick()
        self.assertEqual((self.gh.calls, self.p.says(), self.p.labels()), ([], {}, {}))

    def test_off_takes_the_labels_and_on_gives_them_back(self):
        self.m.set_off("Build-box", True)
        self.assertEqual(self.p.says()["Build-box"]["state"], "working")
        self.p.tick()
        self.assertEqual(self.gh.runners, {1: [], 2: [], 3: ["windows-build"]}, "the other machine keeps its own")
        self.assertEqual(self.p.labels(), {1: ["windows-build", "gpu"], 2: ["windows-light"]})
        said = self.p.says()["Build-box"]
        self.assertEqual(said["state"], "stopped")
        self.assertIn("nothing but self-hosted", said["text"])
        self.assertTrue(any("windows-build, gpu" in line for line in self.log), self.log)
        calls = len(self.gh.calls)
        self.p.tick()
        self.assertEqual(len(self.gh.calls), calls, "done once")
        self.m.set_off("Build-box", False)
        self.p.tick()
        self.assertEqual(self.gh.runners, {1: ["windows-build", "gpu"], 2: ["windows-light"], 3: ["windows-build"]})
        self.assertEqual((self.p.says(), self.p.labels()), ({}, {}))
        self.assertEqual(own_labels(self.live.runners[REPO][0]["labels"]), ["windows-build", "gpu"], "what Live shows follows at once")

    def test_a_machine_is_found_by_its_computers_name(self):
        self.m.set_off("Desk", True)
        self.p.tick()
        self.assertEqual(self.gh.runners[3], [])

    def test_the_labels_are_written_down_before_they_go(self):
        seen = []
        self.gh.before = lambda method: seen.append(self.p.labels().get(1)) if method == "DELETE" else None
        self.listed(r1="Build-box-windows-build")
        self.m.set_off("Build-box", True)
        self.p.tick()
        self.assertEqual(seen, [["windows-build", "gpu"]])
        self.p = self.parking()           # Fletchery restarted, and the list was read again
        self.listed(r1="Build-box-windows-build")
        self.p.tick()
        self.m.set_off("Build-box", False)
        self.p.tick()
        self.assertEqual(self.gh.runners[1], ["windows-build", "gpu"])

    def test_what_github_refuses_is_on_the_card_and_tried_again(self):
        self.gh.broken = "HTTP 403: Resource not accessible"
        self.m.set_off("Build-box", True)
        self.p.tick()
        said = self.p.says()["Build-box"]
        self.assertEqual(said["state"], "open")
        self.assertIn("can still send jobs to BUILD-BOX-windows-build", said["text"])
        self.assertIn("403", said["text"])
        calls, self.gh.broken = len(self.gh.calls), ""
        self.p.tick()
        self.assertEqual(len(self.gh.calls), calls, "not at once")
        self.p.again()                    # someone pressed the switch
        self.p.tick()
        self.assertEqual(self.p.says()["Build-box"]["state"], "stopped")
        self.gh.broken = "timed out"
        self.m.set_off("Build-box", False)
        self.p.tick()
        self.assertIn("could not be given back yet", self.p.says()["Build-box"]["text"])
        self.assertEqual(self.p.labels()[1], ["windows-build", "gpu"], "kept until GitHub said yes")

    def test_a_runner_that_cannot_be_covered_is_named(self):
        self.gh.runners[1] = []
        self.listed(r1="Build-box-plain")
        self.m.set_off("Build-box", True)
        self.p.tick()
        self.assertIn("Build-box-plain (it has no label of its own", self.p.says()["Build-box"]["text"])
        self.live.runners = {}
        said = self.p.says()["Build-box"]
        self.assertEqual(said["state"], "open")
        self.assertIn("not covered", said["text"])

    def test_a_runner_that_was_removed_is_forgotten_only_when_the_list_says_so(self):
        self.m.set_off("Build-box", True)
        self.p.tick()
        self.m.set_off("Build-box", False)
        del self.gh.runners[1]
        self.live.runners = {}            # GitHub's list is not known just now
        self.p.tick()
        self.assertIn(1, self.p.labels())
        self.listed(r3="DESK-HOST-windows-build")
        self.p.again()
        self.p.tick()
        self.assertEqual(self.p.labels(), {})
        self.assertTrue(any("not on GitHub any more" in line and "gpu" in line for line in self.log), self.log)


if __name__ == "__main__":
    unittest.main()
