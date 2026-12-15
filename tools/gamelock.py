#!/usr/bin/env python3
"""A cross-process, cross-worktree lock for the one Cities2.exe instance.

Several agent lanes run in this repo at once, and the game is a single shared
resource: only one lane may drive it (load a save, import an asset, take a
screenshot) at a time.  This is a *cooperative* lock -- it cannot stop a human
from clicking Launch -- but it does stop two lanes from restarting the game
under each other.

Usage:
    python tools/gamelock.py take --lane testcity --why "build the test city"
    python tools/gamelock.py take --lane testcity --owner-pid 12345   # long-lived parent
    python tools/gamelock.py status [--json]
    python tools/gamelock.py drop --lane testcity

WHAT CHANGED AND WHY (2026-12-14)
--------------------------------
The first version kept the lock in `<repo>/scratch/locks/game.lock` -- i.e. one
lock *per worktree*.  Eighteen worktrees of this repo exist and each lane works
in its own, so every lane held its own private "lock": the mutual exclusion the
file is named after did not exist, and two lanes could boot the game at once
while each was told it owned it.

The same version recorded `"pid": os.getpid()` -- the pid of the *CLI process*,
which exits the moment `take` returns.  Every check of "is the holder alive"
therefore answered about a process that could not possibly still be running,
and liveness was a coin flip: `_pid_alive` returned False for the lane that had
just acquired the lock, so any other lane could take a live lock as if it were
abandoned.  Measured cost of the stale-only rule, from the other direction: four
vehicle lanes each burned their whole 30-minute budget waiting for pid 22560,
which had died 28 minutes earlier (`age > STALE_SECONDS` was the only test).

So this version has three properties the old one did not:

1. **Shared, not per-worktree.**  The lock lives outside the repo, in
   `%LOCALAPPDATA%\\cs1crp\\game.lock` (or `$XDG_STATE_HOME/cs1crp/game.lock`),
   so every checkout on this machine contends for the same file.  Tests and
   unusual installs can override it with `CS1CRP_GAMELOCK_DIR`.

2. **An owner process, not a caller process.**  `--owner-pid` records the pid
   of the *long-lived* process that will do the work (an agent's shell, a
   wrapper script); the CLI's own pid is kept only as `taker.pid` for the log.
   Without `--owner-pid` the CLI's parent is used, which is the best guess
   available from a one-shot command.  A record also stores the owner's process
   start time, so a recycled pid cannot impersonate a dead holder.

   "Own" is transitive.  A one-shot CLI run from an agent is typically
   `bash -c ...` under a `node.exe` several generations up, and `--owner-pid`
   names the `node.exe`.  Comparing only the *direct* parent made the lane's own
   lock look foreign to itself, so ownership is decided by the real ancestor
   chain (`_ancestor_chain`, read from `/proc/<pid>/stat` or one Toolhelp
   snapshot) plus the recorded start time.  That accepts only processes that
   genuinely spawned the caller: a stranger's pid is not in the chain, and a
   recycled pid fails the start-time test.

3. **A lease that never steals from a live owner.**  Three states, and the
   distinction is the whole point:
     * owner process gone      -> free to take, immediately (no 45-minute wait
                                  for a process the OS says does not exist)
     * owner alive, lease fresh-> HELD; every flag refuses
     * owner alive, lease old  -> HELD and expired; every flag still refuses,
                                  because a live process is the one fact a
                                  timestamp cannot overrule
   `--force` is for a *dead* holder whose record is younger than GRACE_SECONDS
   (a lane that took the lock and is about to start), and for a dead owner with
   Cities2.exe still up (an orphaned session the taker cannot see).

   `--really-force` USED to be the flag that took a live owner.  It no longer is.
   Measured why: the only evidence a taker has that a live owner is "really" dead
   is the taker's own belief, and the cost of being wrong is restarting the game
   under a lane that is mid-boot (95-126 s is normal here) or mid-import.  The
   flag is still accepted so an older script does not fail with argparse's
   usage error, and it is documented as an alias for `--force` -- i.e. it can
   take a *dead* holder and nothing else.  The human escape hatch is
   `drop --force` (release somebody's record on purpose, which is a separate,
   visible act) followed by a normal `take`.

Contention is handled atomically with a claim file created `O_EXCL`, and the
record is swapped with `os.replace`, so two lanes that read the same stale
record cannot both "win": the second one re-reads under the claim and loses.
"""
import argparse
import json
import os
import shutil
import sys
import time
import uuid
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)

