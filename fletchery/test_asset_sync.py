"""Asset folders the PC shares with nodes (workers.machines.assetRoots): the coordinator lists and serves them, the
worker mirrors them before imports, and a round refuses an import when a folder is missing."""
import os
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ["ProgramData"] = tempfile.mkdtemp(prefix="fletchery-test-")   # never this machine's own queue setting
for _name in [n for n in os.environ if n.startswith(("FLETCHERY_QUEUE_", "LS_"))]:
    del os.environ[_name]
sys.path.insert(0, str(Path(__file__).parent))
import machines  # noqa: E402
import node_worker  # noqa: E402
from machines import Machines, WorkerApi  # noqa: E402

SHA = "a" * 40
NODE = ["os:windows", "ram:24", "role:tests", "role:imports", "unreal:5.8.4"]


class FakeCoord:
    """Calls the real worker API handler in-process, as the node would over HTTP."""

    def __init__(self, m, key, host_override=None):
        self.api = WorkerApi(m, "127.0.0.1:0", log=lambda *a: None)
        self.key = key
        self.host_override = host_override
        self.reads = 0

    def call(self, path, body, timeout=30):
        code, obj = self.api.handle(path, "NODE-01", self.key, "100.64.0.20", json.loads(json.dumps(body)))
        if code != 200:
            raise RuntimeError(f"{path}: HTTP {code} {obj.get('error', '')}")
        if path == "/v1/assets/list" and self.host_override is not None:
            obj["host"] = self.host_override
        if path == "/v1/assets/read":
            self.reads += 1
        return obj


class AssetSyncTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        base = Path(self.tmp.name)
        self.m = Machines(base / "state", "owner/repo")
        self.key = self.m.add_machine("NODE-01")
        self.m.seen("NODE-01", "100.64.0.20", NODE + ["cap:asset-sync"], 24, "2", {})
        self.src = base / "pc" / "shared_models"
        (self.src / "set_one").mkdir(parents=True)
        (self.src / "set_one" / "Manny.fbx").write_bytes(b"fbx" * 1000)
        (self.src / "big.zip").write_bytes(bytes(range(256)) * 40000)
        (self.src / "empty.txt").write_bytes(b"")
        self.dest = base / "node" / "shared_models"
        self.m.set_asset_roots([str(self.src)])
        self.cfg = {"assetMap": {str(self.src): str(self.dest)}}

    def tearDown(self):
        self.tmp.cleanup()

    def coord(self):
        return FakeCoord(self.m, self.key, host_override="the-pc")

    def test_mirror_copies_everything_then_only_changes(self):
        c = self.coord()
        got = node_worker.sync_assets(c, self.cfg, log=lambda *a: None)
        self.assertEqual(got["copied"], 3)
        for rel in ("set_one/Manny.fbx", "big.zip", "empty.txt"):
            self.assertEqual((self.dest / rel).read_bytes(), (self.src / rel).read_bytes())
        self.assertFalse(list(self.dest.rglob("*.fletchery-part")))
        again = node_worker.sync_assets(c, self.cfg, log=lambda *a: None)
        self.assertEqual(again["copied"], 0)
        (self.src / "set_one" / "Manny.fbx").write_bytes(b"new" * 999)
        third = node_worker.sync_assets(c, self.cfg, log=lambda *a: None)
        self.assertEqual(third["copied"], 1)
        self.assertEqual((self.dest / "set_one" / "Manny.fbx").read_bytes(), b"new" * 999)

    def test_a_long_mirror_keeps_checking_in(self):
        for i in range(5):
            (self.src / f"part{i}.bin").write_bytes(b"p" * 100)
        beats = []
        clock = iter(range(0, 10**6, 20))   # each look at the clock is 20 s later
        with mock.patch.object(node_worker.time, "monotonic", lambda: next(clock)):
            node_worker.sync_assets(self.coord(), self.cfg, log=lambda *a: None, beat=lambda: beats.append(1))
        self.assertGreaterEqual(len(beats), 2)

    def test_big_file_comes_in_chunks(self):
        (self.src / "big.zip").write_bytes(b"x" * (machines.ASSET_CHUNK * 2 + 5))
        c = self.coord()
        node_worker.sync_assets(c, self.cfg, log=lambda *a: None)
        self.assertEqual((self.dest / "big.zip").stat().st_size, machines.ASSET_CHUNK * 2 + 5)

    def test_bookkeeping_is_not_shared_back(self):
        node_worker.sync_assets(self.coord(), self.cfg, log=lambda *a: None)
        (self.src / node_worker.ASSET_INDEX).write_text("{}")
        names = [f[0] for r in self.m.asset_list()["roots"] for f in r["files"]]
        self.assertNotIn(node_worker.ASSET_INDEX, names)

    def test_worker_on_the_pc_itself_copies_nothing(self):
        c = FakeCoord(self.m, self.key, host_override=None)   # the real host name: same machine
        got = node_worker.sync_assets(c, {}, log=lambda *a: None)
        self.assertEqual(got["copied"], 0)

    def test_missing_folder_stops_the_sync(self):
        self.m.set_asset_roots([str(self.src), str(self.src.parent / "gone")])
        with self.assertRaises(node_worker.AssetSyncError) as e:
            node_worker.sync_assets(self.coord(), self.cfg, log=lambda *a: None)
        self.assertIn("gone", str(e.exception))

    def test_read_refuses_paths_outside_the_shared_folder(self):
        (self.src.parent / "secret.txt").write_text("no")
        api = WorkerApi(self.m, "127.0.0.1:0", log=lambda *a: None)
        for rel in ("../secret.txt", str(self.src.parent / "secret.txt"), ""):
            code, _ = api.handle("/v1/assets/read", "NODE-01", self.key, "x", {"root": str(self.src), "path": rel})
            self.assertEqual(code, 400, rel)
        code, _ = api.handle("/v1/assets/read", "NODE-01", self.key, "x", {"root": str(self.src.parent), "path": "secret.txt"})
        self.assertEqual(code, 409)
        code, _ = api.handle("/v1/assets/list", "NODE-01", "wrong", "y", {})
        self.assertEqual(code, 401)

    def test_unsafe_path_from_the_pc_is_refused(self):
        class Evil(FakeCoord):
            def call(self, path, body, timeout=30):
                return {"host": "pc", "roots": [{"root": "E:/x", "files": [["../../Windows/x.dll", 1, "0" * 64]]}], "missing": []}
        with self.assertRaises(node_worker.AssetSyncError):
            node_worker.sync_assets(Evil(self.m, self.key), {"assetMap": {"E:/x": str(self.dest)}}, log=lambda *a: None)

    def test_only_folders_this_nodes_own_config_lists_are_written(self):
        said = lambda *a: None  # noqa: E731
        with self.assertRaisesRegex(node_worker.AssetSyncError, "assetFolders"):
            node_worker.sync_assets(self.coord(), {}, log=said)
        self.assertFalse(self.dest.exists())
        # A listed folder is still mirrored when the PC also names one that is not listed.
        more = self.src.parent / "more"
        more.mkdir()
        (more / "a.txt").write_text("a")
        self.m.set_asset_roots([str(more), str(self.src)])
        with self.assertRaisesRegex(node_worker.AssetSyncError, "more"):
            node_worker.sync_assets(self.coord(), self.cfg, log=said)
        self.assertTrue((self.dest / "set_one" / "Manny.fbx").exists())
        # assetFolders names a shared folder that this node keeps at the same path.
        self.assertEqual(node_worker.asset_dest({"assetFolders": [str(self.src)]}, str(self.src)), Path(str(self.src)))
        self.assertIsNone(node_worker.asset_dest({"assetFolders": [str(self.src)]}, str(self.src.parent)))
        self.assertIsNone(node_worker.asset_dest({"assetFolders": ["shared"]}, "shared"))

    def test_old_coordinator_means_nothing_to_mirror(self):
        class Old(FakeCoord):
            def call(self, path, body, timeout=30):
                raise RuntimeError(f"{path}: HTTP 404 not found")
        self.assertEqual(node_worker.sync_assets(Old(self.m, self.key), {}, log=lambda *a: None)["copied"], 0)


class WorkerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.m = Machines(self.tmp.name, "owner/repo")
        self.root = Path(self.tmp.name) / "shared_models"
        (self.root / "r9").mkdir(parents=True)
        (self.root / "r9" / "a.fbx").write_text("x")
        self.m.set_asset_roots([str(self.root)])

    def tearDown(self):
        self.tmp.cleanup()


    def test_hello_says_the_worker_mirrors(self):
        seen = {}

        class C:
            def call(self, path, body, timeout=30):
                seen.update(body)
                return {}
        node_worker.hello(C(), {"labels": ["os:windows"]})
        self.assertIn("cap:asset-sync", seen["labels"])

    def test_profile_roots_reach_the_command_line(self):
        again = Machines(self.tmp.name, "owner/repo")
        self.assertEqual(again.asset_roots(), [str(self.root)])


if __name__ == "__main__":
    unittest.main()
