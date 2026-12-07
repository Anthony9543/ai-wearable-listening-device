"""Deploy the Windows wearable PC services from a separate checkout."""
import argparse
import ctypes
from ctypes import wintypes
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
import hashlib
import json
import ntpath
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from urllib.request import HTTPRedirectHandler, ProxyHandler, build_opener
import zipfile


LIVE_REPO = r"D:\Documents\Codex\2026-11-24\project-ai-wearable-listening-device-pc"
BACKUP_ROOT = "D:/wearable-deploy-backup"
DATABASES = ("intake.sqlite3", "dashboard-days.sqlite3", "after-dock.sqlite3")
TASKS = (
    "Wearable Recovery Intake",
    "Wearable Recovery Dashboard",
    "Wearable Recovery Worker",
    "Wearable After-Dock Review",
)
MIGRATION = """
from contextlib import closing
from pathlib import Path
import sqlite3, sys
from storage import Store
from dashboard import DayIndex
from review_inbox import inbox_db
from after_dock import SCHEMA

root = Path(sys.argv[1])
DayIndex(Store(root))
with inbox_db(root) as db:
    db.execute(SCHEMA)
"""


class DeployError(Exception):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        return None


def digest(blob):
    return hashlib.sha256(blob).hexdigest()


def file_digest(path):
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def now():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def timestamp():
    return datetime.now().strftime("%Y%m%d-%H%M%S")


@dataclass(frozen=True)
class Config:
    live_repo: Path = Path(LIVE_REPO)
    backup_root: Path = Path(BACKUP_ROOT)
    data_dir: Path = Path("work/wearable-data")
    python: Path = Path("work/.venv/Scripts/python.exe")
    tasks: tuple = TASKS
    collision_allowlist: tuple = ("AGENTS.md",)
    timeout: int = 120
    settle_seconds: int = 60
    intake_host: str | None = None

    def __post_init__(self):
        for field in ("live_repo", "backup_root"):
            object.__setattr__(self, field, getattr(self, field).resolve())
        for field in ("data_dir", "python"):
            object.__setattr__(self, field, (self.live_repo / getattr(self, field)).resolve())
        if self.backup_root.is_relative_to(self.live_repo) or self.live_repo.is_relative_to(self.backup_root):
            raise DeployError("Backup root must be separate from the live repository")
        private = (self.live_repo / "work/wearable-private").resolve()
        if any(path.is_relative_to(private) for path in (self.data_dir, self.python, self.backup_root)):
            raise DeployError("Paths inside wearable-private are forbidden")
        if len(self.tasks) != 4 or len(set(self.tasks)) != 4 or not all(
            isinstance(name, str) and re.fullmatch(r"[\w .-]+", name) for name in self.tasks
        ):
            raise DeployError("Configure four distinct task names in startup order")
        if (not isinstance(self.timeout, int) or not isinstance(self.settle_seconds, int)
                or self.settle_seconds < 0 or self.timeout < self.settle_seconds + 10):
            raise DeployError("Health timeout must exceed the settle interval by at least 10 seconds")


class Reporter:
    def __init__(self, path):
        self.path = path

    def __call__(self, line):
        entry = f"{now()} {line}"
        try:
            with self.path.open("a", encoding="utf-8") as handle:
                print(entry, file=handle)
        except OSError:
            entry += " (deploy log could not be written)"
        try:
            print(entry, flush=True)
        except OSError:
            pass


def scrub_stderr(raw):
    text = raw.decode("utf-8", errors="replace")
    text = re.sub(r"-----BEGIN [^\r\n]+-----.*?(?:-----END [^\r\n]+-----|\Z)",
                  "[REDACTED PEM]", text, flags=re.DOTALL)
    text = re.sub(r"(?im)^.*(?:authorization|bearer)\s*[:= ]+.*$", "[REDACTED authorization]", text)
    # Strip command echoes and source snippets. The error and stack locations
    # still identify the failing import, line or Windows operation.
    lines = []
    secret = re.compile(
        r"(?i)\b[\w.-]*(?:secret|password|passwd|token|credential|hmac|api[_-]?key|private[_-]?key|"
        r"tls[_-]?key|wifi[_-]?key|(?<![\w.-])key)[\w.-]*[\x22\x27]?\s*[:=].*$"
    )
    for line in text.splitlines()[-20:]:
        trimmed = line.strip()
        if (trimmed.startswith(("+ ", "Command:", "Command line:", "CommandLine:", ">>>", "PS "))
                or re.search(r"(?i)\bcommand(?: line)?\s*[:=]?\s*\[", line)
                or re.search(r"(?i)(?:^|[\s\x22\x27/\\])(?:pythonw?|powershell|pwsh|git)(?:\.exe)?[\x22\x27]?\s+-", line)):
            lines.append("[REDACTED command]")
            continue
        if line.startswith(("    ", "\t")) and not trimmed.startswith("File "):
            continue
        line = secret.sub("[REDACTED secret]", line)
        line = re.sub(r"(?<![\w])(?:[A-Za-z0-9_+/=-]{32,})(?![\w])", "[REDACTED value]", line)
        line = re.sub(r"(?<=://)[^/\s@]+@", "[REDACTED userinfo]@", line)
        lines.append(line)
    return "\n".join(lines).strip()[-1750:]