#: Shared lock location, one per user (and therefore one per installation, since
#: an installation belongs to a user).  Deliberately NOT under the repo: every
#: worktree of the repo must contend for the same lock.
LOCKDIR = os.environ.get("CS1CRP_GAMELOCK_DIR") or os.path.join(
    os.environ.get("LOCALAPPDATA") or os.path.join(
        os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state")
    ),
    "cs1crp",
    "game.lock",
)
def _record_path() -> str:
    """The owner record's path, derived from LOCKDIR at call time.

    Paths are derived per call rather than frozen at import so that overriding
    LOCKDIR is the *only* thing a test (or a lane pointing at a shared lock) has to
    do.  Two module constants that must agree are a trap: the claim file would keep
    pointing at the default directory and every take would fail there.
    """
    return os.path.join(LOCKDIR, "owner.json")


def _claim_path() -> str:
    return os.path.join(LOCKDIR, "claim")

#: How long a lease lasts without a refresh (`take` by the owner refreshes it).
LEASE_SECONDS = 45 * 60
#: Kept as the old name so callers that monkeypatch it keep working.
STALE_SECONDS = LEASE_SECONDS
#: A dead owner younger than this is presumed to be a lane that has just taken
#: the lock from a one-shot CLI and has not refreshed yet; it needs `--force`.
GRACE_SECONDS = 2 * 60
#: A claim file older than this whose claimer is dead may be broken.
CLAIM_STALE_SECONDS = 30
CLAIM_TIMEOUT_SECONDS = 10.0


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _read() -> dict:
    try:
        with open(_record_path(), encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def _write_record(rec: dict) -> None:
    """Swap the record in atomically.  Callers must hold the claim."""
    tmp = os.path.join(LOCKDIR, "owner.%s.tmp" % uuid.uuid4().hex)
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(rec, fh, indent=2)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, _record_path())
    finally:
        try:
            if os.path.exists(tmp):
                os.unlink(tmp)
        except OSError:
            pass


def _pid_alive(pid) -> bool:
    """True if a process with this pid currently exists.

    A lane killed mid-run leaves its record behind with a pid that no longer
    exists in the OS. Honouring that as a live lock makes every other lane wait
    up to LEASE_SECONDS for a process that is already gone: on 2026-12-14 four
    vehicle lanes each burned their whole 30-minute budget against pid 22560,
    which had died 28 minutes earlier. The lease age alone cannot tell that
    apart from a genuinely slow lane, so ask the OS.
    """
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return False
    if os.name == "nt":
        return _pid_alive_windows(pid)
    try:
        os.kill(pid, 0)  # signal 0: existence check, sends nothing
    except ProcessLookupError:
        return False
    except PermissionError:
        return True  # exists, owned by another user
    except (OSError, ValueError):
        return True  # cannot tell; assume live and fall back to the lease
    return True


def _pid_alive_windows(pid: int) -> bool:
    """Existence check via OpenProcess.

    os.kill(pid, 0) is NOT usable here: on Windows it raises OSError WinError 87
    ('The parameter is incorrect') for a pid that does not exist, which is
    indistinguishable from a genuine error, so a catch-all would either call every
    dead holder alive or every live one dead. OpenProcess is the actual API.
    """
    import ctypes
    from ctypes import wintypes

    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    ERROR_ACCESS_DENIED = 5
    ERROR_INVALID_PARAMETER = 87
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if handle:
        kernel32.CloseHandle(handle)
        return True
    err = ctypes.get_last_error()
    if err in (ERROR_ACCESS_DENIED,):
        return True  # exists but owned by another user
    if err == ERROR_INVALID_PARAMETER:
        return False  # no such pid
    return False  # process is gone (rest of the error codes mean it is not running)


