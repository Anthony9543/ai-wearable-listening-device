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
        self.probe_fails = False
        self.startup_schema_change = False
        self.shutdown_resources = ("127.0.0.1", "8765", "8766")

    def capture(self):
        self.events.append("capture")

    def python(self):
        return Path(sys.executable)

    def stop(self):
        self.events.append("stop")

    def shutdown_probe(self, python):
        if self.probe_fails:
            raise deploy.DeployError("Shutdown resource probe timed out")

    def start(self):
        self.events.append("start")
        if self.fixture.git.sha() == self.fixture.target:
            with closing(sqlite3.connect(self.fixture.data / "intake.sqlite3")) as db, db:
                db.execute("INSERT INTO fixture VALUES (2)")
                if self.startup_schema_change:
                    db.execute("CREATE TABLE startup_only (id INTEGER)")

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
        self.write("outputs/wait_for_shutdown.py", "# synthetic shutdown probe\n")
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
        self.write("README.md", "Prior tracked edit")
        def fail_on_new(manifest):
            if self.git.sha() == self.target:
                raise deploy.DeployError("HTTP health check failed: /app.js")
            return self.health(manifest)

        self.assertFalse(self.execute(health=fail_on_new))
        self.assert_rolled_back()
        self.assertEqual(self.git.text("symbolic-ref", "HEAD"), "refs/heads/prior")
        self.assertEqual((self.repo / "AGENTS.md").read_text(), "Prior instructions")
        self.assertEqual((self.repo / "README.md").read_text(), "Prior tracked edit")
        self.assertIn("Wearable deploy", self.git.text("stash", "list"))
        self.assert_failed_target_rows()

    def test_missing_or_mismatched_pair_rolls_back(self):
        self.services.invalid_pair = True
        self.assertFalse(self.execute(health=self.health))
        self.assert_rolled_back()

    def assert_failed_target_rows(self):
        saved = self.backup / "failed-target-databases/intake.sqlite3"
        with deploy.open_readonly(saved) as db:
            self.assertEqual(db.execute("SELECT id FROM fixture ORDER BY id").fetchall(), [(1,), (2,)])

    def test_no_schema_change_keeps_new_rows_and_saves_copy(self):
        self.services.invalid_pair = True
        self.seed_rehearsal_schema()
        self.assertFalse(self.execute(health=self.health))
        self.assertEqual(self.git.sha(), self.old)
        self.assertEqual(self.rows(), [(1,), (2,)])
        self.assert_failed_target_rows()
        self.assertIn("Keeping current databases", self.log)

    def seed_rehearsal_schema(self):
        with closing(sqlite3.connect(self.data / "dashboard-days.sqlite3")) as d, d:
            d.execute("CREATE TABLE added (value INTEGER)")
        with closing(sqlite3.connect(self.data / "after-dock.sqlite3")) as d, d:
            d.execute("CREATE TABLE reviews (id INTEGER)")

    def test_startup_schema_change_restores_even_without_rehearsal_change(self):
        self.services.invalid_pair = True
        self.services.startup_schema_change = True
        self.seed_rehearsal_schema()
        self.assertFalse(self.execute(health=self.health))
        self.assertIn("schema changed: no", self.log)
        self.assert_rolled_back()
        self.assert_failed_target_rows()
        self.assertNotIn("startup_only", {entry[1] for entry in deploy.db_schema(self.data / "intake.sqlite3")})
        self.assertIn("startup_only", {entry[1] for entry in deploy.db_schema(
            self.backup / "failed-target-databases/intake.sqlite3")})

    def test_missing_target_probe_fails_before_stop(self):
        self.git.checkout(self.target)
        self.git.call("rm", "outputs/wait_for_shutdown.py")
        self.target = self.commit()
        self.git.call("update-ref", "refs/remotes/origin/main", self.target)
        self.git.checkout(self.old)
        self.assertFalse(self.execute(health=self.health))
        self.assertEqual(self.services.events, [])
        self.assertIn("Verify target shutdown probe exists failed", self.log)

    def test_stop_failure_still_attempts_restart(self):
        with patch.object(self.services, "stop", side_effect=deploy.DeployError("Stop refused")):
            self.assertFalse(self.execute(health=self.health))
        self.assertEqual(self.services.events[-1], "start")
        self.assertIn("Rollback stop failed", self.log)

    def test_checkout_failure_still_attempts_restart(self):
        self.services.invalid_pair = True
        checkout = deploy.Git.checkout
        def fail_revert(git, sha, ref=""):
            if sha == self.old:
                raise deploy.DeployError("Checkout refused")
            return checkout(git, sha, ref)

        with patch.object(deploy.Git, "checkout", fail_revert):
            self.assertFalse(self.execute(health=self.health))
        self.assertEqual(self.services.events[-1], "start")
        self.assertIn("Rollback checkout failed", self.log)

    def test_restore_failure_still_attempts_restart(self):
        self.services.invalid_pair = True
        with patch.object(deploy, "restore_snapshot", side_effect=deploy.DeployError("Restore refused")):
            self.assertFalse(self.execute(health=self.health))
        self.assertEqual(self.services.events[-1], "start")
        self.assertIn("Rollback restore databases failed", self.log)

    def test_failed_snapshot_does_not_block_rollback(self):
        self.services.invalid_pair = True
        snapshot = deploy.snapshot
        def fail_target(src, dest):
            if dest.name == "failed-target-databases":
                raise OSError(SECRET)
            return snapshot(src, dest)
        with patch.object(deploy, "snapshot", side_effect=fail_target):
            self.assertFalse(self.execute(health=self.health))
        self.assertEqual(self.rows(), [(1,)])
        self.assertEqual(self.services.events[-1], "start")
        self.assertIn("Rollback save failed-target databases failed", self.log)

    def test_shutdown_timeout_rolls_back(self):
        self.services.probe_fails = True
        self.assertFalse(self.execute(health=self.health))
        self.assertEqual(self.git.sha(), self.old)
        self.assertEqual(self.services.events, ["capture", "stop", "stop", "start"])
        self.assertIn("Shutdown resource probe timed out", self.log)

    def test_interrupt_during_start_rolls_back(self):
        start = self.services.start
        def interrupt():
            start()
            if self.git.sha() == self.target:
                raise KeyboardInterrupt

        with patch.object(self.services, "start", side_effect=interrupt):
            self.assertFalse(self.execute(health=self.health))
        self.assert_rolled_back()
        self.assertIn("KeyboardInterrupt", self.log)

    def test_ignored_collision_refuses_before_stop(self):
        (self.repo / ".git/info/exclude").write_text("collision.txt")
        self.write("collision.txt", "Ignored local data")
        self.assertFalse(self.execute(health=self.health))
        self.assertEqual(self.services.events, ["capture"])
        self.assertIn("Gitignored checkout collision", self.log)

    def test_stale_lock_is_reported(self):
        self.cfg.backup_root.mkdir()
        lock = self.cfg.backup_root / "deploy.lock"
        lock.touch()
        self.assertFalse(self.execute(health=self.health))
        self.assertIn(str(lock), self.log)
        self.assertTrue(lock.exists())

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
        self.assertIn("Shutdown probe: intake 127.0.0.1:8765; dashboard 127.0.0.1:8766", self.log)