def run(args, label, cwd=None, ok=(0,), timeout=120, stderr_filter=scrub_stderr):
    try:
        result = subprocess.run(args, cwd=cwd, capture_output=True, timeout=timeout,
                                env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"})
    except (OSError, subprocess.TimeoutExpired):
        raise DeployError(f"{label} could not run or timed out") from None
    if result.returncode not in ok:
        detail = stderr_filter(result.stderr)
        message = f"{label} failed (exit {result.returncode})"
        raise DeployError(f"{message}\n{detail}" if detail else message)
    return result


class Git:
    def __init__(self, root):
        self.root = root

    def call(self, *args, label=None, ok=(0,)):
        return run(["git", "-c", "safe.directory=*", "-C", str(self.root), *args],
                   label or f"Git {args[0]}", ok=ok)

    def text(self, *args):
        return self.call(*args).stdout.decode("utf-8").strip()

    def paths(self, *args):
        return self.call(*args).stdout.decode("utf-8").split("\0")[:-1]

    def sha(self):
        return self.text("rev-parse", "HEAD")

    def previous(self):
        ref = self.call("symbolic-ref", "-q", "HEAD", ok=(0, 1)).stdout.decode().strip()
        sha = self.sha()
        self.call("cat-file", "-e", f"{sha}^{{commit}}", label="Verify rollback commit")
        if ref and not ref.startswith("refs/heads/"):
            raise DeployError("Previous HEAD is not a local branch or detached commit")
        if ref and self.text("rev-parse", ref) != sha:
            raise DeployError("Previous branch changed during preflight")
        return ref, sha

    def target(self, sha):
        if not re.fullmatch(r"[0-9a-fA-F]{40}", sha):
            raise DeployError("Target must be a full Git SHA")
        sha = sha.lower()
        if self.text("cat-file", "-t", sha) != "commit":
            raise DeployError("Target is not a commit")
        self.call("merge-base", "--is-ancestor", sha, "refs/remotes/origin/main",
                  label="Verify target is reachable from fetched origin/main")
        return sha

    def require_manifest(self, sha):
        return self.call("cat-file", "-e", f"{sha}:outputs/dashboard-ui/manifest.webmanifest",
                         ok=(0, 128)).returncode == 0

    def checkout(self, sha, ref=""):
        if ref and self.text("rev-parse", ref) != sha:
            raise DeployError("Rollback branch no longer has the recorded SHA")
        args = [ref.removeprefix("refs/heads/")] if ref else ["--detach", sha]
        self.call("checkout", "--no-overwrite-ignore", *args)
        if self.sha() != sha:
            raise DeployError("Checkout HEAD verification failed")

    def archive(self, sha, directory):
        archive = directory / "target.zip"
        self.call("archive", "--format=zip", f"--output={archive}", sha)
        source = directory / "source"
        with zipfile.ZipFile(archive) as data:
            data.extractall(source)
        return source


def safe_local(root, name):
    if not name or name.startswith("-") or "\\" in name:
        raise DeployError("Unsafe repository path")
    resolved = (root / name).resolve()
    basename = resolved.name.casefold()
    sensitive = (resolved.suffix.casefold() in {".pem", ".key", ".p12", ".pfx", ".npy", ".wav", ".pcm"}
                 or basename in {"config.h", "hmac-keys.json"}
                 or any(word in basename for word in ("voiceprint", "token", "credential")))
    if (sensitive or not resolved.is_relative_to(root) or resolved == root
            or any(part in ("..", ".git") for part in Path(name).parts)
            or name.casefold().startswith("work/") or (root / name).is_symlink()):
        raise DeployError("Local edit touches a protected or unsafe path")
    return root / name


def tracked_edits(git):
    flags = ("--name-only", "--no-renames", "-z", "--")
    return sorted(set(git.paths("diff", *flags)) | set(git.paths("diff", "--cached", *flags)))


def pending_files(git, target, allowlist):
    tracked = tracked_edits(git)
    for name in tracked:
        path = safe_local(git.root, name)
        if path.exists() and not path.is_file():
            raise DeployError("Tracked edit must be a regular file or deletion")
    local = {}
    incoming = git.paths("ls-tree", "-rz", "--name-only", target)
    by_name = {name.casefold(): name for name in incoming}
    tracked_names = {name.casefold() for name in git.paths("ls-files", "-z")}
    candidates = {path.as_posix() for name in incoming for path in (Path(name), *Path(name).parents)
                  if path != Path(".") and path.as_posix().casefold() not in tracked_names
                  and ((git.root / path).is_symlink() or (git.root / path).exists())
                  and (path == Path(name) or not (git.root / path).is_dir())}
    for name in sorted(candidates):
        if git.call("check-ignore", "-q", "--", name, ok=(0, 1)).returncode == 0:
            raise DeployError("Gitignored checkout collision")
    incoming_dirs = {parent.as_posix().casefold() for name in incoming
                     for parent in Path(name).parents if parent != Path(".")}
    for name in git.paths("ls-files", "--others", "--exclude-standard", "-z"):
        key = name.casefold()
        target_name = by_name.get(key)
        if not target_name:
            if key in incoming_dirs or any(parent.as_posix().casefold() in by_name
                                           for parent in Path(key).parents):
                raise DeployError("Unrecognized file/directory checkout collision")
            continue
        path = safe_local(git.root, name)
        if not path.is_file():
            raise DeployError("Untracked checkout collision is not a regular file")
        if name not in allowlist:
            blob = git.call("show", f"{target}:{target_name}").stdout
            if path.read_bytes() != blob:
                raise DeployError("Unrecognized untracked checkout collision")
        local[name] = path
    return tracked, local


def preserve(git, files, backup, moved, stashed, report):
    tracked, collisions = files
    if tracked:
        patch = backup / "tracked-edits.patch"
        patch.write_bytes(git.call("diff", "--binary", "HEAD", "--", *tracked).stdout)
        for name, options in (("tracked-index.patch", ("--cached",)), ("tracked-worktree.patch", ())):
            (backup / name).write_bytes(git.call("diff", "--binary", *options, "--", *tracked).stdout)
        for name in tracked:
            path = safe_local(git.root, name)
            if path.is_file():
                dest = backup / "tracked" / name
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(path, dest)
        git.call("stash", "push", "-m", f"Wearable deploy {backup.name}", "--", *tracked)
        stash = git.text("rev-parse", "refs/stash")
        stashed.append((stash, patch))
        report(f"Stash refs/stash ({stash}); patch {patch}")
        if tracked_edits(git):
            raise DeployError("Tracked changes remain after stash")
    for name, source in collisions.items():
        target = backup / "untracked" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        # Copy and validate before unlinking, including when the backup is on another volume.
        shutil.copy2(source, target)
        if file_digest(source) != file_digest(target):
            raise DeployError("Preserved untracked file did not verify")
        source.unlink()
        moved.append((source, target))


def verify_db(db):
    if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
        raise DeployError("SQLite integrity check failed")
    tables = db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT GLOB 'sqlite_*'")
    return {name: db.execute('SELECT count(*) FROM "' + name.replace('"', '""') + '"').fetchone()[0]
            for (name,) in tables.fetchall()}


def open_readonly(path):
    if not path.is_file() or path.is_symlink():
        raise DeployError("Expected regular database file is missing")
    return closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=10))