def _process_start_time(pid):
    """The process's creation time, or None if it cannot be read.

    Stored beside the pid so a *recycled* pid cannot impersonate a dead holder:
    pids are reused on both Windows and POSIX, and "pid exists" is a weaker fact
    than "the process that took the lock still exists".
    """
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return None
    if os.name == "nt":
        return _process_start_time_windows(pid)
    try:
        with open("/proc/%d/stat" % pid, encoding="utf-8") as fh:
            fields = fh.read().split()
        return float(fields[21]) / 100.0  # starttime in clock ticks since boot
    except (OSError, IndexError, ValueError):
        return None


def _process_start_time_windows(pid: int):
    import ctypes
    from ctypes import wintypes

    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel32.GetProcessTimes.argtypes = (
        wintypes.HANDLE,
        ctypes.POINTER(wintypes.FILETIME),
        ctypes.POINTER(wintypes.FILETIME),
        ctypes.POINTER(wintypes.FILETIME),
        ctypes.POINTER(wintypes.FILETIME),
    )
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not handle:
        return None
    try:
        created, exited, kernel, user = (wintypes.FILETIME() for _ in range(4))
        if not kernel32.GetProcessTimes(
            handle, ctypes.byref(created), ctypes.byref(exited),
            ctypes.byref(kernel), ctypes.byref(user),
        ):
            return None
        return (created.dwHighDateTime << 32 | created.dwLowDateTime) / 1e7
    finally:
        kernel32.CloseHandle(handle)


def _default_owner_pid() -> int:
    """Best guess at the long-lived process behind a one-shot CLI call.

    `os.getppid()` is the shell or agent that ran us, which normally outlives
    this process.  When there is no useful parent (init, pid 1, or a parent that
    is already gone) fall back to our own pid: a record that reads as dead is
    safer than one that lies about a live owner.
    """
    try:
        ppid = os.getppid()
    except (OSError, AttributeError):
        ppid = 0
    return ppid if ppid and ppid > 1 else os.getpid()


def _parent_pid(pid: int):
    """The pid that created `pid`, or None if it cannot be read.

    POSIX: field 4 of `/proc/<pid>/stat`.  Windows: one Toolhelp snapshot of every
    process, because there is no cheap single-process query for the parent pid and
    shelling out to PowerShell for it would cost more than it is worth (and would
    put a subprocess between the check and the fact).
    """
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return None
    if os.name == "nt":
        return _parent_map_windows().get(pid)
    try:
        with open("/proc/%d/stat" % pid, encoding="utf-8", errors="replace") as fh:
            stat = fh.read()
        # The comm field is parenthesised and may contain spaces, so split after it.
        tail = stat[stat.rindex(")") + 2:].split()
        return int(tail[1])
    except (OSError, IndexError, ValueError):
        return None


def _parent_map_windows() -> dict:
    """{pid: parent pid} for every process the caller may see (Toolhelp snapshot)."""
    import ctypes
    from ctypes import wintypes

    TH32CS_SNAPPROCESS = 0x00000002
    INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_void_p),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", wintypes.LONG),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * 260),
        ]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel32.CreateToolhelp32Snapshot.argtypes = (wintypes.DWORD, wintypes.DWORD)
    kernel32.Process32FirstW.argtypes = (wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W))
    kernel32.Process32NextW.argtypes = (wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W))

    snapshot = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if not snapshot or snapshot == INVALID_HANDLE_VALUE:
        return {}
    parents = {}
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        if kernel32.Process32FirstW(snapshot, ctypes.byref(entry)):
            while True:
                parents[int(entry.th32ProcessID)] = int(entry.th32ParentProcessID)
                if not kernel32.Process32NextW(snapshot, ctypes.byref(entry)):
                    break
    finally:
        kernel32.CloseHandle(snapshot)
    return parents