class SubprocessDiagnostics(unittest.TestCase):
    def test_failure_includes_scrubbed_stderr(self):
        cmd = [sys.executable, "-c", "import sys; print(sys.argv[1], file=sys.stderr); sys.exit(3)",
               f"RuntimeError: fixture import failed; token={SECRET}"]
        with self.assertRaisesRegex(deploy.DeployError, "fixture import failed") as error:
            deploy.run(cmd, "Fixture subprocess")
        self.assertIn("exit 3", str(error.exception))
        self.assertIn("[REDACTED secret]", str(error.exception))
        self.assertNotIn(SECRET, str(error.exception))

    def test_scrubs_pem_and_command_echo(self):
        raw = (f"Command line: python.exe test.py --token {SECRET}\n"
               f"-----BEGIN PRIVATE KEY-----\n{SECRET}\n-----END PRIVATE KEY-----\n"
               "RuntimeError: invalid fixture").encode()
        stderr = deploy.scrub_stderr(raw)
        self.assertNotIn(SECRET, stderr)
        self.assertIn("RuntimeError: invalid fixture", stderr)


class PairChecks(unittest.TestCase):
    def test_pair_identity_and_no_command_line_in_output(self):
        service = deploy.WindowsServices(deploy.Config())
        exe = r"C:\fixture\venv\Scripts\pythonw.exe"
        task = {"name": "Worker", "exe": exe, "arguments": f'worker.py --data-dir "C:/Work/Private Data" --token {SECRET}',
                "state": "Running", "directory": r"C:\fixture"}
        raw = f'"{exe}" {task["arguments"]}'
        parent = {"pid": 10, "parent": 2, "exe": "pythonw.exe", "cmd": raw,
                  "path": exe, "bytes": 5 * 2**20}
        base = r"C:\Base Python\pythonw.exe"
        child = {**parent, "pid": 11, "parent": 10, "path": base, "bytes": 556 * 2**20,
                 "cmd": f'"{base}" "WORKER.py" --data-dir "c:/work/private data" --token "{SECRET}"'}
        service.actions = {"Worker": task}
        for procs, good in (([parent, child], True), ([parent], False),
                            ([parent, child, {**child, "pid": 12, "parent": 99}], False),
                            ([parent, child, {**child, "pid": 12, "cmd": raw + " mismatch"}], False),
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
                    with self.assertRaisesRegex(deploy.DeployError, r"Worker; matching PIDs .* child PIDs") as error:
                        service.verify()
                    self.assertNotIn(SECRET, str(error.exception))


class WindowsInventoryChecks(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.cfg = deploy.Config(live_repo=root / "live", backup_root=root / "backups")
        self.service = deploy.WindowsServices(self.cfg)
        self.tasks = [
            {"name": name, "state": "Running", "exe": r"C:\venv\pythonw.exe",
             "directory": str(self.cfg.live_repo),
             "arguments": f'service{i}.py --data-dir "{self.cfg.data_dir}" --host 127.0.0.1 --port={8766 if i == 1 else 8765}'}
            for i, name in enumerate(self.cfg.tasks)
        ]
        task = self.tasks[0]
        self.parent = {"pid": 10, "parent": 2, "exe": "pythonw.exe", "path": task["exe"],
                       "cmd": f'"{task["exe"]}" {task["arguments"]}', "bytes": 0,
                       "born": "2026-12-06T17:00:00.0000000-05:00"}
        self.child = {**self.parent, "pid": 11, "parent": 10,
                      "path": r"C:\runtime\pythonw.exe", "bytes": 556 * 2**20}

    def inv(self, tasks=None, procs=()):
        return {"tasks": self.tasks if tasks is None else tasks, "procs": list(procs)}

    def capture(self):
        with patch.object(self.service, "inventory", return_value=self.inv()):
            self.service.capture()

    def test_capture_rejects_missing_names_and_invalid_actions(self):
        bad = [{**self.tasks[0], "arguments": "service.py --data-dir outside"}, *self.tasks[1:]]
        forbidden = [{**self.tasks[0], "arguments": self.tasks[0]["arguments"] +
                      " --hermes-task-adapter fixture"}, *self.tasks[1:]]
        for tasks, error in ((self.tasks[:-1], "task names"), (bad, "directory differs"),
                             (forbidden, "outside the expected")):
            with patch.object(self.service, "inventory", return_value=self.inv(tasks)):
                with self.assertRaisesRegex(deploy.DeployError, error):
                    self.service.capture()

    def test_stop_ends_only_exact_leftover(self):
        self.capture()
        ready = [{**task, "state": "Ready"} for task in self.tasks]
        unrelated = {**self.child, "pid": 20, "cmd": self.child["cmd"] + " unrelated"}
        states = [self.inv(procs=(self.parent, self.child))]
        states += [self.inv(ready, (self.child, unrelated))] * 10
        states += [self.inv(ready, (unrelated,))]
        with patch.object(self.service, "inventory", side_effect=states), patch.object(
            self.service, "ps"
        ) as ps, patch.object(deploy.time, "sleep"):
            self.service.stop()
        scripts = [call.args[0] for call in ps.call_args_list]
        self.assertEqual(len(scripts), 5)
        self.assertIn(self.cfg.tasks[-1], scripts[0])
        self.assertIn("Stop-Process -Id 11", scripts[-1])
        self.assertIn(deploy.digest(self.child["cmd"].encode()), scripts[-1])
        self.assertNotIn("Stop-Process -Id 20", scripts[-1])

    def test_start_rejects_changed_action(self):
        self.capture()
        changed = [{**self.tasks[0], "arguments": "changed"}, *self.tasks[1:]]
        with patch.object(self.service, "inventory", return_value=self.inv(changed)), patch.object(
            self.service, "ps"
        ) as ps:
            with self.assertRaisesRegex(deploy.DeployError, "Task action changed"):
                self.service.start()
        ps.assert_not_called()

    def test_python_falls_back_when_configured_venv_cannot_start(self):
        configured, task_python = self.cfg.python, self.cfg.live_repo / "active-venv/python.exe"
        for path in (configured, task_python):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
        self.tasks[0]["exe"] = str(task_python)
        self.capture()
        with patch.object(deploy, "run", side_effect=[deploy.DeployError("uv trampoline failed"), None]) as run:
            self.assertEqual(self.service.python(), task_python)
        self.assertEqual([call.args[0][0] for call in run.call_args_list],
                         [str(configured), str(task_python)])

    def test_capture_validates_shutdown_host_and_ports(self):
        original = self.tasks[0]["arguments"]
        self.tasks[0]["arguments"] = original.replace(" --host 127.0.0.1", "")
        with self.assertRaisesRegex(deploy.DeployError, "shutdown-probe host"):
            self.capture()
        self.tasks[0]["arguments"] = original.replace(" --port=8765", "")
        with self.assertRaisesRegex(deploy.DeployError, "shutdown-probe port"):
            self.capture()

    def test_probe_failure_reports_only_expected_resources(self):
        self.capture()
        stderr = (f"Shutdown timed out. Still unavailable: 127.0.0.1:8765, after-dock.lock, {SECRET}").encode()
        result = deploy.subprocess.CompletedProcess([], 1, b"", stderr)
        with patch.object(deploy.subprocess, "run", return_value=result):
            with self.assertRaises(deploy.DeployError) as error:
                self.service.shutdown_probe(Path(sys.executable))
        self.assertIn("Still unavailable: 127.0.0.1:8765, after-dock.lock", str(error.exception))
        self.assertNotIn(SECRET, str(error.exception))

    def test_shutdown_probe_uses_intake_task_host_and_target_script(self):
        self.capture()
        python = Path(sys.executable)
        with patch.object(deploy, "run") as run:
            self.service.shutdown_probe(python)
        cmd = run.call_args.args[0]
        self.assertEqual(cmd[:3], [str(python), "-B",
                                  str(self.cfg.live_repo / "outputs/wait_for_shutdown.py")])
        self.assertEqual(cmd[cmd.index("--intake-host") + 1], "127.0.0.1")
        self.assertEqual(run.call_args.kwargs["cwd"], self.cfg.live_repo)

    def test_late_child_passes_within_timeout(self):
        task = self.tasks[0]
        self.service.actions = {task["name"]: task}
        lines = []
        with patch.object(self.service, "inventory", side_effect=[
            self.inv([task], (self.parent,)), self.inv([task], (self.parent, self.child))
        ]), patch.object(deploy.time, "sleep"):
            deploy.wait_health(self.cfg, self.service, lambda _: ["HTTP 200"], True, lines.append)
        self.assertIn("556.0 MiB", lines[0])


if __name__ == "__main__":
    unittest.main()