def snapshot(source, destination):
    destination.mkdir()
    manifest = {}
    for name in DATABASES:
        target = destination / name
        with open_readonly(source / name) as live, closing(sqlite3.connect(target)) as copy:
            live.execute("BEGIN")
            counts = verify_db(live)
            deadline = time.monotonic() + 60

            def within_deadline(status, remaining, total):
                if remaining and time.monotonic() > deadline:
                    raise DeployError(f"SQLite backup timed out for {name}")

            live.backup(copy, pages=256, progress=within_deadline)
            if verify_db(copy) != counts:
                raise DeployError(f"SQLite backup row counts differ for {name}")
        manifest[name] = {"rows": counts, "sha256": file_digest(target), "bytes": target.stat().st_size}
    return manifest


def verify_snapshot(folder, manifest):
    for name in DATABASES:
        path = folder / name
        if file_digest(path) != manifest[name]["sha256"]:
            raise DeployError(f"Backup digest differs for {name}")
        with open_readonly(path) as db:
            if verify_db(db) != manifest[name]["rows"]:
                raise DeployError(f"Backup rows differ for {name}")


def restore_snapshot(folder, manifest, destination):
    verify_snapshot(folder, manifest)
    with tempfile.TemporaryDirectory(prefix="wearable-restore-", dir=destination) as temp:
        staged = Path(temp)
        for name in DATABASES:
            shutil.copy2(folder / name, staged / name)
        verify_snapshot(staged, manifest)
        for name in DATABASES:
            for suffix in ("-wal", "-shm"):
                (destination / (name + suffix)).unlink(missing_ok=True)
            (staged / name).replace(destination / name)


