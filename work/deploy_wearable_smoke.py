"""Exercise deploy and rollback using real temporary Git and WAL databases."""
from contextlib import closing, redirect_stdout
import io
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import deploy_wearable as deploy


SECRET = "fixture-secret-must-not-appear"


class Services:
    def __init__(self, fixture):
        self.fixture = fixture
        self.events = []
        self.invalid_pair = False

    def capture(self):
        self.events.append("capture")

    def python(self):
        return Path(sys.executable)

    def stop(self):
        self.events.append("stop")

    def start(self):
        self.events.append("start")
        if self.fixture.git.sha() == self.fixture.target:
            with closing(sqlite3.connect(self.fixture.data / "intake.sqlite3")) as db, db:
                db.execute("INSERT INTO fixture VALUES (2)")

    def verify(self):
        if self.invalid_pair and self.fixture.git.sha() == self.fixture.target:
            raise deploy.DeployError("Expected one launcher/child pair")
        return ["Fixture service Running; child working set verified"]


class DeploymentSmoke(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.repo = self.root / "live"
        self.repo.mkdir()
        self.cfg = deploy.Config(live_repo=self.repo, backup_root=self.root / "backups")
        self.git = deploy.Git(self.repo)
        self.git.call("init", "-b", "baseline")
        self.git.call("config", "user.name", "Synthetic")
        self.git.call("config", "user.email", "synthetic@example.invalid")
        self.git.call("config", "core.autocrlf", "false")
        self.write(".gitignore", "work/\n")
        self.write("README.md", "Original README\n")
        self.write("outputs/dashboard-ui/manifest.webmanifest", "{}")
        self.old = self.commit()
        self.write("AGENTS.md", "Incoming instructions\n")
        self.write("collision.txt", "Incoming text\n")
        self.write("README.md", "Target README\n")
        self.write("outputs/storage.py", "class Store:\n    def __init__(self, root): self.root = root\n")
        self.write("outputs/dashboard.py", """
import sqlite3
from contextlib import closing
class DayIndex:
    def __init__(self, store):
        with closing(sqlite3.connect(store.root / "dashboard-days.sqlite3")) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS added (value INTEGER)")
""")
        self.write("outputs/review_inbox.py", """
import sqlite3
from contextlib import closing, contextmanager
@contextmanager
def inbox_db(root):
    with closing(sqlite3.connect(root / "after-dock.sqlite3")) as db, db:
        yield db
""")
        self.write("outputs/after_dock.py", 'SCHEMA = "CREATE TABLE IF NOT EXISTS reviews (id INTEGER)"\n')
        self.target = self.commit()
        self.git.call("update-ref", "refs/remotes/origin/main", self.target)
        self.git.checkout(self.old)
        self.data = self.cfg.data_dir
        self.data.mkdir(parents=True)
        for name in deploy.DATABASES:
            with closing(sqlite3.connect(self.data / name)) as db, db:
                db.execute("PRAGMA journal_mode=WAL")
                db.execute("CREATE TABLE fixture (id INTEGER)")
                db.execute("INSERT INTO fixture VALUES (1)")
        self.services = Services(self)

    def write(self, name, content):
        path = self.repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    def commit(self):
        self.git.call("add", ".")
        self.git.call("commit", "-m", "Synthetic fixture")
        return self.git.sha()

    def execute(self, **kwargs):
        output = io.StringIO()
        # Advance the poll clock without sleeping, including on the timeout path.
        tick = iter(range(0, 100_000, 121))
        with redirect_stdout(output), patch.object(deploy.time, "monotonic", side_effect=lambda: next(tick)):
            result = deploy.deploy(self.cfg, self.target, services=self.services,
                                   dry_run=kwargs.pop("dry_run", False), **kwargs)
        self.backup = next(self.cfg.backup_root.glob("20*"))
        self.log = (self.backup / "deploy.log").read_text(encoding="utf-8")
        self.assertNotIn(SECRET, output.getvalue() + self.log)
        return result

    def health(self, manifest):
        return ["HTTP fixture 200"]

    def rows(self):
        with deploy.open_readonly(self.data / "intake.sqlite3") as db:
            return db.execute("SELECT id FROM fixture ORDER BY id").fetchall()

    def test_success_with_stash_and_collision(self):
        self.write("README.md", "Preserved local edit\n")
        self.write("AGENTS.md", "Local untracked instructions\n")
        self.assertTrue(self.execute(health=self.health), self.log)
        self.assertEqual(self.git.sha(), self.target)
        self.assertEqual(self.rows(), [(1,), (2,)])
        self.assertEqual(self.services.events, ["capture", "stop", "start"])
        self.assertIn("Preserved local edit", (self.backup / "tracked-edits.patch").read_text())
        self.assertEqual(self.git.text("stash", "list").count("Wearable deploy"), 1)
        self.assertIn("Local untracked", (self.backup / "untracked/AGENTS.md").read_text())

    def test_snapshot_includes_committed_rows_in_active_wal(self):
        source = self.data / "intake.sqlite3"
        with closing(sqlite3.connect(source)) as writer:
            writer.execute("PRAGMA wal_autocheckpoint=0")
            writer.execute("INSERT INTO fixture VALUES (3)")
            writer.commit()
            self.assertGreater(source.with_suffix(".sqlite3-wal").stat().st_size, 0)
            backup = self.root / "snapshot"
            manifest = deploy.snapshot(self.data, backup)
            deploy.verify_snapshot(backup, manifest)
            with deploy.open_readonly(backup / source.name) as db:
                self.assertEqual(db.execute("SELECT id FROM fixture ORDER BY id").fetchall(), [(1,), (3,)])

    def test_corrupt_database_never_stops(self):
        (self.data / "intake.sqlite3").write_bytes(b"invalid database")
        self.assertFalse(self.execute(health=self.health))
        self.assertEqual(self.services.events, ["capture"])

    def test_short_backup_never_stops(self):
        original = deploy.snapshot

        def short(source, destination):
            manifest = original(source, destination)
            path = destination / "intake.sqlite3"
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("DELETE FROM fixture")
            return manifest

        with patch.object(deploy, "snapshot", side_effect=short):
            self.assertFalse(self.execute(health=self.health))
        self.assertEqual(self.services.events, ["capture"])

    def test_migration_failure_never_stops(self):
        def fail(*args):
            raise RuntimeError(SECRET)

        self.assertFalse(self.execute(health=self.health, rehearsal=fail))
        self.assertEqual(self.services.events, ["capture"])
        self.assertIn("FAILED during rehearsal", self.log)

    def test_unknown_collision_refuses(self):
        self.write("collision.txt", "Local content")
        self.assertFalse(self.execute(health=self.health))
        self.assertEqual(self.services.events, ["capture"])
        self.assertEqual(self.git.sha(), self.old)
        self.assertEqual((self.repo / "collision.txt").read_text(), "Local content")

    def test_identical_collision_allowed(self):
        self.write("collision.txt", "Incoming text\n")
        self.assertTrue(self.execute(health=self.health), self.log)

    def test_health_failure_rolls_back(self):
        self.git.call("branch", "prior", self.old)
        self.git.checkout(self.old, "refs/heads/prior")
        self.write("AGENTS.md", "Prior instructions")
        def fail_on_new(manifest):
            if self.git.sha() == self.target:
                raise deploy.DeployError("HTTP health check failed: /app.js")
            return self.health(manifest)

        self.assertFalse(self.execute(health=fail_on_new))
        self.assert_rolled_back()
        self.assertEqual(self.git.text("symbolic-ref", "HEAD"), "refs/heads/prior")
        self.assertEqual((self.repo / "AGENTS.md").read_text(), "Prior instructions")

    def test_missing_or_mismatched_pair_rolls_back(self):
        self.services.invalid_pair = True
        self.assertFalse(self.execute(health=self.health))
        self.assert_rolled_back()

    def assert_rolled_back(self):
        self.assertIn("ROLLED BACK", self.log)
        self.assertEqual(self.git.sha(), self.old)
        self.assertEqual(self.rows(), [(1,)])
        self.assertEqual(self.services.events, ["capture", "stop", "start", "stop", "start"])

    def test_dry_run_does_not_write_live_repo(self):
        self.write("README.md", "Local edit\n")
        self.write("AGENTS.md", "Local instructions")
        before = {p: deploy.file_digest(p) for p in self.repo.rglob("*") if p.is_file()}
        self.assertTrue(self.execute(health=self.health, dry_run=True), self.log)
        after = {p: deploy.file_digest(p) for p in self.repo.rglob("*") if p.is_file()}
        self.assertEqual({k:v for k,v in before.items() if k.suffix not in {".sqlite3-shm", ".sqlite3-wal"}},
                         {k:v for k,v in after.items() if k.suffix not in {".sqlite3-shm", ".sqlite3-wal"}})
        self.assertEqual(self.services.events, ["capture"])
        self.assertFalse((self.backup / "databases").exists())


class PairChecks(unittest.TestCase):
    def test_pair_identity_and_no_command_line_in_output(self):
        service = deploy.WindowsServices(deploy.Config())
        exe = r"C:\fixture\pythonw.exe"
        task = {"name": "Worker", "exe": exe, "arguments": f"worker.py --token {SECRET}",
                "state": "Running", "directory": r"C:\fixture"}
        raw = f'"{exe}" {task["arguments"]}'
        parent = {"pid": 10, "parent": 2, "exe": "pythonw.exe", "cmd": raw,
                  "path": exe, "bytes": 5 * 2**20}
        child = {**parent, "pid": 11, "parent": 10, "path": r"C:\runtime\pythonw.exe", "bytes": 556 * 2**20}
        service.actions = {"Worker": task}
        for procs, good in (([parent, child], True), ([parent], False),
                            ([parent, {**child, "cmd": raw + " mismatch"}], False),
                            ([parent, {**child, "parent": 99}], False)):
            with self.subTest(procs=len(procs), good=good), patch.object(
                service, "inventory", return_value={"tasks": [task], "procs": procs}
            ):
                if good:
                    report = service.verify()[0]
                    self.assertIn("556.0 MiB", report)
                    self.assertNotIn(SECRET, report)
                else:
                    with self.assertRaises(deploy.DeployError):
                        service.verify()


if __name__ == "__main__":
    unittest.main()