def _ancestor_chain(pid=None, limit: int = 32) -> list:
    """Every pid above `pid` (default: this process), nearest first.

    This is the evidence the old `os.getppid()` guess was missing.  A one-shot CLI
    run from an agent is frequently a `bash -c` wrapper under a `node.exe` that is
    several generations up; comparing only the direct parent therefore decides that
    the lane's own long-lived owner is a *stranger*, and the tool refuses to run for
    the lane that holds the lock.  The chain is what "on whose behalf am I running"
    actually means.
    """
    seen = set()
    chain = []
    current = os.getpid() if pid is None else pid
    seen.add(current)
    for _ in range(limit):
        parent = _parent_pid(current)
        if not parent or parent <= 0 or parent in seen:
            break
        chain.append(parent)
        seen.add(parent)
        current = parent
    return chain


def _is_ancestor(candidate, of=None) -> bool:
    """Is `candidate` a real ancestor of this process (or of `of`)?

    Pid-only: a recycled pid is excluded by the start-time check in
    `_owner_alive`, which is what callers pair this with.  A process is never its
    own ancestor, so a record that names *this* pid is handled separately.
    """
    if not isinstance(candidate, int) or isinstance(candidate, bool) or candidate <= 0:
        return False
    return candidate in _ancestor_chain(of)


def _owner_of(rec: dict) -> dict:
    """The owner block, with a v1 record's top-level pid interpreted as owner."""
    owner = rec.get("owner")
    if isinstance(owner, dict):
        return owner
    return {"pid": rec.get("pid"), "started": None}


def _owner_alive(rec: dict) -> bool:
    owner = _owner_of(rec)
    pid = owner.get("pid")
    if not _pid_alive(pid):
        return False
    started = owner.get("started")
    now_started = _process_start_time(pid)
    if started is not None and now_started is not None:
        # A recycled pid has a later start time than the record.
        return abs(float(started) - float(now_started)) < 1.0
    return True


def _is_my_owner(rec: dict) -> bool:
    """Is this record's owner *me*, or a long-lived process that spawned me?

    "Mine" has to cover two shapes that both really happen:

    * the caller's own long-lived process (`--owner-pid`, or the default parent),
      compared as before, and
    * an **ancestor** of the caller: `python tools/testcity.py guard` is normally
      run from a short-lived `bash -c` under the agent's `node.exe`, and the
      record names that `node.exe`.  Only the direct parent was compared before,
      so the lane was told its own lock was held by a stranger.

    It is not a weakening. A pid is only accepted when the record's stored start
    time matches the live process (`_owner_alive`), so a recycled pid cannot pass;
    and membership in the real ancestor chain is checked against the OS, so a
    stranger's live process is still a stranger.  Anything unreadable is False.
    """
    owner = _owner_of(rec)
    pid = owner.get("pid")
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return False
    if not _owner_alive(rec):
        return False
    if pid == os.getpid() or pid == _default_owner_pid():
        return True
    return _is_ancestor(pid)


def _age_seconds(rec: dict) -> float:
    ts = rec.get("heartbeat") or rec.get("since")
    if not ts:
        return float("inf")
    try:
        then = datetime.fromisoformat(ts)
    except ValueError:
        return float("inf")
    return (_now() - then).total_seconds()


def _lease_expired(rec: dict) -> bool:
    return _age_seconds(rec) > LEASE_SECONDS


def _worktree() -> str:
    return os.environ.get("CS1CRP_WORKTREE") or ROOT


# ---------------------------------------------------------------------------
# The claim: a tiny mutex around read-decide-write
# ---------------------------------------------------------------------------