def db_schema(path):
    with open_readonly(path) as db:
        return set(db.execute("SELECT type,name,tbl_name,sql FROM sqlite_master"))


def rehearse(cfg, git, target, python, temp, report):
    start = time.monotonic()
    source = git.archive(target, temp)
    data = temp / "data"
    before = snapshot(cfg.data_dir, data)
    verify_snapshot(data, before)
    schemas = {name: db_schema(data / name) for name in DATABASES}
    sidecars = data / "segments"
    sidecars.mkdir()
    segment_dir = cfg.data_dir / "segments"
    if not segment_dir.resolve().is_relative_to(cfg.data_dir):
        raise DeployError("Sidecar directory resolves outside the data directory")
    for path in segment_dir.glob("*.json"):
        if path.is_file() and not path.is_symlink():
            shutil.copy2(path, sidecars / path.name)
    run([str(python), "-B", "-c", MIGRATION, str(data)], "Target migration rehearsal",
        cwd=source / "outputs", timeout=cfg.timeout)
    for name in DATABASES:
        with open_readonly(data / name) as db:
            after = verify_db(db)
        counts = before[name]["rows"]
        # DayIndex explicitly removes the obsolete derived identity table.
        if name == "dashboard-days.sqlite3":
            counts = {table: size for table, size in counts.items() if table != "identity"}
        if any(after.get(table) != count for table, count in counts.items()):
            raise DeployError(f"Migration changed existing table counts for {name}")
    changed = any(db_schema(data / name) != schemas[name] for name in DATABASES)
    report(f"Migration rehearsal passed for three databases ({time.monotonic()-start:.2f}s); "
           f"schema changed: {'yes' if changed else 'no'}")
    return changed


PYTHON_EXECUTABLES = {"python.exe", "pythonw.exe"}
PATH_OPTIONS = {"--data-dir", "--tls-cert", "--tls-key", "--hmac-keys", "--intake-ca",
                "--model-dir", "--speaker-model-dir", "--log"}


def windows_argv(command):
    """Use the native Windows parser, including its quote and backslash rules."""
    parse = ctypes.windll.shell32.CommandLineToArgvW
    parse.argtypes = (wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_int))
    parse.restype = ctypes.POINTER(wintypes.LPWSTR)
    release = ctypes.windll.kernel32.LocalFree
    release.argtypes = (ctypes.c_void_p,)
    release.restype = ctypes.c_void_p
    count = ctypes.c_int()
    argv = parse(command.lstrip(), ctypes.byref(count))
    if not argv:
        raise DeployError("Could not parse Windows process arguments")
    try:
        return [argv[i] for i in range(count.value)]
    finally:
        release(argv)


def normalized_args(argv, directory):
    def path(value):
        return ntpath.normcase(ntpath.normpath(ntpath.join(directory, value)))

    values = []
    script_seen = False
    for i, value in enumerate(argv):
        flag, separator, attached = value.partition("=")
        if separator and flag in PATH_OPTIONS:
            value = flag + separator + path(attached)
        elif i and argv[i - 1] in PATH_OPTIONS:
            value = path(value)
        elif not script_seen and value.lower().endswith((".py", ".pyw")):
            value = path(value)
            script_seen = True
        values.append(value)
    return values


class WindowsServices:
    INVENTORY = """
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$names = @(%s)
$tasks = @(foreach($name in $names) {
  $task = Get-ScheduledTask -TaskName $name -ErrorAction Stop
  if (@($task).Count -ne 1 -or @($task.Actions).Count -ne 1) { throw 'Ambiguous task' }
  $action = $task.Actions[0]
  [pscustomobject]@{ name=$name; state=[string]$task.State; exe=$action.Execute
                    arguments=$action.Arguments; directory=$action.WorkingDirectory }
})
$procs = @(Get-CimInstance Win32_Process -ErrorAction Stop |
  Where-Object { $_.Name -match '^pythonw?\\.exe$' } |
  ForEach-Object { [pscustomobject]@{ pid=$_.ProcessId; parent=$_.ParentProcessId
      exe=$_.Name; cmd=$_.CommandLine; bytes=$_.WorkingSetSize
      born=$_.CreationDate.ToString('o'); path=$_.ExecutablePath } })
@{ tasks=$tasks; procs=$procs } | ConvertTo-Json -Compress -Depth 5
"""

    def __init__(self, cfg):
        self.cfg = cfg
        self.actions = None
        self.commands = None

    @staticmethod
    def ps(script, label):
        out = run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                   "$ErrorActionPreference='Stop'\n" + script], label, timeout=30).stdout
        return out.decode("utf-8-sig")

    def inventory(self):
        names = ",".join(f"'{name}'" for name in self.cfg.tasks)
        return json.loads(self.ps(self.INVENTORY % names, "Task and process inventory"))

    @staticmethod
    def matches(inventory, task):
        expected = normalized_args(windows_argv("python.exe " + (task["arguments"] or ""))[1:],
                                   task["directory"])
        matches = []
        for process in inventory["procs"]:
            if (not process["cmd"] or not process["path"]
                    or process["exe"].casefold() not in PYTHON_EXECUTABLES
                    or ntpath.basename(process["path"]).casefold() not in PYTHON_EXECUTABLES):
                continue
            argv = windows_argv(process["cmd"])
            if (argv and ntpath.basename(argv[0]).casefold() in PYTHON_EXECUTABLES
                    and normalized_args(argv[1:], task["directory"]) == expected):
                matches.append(process)
        return matches

    def pair(self, inventory, task):
        processes = self.matches(inventory, task)
        expected_exe = ntpath.normcase(ntpath.normpath(task["exe"]))
        launchers = [p for p in processes
                     if ntpath.normcase(ntpath.normpath(p["path"])) == expected_exe]
        if len(launchers) == 1 and len(processes) == 2:
            launcher = launchers[0]
            child = next(p for p in processes if p["pid"] != launcher["pid"])
            direct_children = [p["pid"] for p in inventory["procs"] if p["parent"] == launcher["pid"]]
            if direct_children == [child["pid"]]:
                return launcher, child
        matching = sorted(p["pid"] for p in processes)
        launcher_ids = {p["pid"] for p in launchers}
        children = sorted(p["pid"] for p in inventory["procs"] if p["parent"] in launcher_ids)
        raise DeployError(f"Expected one launcher/child pair: {task['name']}; "
                          f"matching PIDs {matching}, launcher PIDs {sorted(launcher_ids)}, child PIDs {children}")

    def remember_pair(self, task, pair):
        self.commands[task["name"]].update((p["pid"], p["born"], p["cmd"]) for p in pair)

    def capture(self):
        inventory = self.inventory()
        self.actions = {task["name"]: task for task in inventory["tasks"]}
        if set(self.actions) != set(self.cfg.tasks):
            raise DeployError("Scheduled task names differ from configuration")
        for task in self.actions.values():
            args = task["arguments"] or ""
            directory = task["directory"]
            data = re.search(r'(?:^|\s)--data-dir\s+(?:"([^"]+)"|(\S+))(?:\s|$)', args)
            forbidden = ("--hermes-task-adapter", "--hermes-task-token-file", "hermes_review.py", "link_hermes.py")
            if (not directory or not Path(directory).resolve().is_relative_to(self.cfg.live_repo)
                    or not data or any(option in args.casefold() for option in forbidden)):
                raise DeployError("Task action is outside the expected wearable configuration")
            task_data = Path(directory) / (data[1] or data[2])
            if task_data.resolve() != self.cfg.data_dir:
                raise DeployError(f"Task data directory differs from backup source: {task['name']}")
        self.commands = {task["name"]: set() for task in inventory["tasks"]}

        def option(task, name):
            args = windows_argv("python.exe " + self.actions[task]["arguments"])[1:]
            flag = "--" + name
            for i, item in enumerate(args):
                if item == flag and i + 1 < len(args):
                    return args[i + 1]
                if item.startswith(flag + "="):
                    return item.partition("=")[2]
            return ""

        intake, dashboard = self.cfg.tasks[:2]
        host = self.cfg.intake_host or option(intake, "host")
        if not re.fullmatch(r"[a-zA-Z0-9._-]+", host):
            raise DeployError("Missing or invalid intake shutdown-probe host")
        ports = (option(intake, "port"), option(dashboard, "port"))
        if any(not re.fullmatch(r"[0-9]{1,5}", port) or not 1 <= int(port) <= 65535 for port in ports):
            raise DeployError("Missing or invalid intake/dashboard shutdown-probe port")
        self.shutdown_resources = (host, *(str(int(port)) for port in ports))

    def python(self):
        # A stale uv venv can have a python.exe file whose base interpreter
        # was removed. Test the candidate before selecting it for migrations.
        task_python = Path(self.actions[self.cfg.tasks[0]]["exe"]).with_name("python.exe")
        failures = []
        for candidate in dict.fromkeys((self.cfg.python, task_python)):
            if not candidate.is_file():
                continue
            try:
                run([str(candidate), "-B", "-c", "import fastapi, pydantic, uvicorn"],
                    "Wearable Python dependency probe", timeout=15)
            except DeployError as error:
                failures.append(str(error))
            else:
                return candidate
        reason = f": {failures[-1]}" if failures else ""
        raise DeployError("No working wearable Python interpreter" + reason)

    def verify(self):
        inventory = self.inventory()
        reports = []
        for task in inventory["tasks"]:
            name = task["name"]
            old = self.actions[name]
            if any(old[key] != task[key] for key in ("exe", "arguments", "directory")):
                raise DeployError(f"Task action changed: {name}")
            if task["state"] != "Running":
                raise DeployError(f"Task is not Running: {name}")
            parent, child = self.pair(inventory, task)
            if self.commands is not None:
                self.remember_pair(task, (parent, child))
            signature = digest(child["cmd"].encode())
            reports.append(f"{name}: Running; {parent['exe']} {parent['pid']} -> "
                           f"{child['exe']} {child['pid']}; child {child['bytes']/2**20:.1f} MiB; "
                           f"command sha256 {signature}")
        return reports

    def shutdown_probe(self, python):
        host, intake_port, dashboard_port = self.shutdown_resources
        timeout = min(self.cfg.timeout, 300)
        resources = {f"{host}:{intake_port}", f"127.0.0.1:{dashboard_port}", "after-dock.lock"}

        def unavailable(raw):
            marker = "Still unavailable: "
            for line in reversed(raw.decode("utf-8", errors="replace").splitlines()):
                if marker in line:
                    reported = [item.strip() for item in line.split(marker, 1)[1].split(",")]
                    blocked = [item for item in reported if item in resources]
                    if blocked:
                        return marker + ", ".join(blocked)
            return ""

        run([str(python), "-B", str(self.cfg.live_repo / "outputs/wait_for_shutdown.py"),
             "--data-dir", str(self.cfg.data_dir), "--intake-host", host,
             "--intake-port", intake_port, "--dashboard-port", dashboard_port, "--timeout", str(timeout)],
            "Shutdown resource probe", cwd=self.cfg.live_repo, timeout=timeout + 5, stderr_filter=unavailable)

    def change(self, action, names):
        failed = []
        for name in names:
            try:
                self.ps(f"{action}-ScheduledTask -TaskName '{name}' -ErrorAction Stop",
                        f"{action} {name}")
            except DeployError:
                failed.append(name)
        if failed:
            raise DeployError(f"{action} failed for " + ", ".join(failed))

    def stop(self):
        inventory = self.inventory()
        for task in inventory["tasks"]:
            try:
                self.remember_pair(task, self.pair(inventory, task))
            except DeployError:
                # A partial startup may have no pair. Stop the scheduled task
                # regardless, and refuse to terminate unverified process IDs.
                continue
        self.change("Stop", reversed(self.cfg.tasks))
        identities = set().union(*self.commands.values())
        for attempt in range(20):
            inventory = self.inventory()
            leftovers = [p for p in inventory["procs"] if (p["pid"], p["born"], p["cmd"]) in identities]
            ambiguous = any(self.matches(inventory, task) for task in self.actions.values())
            running = any(task["state"] == "Running" for task in inventory["tasks"])
            if not leftovers and not running and not ambiguous:
                return
            if attempt == 9 and not running:
                for p in leftovers:
                    sha = digest(p["cmd"].encode())
                    # Recheck PID, creation time and command hash in the same
                    # invocation before ending an exact leftover.
                    self.ps(f"""
$x=Get-CimInstance Win32_Process -Filter 'ProcessId={int(p["pid"])}'
if ($x -and $x.CommandLine -and $x.CreationDate.ToString('o') -eq '{p["born"]}') {{
  $h=[BitConverter]::ToString([Security.Cryptography.SHA256]::Create().ComputeHash(
    [Text.Encoding]::UTF8.GetBytes($x.CommandLine))).Replace('-','').ToLowerInvariant()
  if($h -eq '{sha}') {{ Stop-Process -Id {int(p["pid"])} -ErrorAction Stop }}
}}""", "Stop verified leftover")
            time.sleep(0.5)
        raise DeployError("Wearable tasks or exact service processes did not stop")

    def start(self):
        for task in self.inventory()["tasks"]:
            old = self.actions[task["name"]]
            if any(old[key] != task[key] for key in ("exe", "arguments", "directory")):
                raise DeployError(f"Task action changed: {task['name']}")
        self.change("Start", self.cfg.tasks)