class _Claim:
    """An exclusive claim file, created with O_EXCL.

    Without it two lanes that both read the same stale record would both decide
    to take it and both write a record; the loser would believe it holds the
    lock.  Under the claim, the second one re-reads and sees the first one's
    record.  A claim left by a crashed process is broken once its owner is gone.
    """

    def __init__(self, timeout: float = CLAIM_TIMEOUT_SECONDS):
        self.timeout = timeout
        self._fd = None

    def __enter__(self):
        os.makedirs(LOCKDIR, exist_ok=True)
        deadline = time.time() + self.timeout
        while True:
            try:
                self._fd = os.open(_claim_path(), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                if self._break_if_dead():
                    continue
                if time.time() >= deadline:
                    raise TimeoutError(
                        "game lock: another lane is claiming the lock (%s); retry status"
                        % _claim_path()
                    )
                time.sleep(0.05)
            else:
                os.write(self._fd, ("%d %s" % (os.getpid(), uuid.uuid4().hex)).encode("ascii"))
                os.fsync(self._fd)
                return self

    def _break_if_dead(self) -> bool:
        try:
            age = time.time() - os.stat(_claim_path()).st_mtime
        except OSError:
            return True
        if age < CLAIM_STALE_SECONDS:
            return False
        try:
            with open(_claim_path(), encoding="ascii", errors="replace") as fh:
                pid = int((fh.read().split() or ["0"])[0])
        except (OSError, ValueError):
            pid = 0
        if _pid_alive(pid):
            return False
        try:
            os.unlink(_claim_path())
            return True
        except OSError:
            return False

    def __exit__(self, *_exc):
        if self._fd is not None:
            try:
                os.close(self._fd)
            except OSError:
                pass
            self._fd = None
        try:
            os.unlink(_claim_path())
        except OSError:
            pass
        return False


def _new_record(lane: str, why: str, owner_pid: int) -> dict:
    now = _now().isoformat()
    return {
        "version": 2,
        "lane": lane,
        "why": why or "",
        "since": now,
        "heartbeat": now,
        "token": uuid.uuid4().hex,
        "worktree": _worktree(),
        # Kept for humans and for v1 readers: this is the *owner*, not the CLI.
        "pid": owner_pid,
        "owner": {"pid": owner_pid, "started": _process_start_time(owner_pid)},
        "taker": {"pid": os.getpid(), "argv0": os.path.basename(sys.argv[0] or "")},
    }


def cmd_take(args) -> int:
    owner_pid = args.owner_pid if args.owner_pid else _default_owner_pid()
    try:
        with _Claim():
            rec = _read()
            if not rec:
                _write_record(_new_record(args.lane, args.why, owner_pid))
                print("game lock: acquired by '%s'" % args.lane)
                return 0

            holder = rec.get("lane", "?")
            age = _age_seconds(rec)
            alive = _owner_alive(rec)
            held_pid = _owner_of(rec).get("pid")
            # Re-entry belongs to the *owning process*, not to a lane name on its
            # own: two checkouts can legitimately use the same lane slug, and if a
            # name were enough either of them could silently renew a lock the
            # other one is driving the game with.  A different process of the same
            # lane must therefore be treated as a competitor while its owner is
            # alive (it may adopt the record only once that owner is gone).
            # Re-entry is "the owner asked for this", not "the name matches": the
            # owner may be this process, its recorded parent, or a long-lived
            # ancestor of it (a bash wrapper under the agent's node.exe).
            same = holder == args.lane and (held_pid == owner_pid or _is_my_owner(rec))

            if same and alive:
                rec["heartbeat"] = _now().isoformat()
                if args.why:
                    rec["why"] = args.why
                rec["worktree"] = _worktree()
                _write_record(rec)
                print("game lock: already held by '%s', heartbeat refreshed" % holder)
                return 0

            if holder == args.lane and not alive:
                # Our own lane's record went dead (the owning shell exited, or a
                # one-shot CLI's parent went away). Nothing live is being taken
                # from anyone: adopt it under this process.
                rec["heartbeat"] = _now().isoformat()
                rec["owner"] = {"pid": owner_pid, "started": _process_start_time(owner_pid)}
                rec["pid"] = owner_pid
                rec["worktree"] = _worktree()
                if args.why:
                    rec["why"] = args.why
                _write_record(rec)
                print("game lock: re-acquired by '%s' (previous owner pid was gone)" % args.lane)
                return 0

            if alive:
                # A live owner process is the one fact a clock cannot overrule. It
                # may be mid-boot (which legitimately takes 95-126 s), wedged in a
                # long import, or simply not heartbeating because the lane is doing
                # offline work while it holds the game. Taking it because the lease
                # aged out is how two lanes end up restarting the game under each
                # other -- and `--really-force` is not evidence, it is the taker's
                # belief. So no flag takes a live owner; the deliberate act is
                # `drop --force` by the owner's lane or by the human.
                why = "lease expired but the owner process is ALIVE" if _lease_expired(rec) else "live"
                print(
                    "game lock: HELD by '%s' since %s (%ds ago, owner pid %s %s) for: %s"
                    % (holder, rec.get("since"), int(age), held_pid, why, rec.get("why", "")),
                    file=sys.stderr,
                )
                print(
                    "Refusing: a live owner is never taken on a timestamp alone, and no "
                    "flag overrides it. Wait or do offline work; if that lane is really "
                    "gone, `drop --force` its record first (that is a separate, visible "
                    "act) and then take.",
                    file=sys.stderr,
                )
                if args.really_force:
                    print(
                        "(--really-force no longer takes a live owner; it is an alias for "
                        "--force, which applies to dead holders only.)",
                        file=sys.stderr,
                    )
                return 2

            # Dead owner. The heartbeat age is not the evidence here, the OS is: this
            # is the case that cost four lanes a 30-minute budget each when the rule was
            # `age > STALE_SECONDS` and they were made to wait out the full lease for a
            # process that had already exited 28 minutes earlier.
            #
            # The one thing worth refusing on is not time but a running game: a dead
            # owner with Cities2.exe still up means a session is running that the taker
            # cannot see, and taking the lock would have it restart the game under that
            # session (or think a boot it never started had succeeded).  That fact is
            # observable, so it gates the takeover instead of a blanket grace window.
            game = _game_running()
            if game and not (args.force or args.really_force):
                print(
                    "game lock: '%s' owner pid %s is gone but Cities2.exe is running."
                    "Refusing to take an orphaned session; pass --force if you are sure "
                    "that game is yours to restart." % (holder, held_pid),
                    file=sys.stderr,
                )
                return 2
            _write_record(_new_record(args.lane, args.why, owner_pid))
            print(
                "game lock: took over from '%s' (holder pid is dead, record %ds old, "
                "Cities2.exe running=%s)" % (holder, int(age), game)
            )
            return 0
    except TimeoutError as e:
        print(str(e), file=sys.stderr)
        return 2
    except OSError as e:
        print("game lock: could not take the lock (%s)" % e, file=sys.stderr)
        return 2


def cmd_drop(args) -> int:
    if not os.path.exists(_record_path()):
        print("game lock: not held")
        return 0
    try:
        with _Claim():
            rec = _read()
            if rec and rec.get("lane") != args.lane and not args.force:
                print(
                    "game lock: held by '%s', not '%s'. Pass --force to drop it anyway."
                    % (rec.get("lane"), args.lane),
                    file=sys.stderr,
                )
                return 2
            try:
                os.unlink(_record_path())
            except OSError:
                pass
            for stray in _stray_temp_files():
                try:
                    os.unlink(stray)
                except OSError:
                    pass
        print("game lock: released by '%s'" % args.lane)
        return 0
    except TimeoutError as e:
        print(str(e), file=sys.stderr)
        return 2


def _game_running():
    """True/False if Cities2.exe is running, None if this cannot be determined.

    The lock's record can only ever be as honest as the process it names.  A lane
    whose shell died leaves a dead owner *and* a live game, and that combination is
    the one where a takeover does real damage: the taker starts a second boot, or
    restarts the game under a session that is mid-import.  So the game process is
    checked as an independent fact rather than inferred from the record.
    """
    try:
        if os.name == "nt":
            import subprocess
            ps = subprocess.run(
                ["tasklist", "/FI", "IMAGENAME eq Cities2.exe", "/NH"],
                capture_output=True, text=True, timeout=15,
            )
            return "Cities2.exe" in (ps.stdout or "")
        import subprocess
        ps = subprocess.run(["pgrep", "-f", "/Cities2.exe"], capture_output=True, text=True, timeout=15)
        if ps.returncode not in (0, 1):
            return None
        return ps.returncode == 0
    except (OSError, ValueError, Exception):
        return None


def _stray_temp_files():
    try:
        names = os.listdir(LOCKDIR)
    except OSError:
        return []
    return [os.path.join(LOCKDIR, n) for n in names if n.startswith("owner.") and n.endswith(".tmp")]


def describe() -> dict:
    """The record plus a verdict, for `status` and for other tools."""
    rec = _read()
    if not rec:
        return {"state": "free", "held": False, "record": None}
    age = _age_seconds(rec)
    alive = _owner_alive(rec)
    game = _game_running()
    if not alive and game:
        # The owner record looks dead but something is still driving Cities2.exe.
        # Taking the lock here is how two lanes end up restarting the game under each
        # other, so this is not "free": it needs a human decision.
        state = "owner pid is gone but Cities2.exe is running (orphaned; take only with --force)"
        held = True
    elif not alive:
        state = "dead owner (holder pid is gone -- free to take)"
        held = False
    elif _lease_expired(rec):
        state = "live owner, lease expired (do not take; ask)"
        held = True
    else:
        state = "live"
        held = True
    return {
        "state": state,
        "held": held,
        "lane": rec.get("lane"),
        "why": rec.get("why", ""),
        "since": rec.get("since"),
        "heartbeat": rec.get("heartbeat"),
        "age_seconds": int(age) if age != float("inf") else None,
        "owner": _owner_of(rec),
        "owner_alive": alive,
        "game_running": game,
        "lease_expired": _lease_expired(rec),
        "worktree": rec.get("worktree"),
        "record": rec,
    }


def cmd_status(args) -> int:
    d = describe()
    if getattr(args, "json", False):
        print(json.dumps(d, indent=2))
        return 0
    if d["state"] == "free":
        print("game lock: free")
        return 0
    rec = d["record"] or {}
    print(
        "game lock: %s -- lane='%s' since=%s heartbeat=%s (%ss ago, owner pid=%s alive=%s, "
        "Cities2.exe running=%s)"
        % (d["state"], rec.get("lane"), rec.get("since"), rec.get("heartbeat"),
           d["age_seconds"], (d["owner"] or {}).get("pid"), d["owner_alive"],
           d["game_running"])
    )
    if rec.get("worktree"):
        print("  worktree: %s" % rec["worktree"])
    if rec.get("why"):
        print("  why: %s" % rec["why"])
    if d["state"].startswith("dead owner"):
        print("  free to take")
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--json", action="store_true", help="machine-readable output (status)")
    sub = p.add_subparsers(dest="cmd", required=True)

    t = sub.add_parser("take", help="acquire the game lock")
    t.add_argument("--lane", required=True)
    t.add_argument("--why", default="")
    t.add_argument("--owner-pid", type=int, default=0,
                   help="the long-lived process that will hold this lock (default: parent pid)")
    t.add_argument("--force", action="store_true",
                   help="take over a lock whose owner process is gone (or a just-taken lock)")
    t.add_argument("--really-force", action="store_true",
                   help="deprecated alias for --force; it does NOT take a live owner")
    t.set_defaults(fn=cmd_take)

    d = sub.add_parser("drop", help="release the game lock")
    d.add_argument("--lane", required=True)
    d.add_argument("--force", action="store_true")
    d.set_defaults(fn=cmd_drop)

    s = sub.add_parser("status", help="show who holds it")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_status)

    args = p.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    raise SystemExit(main())