def http_health(require_manifest):
    opener = build_opener(ProxyHandler({}), NoRedirect())
    paths = ("/", "/manifest.webmanifest", "/app.js", "/api/status")
    reports = []
    for path in paths:
        if path == "/manifest.webmanifest" and not require_manifest:
            reports.append(f"{path}: unavailable on this checkout")
            continue
        try:
            with opener.open(f"http://127.0.0.1:8766{path}", timeout=4) as response:
                if response.status != 200:
                    raise ValueError
                if path in ("/manifest.webmanifest", "/api/status"):
                    body = json.loads(response.read(1024 * 1024))
                    if not isinstance(body, dict) or path == "/api/status" and body.get("intake_up") is not True:
                        raise ValueError
        except (OSError, ValueError):
            raise DeployError(f"HTTP health check failed: {path}") from None
        reports.append(f"{path}: 200")
    return reports


def wait_health(cfg, services, health, manifest, report, *, settle=False):
    start = time.monotonic()
    end = start + cfg.timeout
    if settle:
        while time.monotonic() - start < cfg.settle_seconds:
            time.sleep(1)
    while True:
        try:
            lines = services.verify() + health(manifest)
        except DeployError:
            if time.monotonic() >= end:
                raise
            time.sleep(1)
        else:
            for line in lines:
                report(line)
            return


def failure_reason(error):
    return str(error) if isinstance(error, DeployError) else type(error).__name__


def rollback(cfg, services, health, git, previous, previous_manifest, backup, manifest,
             schema_changed, target_checked_out, moved, stashed, report):
    failures = []

    def attempt(label, action):
        try:
            action()
            return True
        except (Exception, KeyboardInterrupt) as error:
            failures.append(label)
            report(f"Rollback {label} failed: {failure_reason(error)}")
            return False

    def save_failed_target():
        folder = backup / "failed-target-databases"
        copied = snapshot(cfg.data_dir, folder)
        verify_snapshot(folder, copied)
        (folder / "sha256-manifest.json").write_text(json.dumps(copied, indent=2), encoding="utf-8")
        report(f"Saved verified failed-target databases at {folder}")

    def restore_checkout():
        if git.previous() != previous:
            git.checkout(previous[1], previous[0])

    try:
        if attempt("stop", services.stop):
            if target_checked_out:
                attempt("save failed-target databases", save_failed_target)
            restored_checkout = attempt("checkout", restore_checkout)
            if target_checked_out and not restored_checkout:
                report("Keeping current databases because the previous checkout could not be restored")
            elif target_checked_out and manifest is not None:
                current_schema_changed = True

                def compare_schemas():
                    nonlocal current_schema_changed
                    current_schema_changed = any(
                        db_schema(cfg.data_dir / name) != db_schema(backup / "databases" / name)
                        for name in DATABASES
                    )

                attempt("compare database schemas", compare_schemas)
                if schema_changed or current_schema_changed:
                    report("Restoring post-stop databases after a schema change or unverifiable schema")
                    attempt("restore databases", lambda: restore_snapshot(
                        backup / "databases", manifest, cfg.data_dir))
                else:
                    report("Keeping current databases because rehearsal and current schemas are unchanged")
            if restored_checkout:
                for source, preserved in reversed(moved):
                    def restore_file():
                        if source.exists():
                            raise DeployError("Preserved-file destination already exists")
                        shutil.copy2(preserved, source)

                    attempt(f"restore local file {source.name}", restore_file)
                for stash, patch in stashed:
                    if not attempt("apply stash", lambda: git.call("stash", "apply", "--index", stash)):
                        report(f"Resolve the tracked edit from stash {stash}; patch {patch}")
                    else:
                        report(f"Reapplied tracked edits; kept stash {stash}; patch {patch}")
        else:
            report("Rollback skipped checkout and file/database writes because services did not stop")
    finally:
        if attempt("restart", services.start):
            attempt("health verification", lambda: wait_health(
                cfg, services, health, previous_manifest, report))
    if failures:
        report(f"ROLLBACK INCOMPLETE: {', '.join(failures)}; backup retained at {backup}")
    else:
        report(f"ROLLED BACK: live HEAD {previous[1]}")


def deploy(cfg, target, dry_run, services, health=http_health, rehearsal=rehearse):
    cfg.backup_root.mkdir(parents=True, exist_ok=True)
    # mkdtemp allocates atomically even when two invocations share a timestamp.
    backup = Path(tempfile.mkdtemp(prefix=f"{timestamp()}-", dir=cfg.backup_root))
    report = Reporter(backup / "deploy.log")
    report(f"Backup directory {backup}")
    phase = "preflight"
    previous = None
    stopped = False
    target_checked_out = False
    schema_changed = False
    manifest = None
    moved = []
    stashed = []
    folder = backup / "databases"
    lock = cfg.backup_root / "deploy.lock"
    acquired = False
    try:
        try:
            with lock.open("x"):
                acquired = True
        except FileExistsError:
            raise DeployError(f"Deployment lock already exists at {lock}; confirm no run is active before removing a stale lock") from None
        git = Git(cfg.live_repo)
        previous = git.previous()
        target = git.target(target)
        report(f"Previous {previous[1]} ({previous[0] or 'detached'}); target {target}")
        if target == previous[1]:
            raise DeployError("Target already deployed")
        previous_manifest = git.require_manifest(previous[1])
        if not git.require_manifest(target):
            raise DeployError("Target lacks the required dashboard manifest")
        git.call("cat-file", "-e", f"{target}:outputs/wait_for_shutdown.py",
                 label="Verify target shutdown probe exists")
        services.capture()
        host, intake_port, dashboard_port = services.shutdown_resources
        report(f"Shutdown probe: intake {host}:{intake_port}; dashboard 127.0.0.1:{dashboard_port}")
        wait_health(cfg, services, health, previous_manifest, report)
        python = services.python()
        if not python.is_file():
            raise DeployError("Wearable Python executable is missing")
        interpreter = "configured venv" if python == cfg.python else "Intake task Python fallback"
        report(f"Interpreter: {interpreter} ({python})")
        pending_files(git, target, cfg.collision_allowlist)

        phase = "rehearsal"
        with tempfile.TemporaryDirectory(prefix="wearable-rehearsal-") as directory:
            schema_changed = rehearsal(cfg, git, target, python, Path(directory), report)
        if dry_run:
            report("DRY RUN PASS: stop tasks, verify backup, preserve local edits, detach target, start and verify")
            return True

        phase = "stop"
        stopped = True
        services.stop()
        phase = "post-stop backup"
        copied = snapshot(cfg.data_dir, folder)
        verify_snapshot(folder, copied)
        (folder / "sha256-manifest.json").write_text(json.dumps(copied, indent=2), encoding="utf-8")
        manifest = copied
        for name, entry in manifest.items():
            report(f"{folder / name}: integrity ok; {entry['bytes']} bytes; rows {entry['rows']}")
        phase = "preserve local edits"
        if git.previous() != previous:
            raise DeployError("Live HEAD changed during rehearsal")
        preserve(git, pending_files(git, target, cfg.collision_allowlist), backup, moved, stashed, report)
        phase = "checkout"
        git.checkout(target)
        target_checked_out = True
        phase = "shutdown resource probe"
        services.shutdown_probe(python)
        phase = "startup"
        services.start()
        phase = "health verification"
        wait_health(cfg, services, health, True, report, settle=True)
        report(f"SUCCESS: live HEAD {git.sha()}; rollback not needed")
        return True
    except (Exception, KeyboardInterrupt) as error:
        report(f"FAILED during {phase}: {failure_reason(error)}")
        if stopped:
            rollback(cfg, services, health, git, previous, previous_manifest, backup, manifest,
                     schema_changed, target_checked_out, moved, stashed, report)
        return False
    finally:
        if acquired:
            lock.unlink(missing_ok=True)


def cli():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live-repo", type=Path)
    parser.add_argument("--target", required=True)
    parser.add_argument("--backup-root", type=Path)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--config", type=Path, help="JSON overrides for the local deployment configuration")
    args = parser.parse_args()
    try:
        data = json.loads(args.config.read_text(encoding="utf-8")) if args.config else {}
        for key in ("live_repo", "backup_root"):
            if getattr(args, key) is not None:
                data[key] = getattr(args, key)
        for key in ("live_repo", "backup_root", "data_dir", "python"):
            if key in data:
                data[key] = Path(data[key])
        cfg = Config(**data)
        if os.name != "nt":
            raise DeployError("Deployment requires Windows")
        if Path(__file__).resolve().is_relative_to(cfg.live_repo):
            raise DeployError("Run the deploy script from a separate checkout or archive")
        return 0 if deploy(cfg, args.target, args.dry_run, WindowsServices(cfg)) else 1
    except (Exception, KeyboardInterrupt) as error:
        reason = str(error) if isinstance(error, DeployError) else type(error).__name__
        print(f"Deployment setup failed: {reason}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(cli())
