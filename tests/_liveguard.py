"""Fail-closed guard: an offline test run may never touch the live game.

WHY THIS EXISTS (measured, 2026-12-14)
--------------------------------------
`python -m pytest tests/test_live_shot_overlay.py tests/test_testcity_guard.py -q`
was observed -- from the OS process tree -- to launch a real `Cities2.exe` while
holding no game lock.  Test files that are *supposed* to be offline reached the
game: it loaded a save, and the game autosaves every 60 s while a city is open.
Other lanes were waiting on that single shared instance, and the only reason
nothing was lost is that the city that came up happened to be the test city.

That is not a bug in one test, it is a missing invariant.  `tools/` is full of
functions that boot, stop, import into and screenshot the game, and any test that
calls one of them -- directly, through a helper, or because a mock no longer
matches a renamed function -- drives the real installation.  Per-test mocks are
the wrong place to enforce this: they have to be repeated in every test and they
go stale silently.  So the guard sits on the two boundaries every path to the
game must cross:

  * process creation (`subprocess.Popen`/`run`/`call`/`check_*`, `os.system`,
    `os.popen`, `os.startfile`), and
  * socket connect, which is the only way to reach the bridge on port 8787.

Both raise `LiveGameBlocked` instead of proceeding.  The block is a hard error,
not a skip: a test that reaches for the game has a wrong premise, and a skip
would quietly delete coverage.

Blocking alone is not enough, so an attempt is *also* recorded, and the session
fails at the end even if a test caught the exception and carried on -- otherwise
"the guard fired" and "the suite is green" would be the same output.

How to legitimately test against a live game
--------------------------------------------
`CS2_RUN_LIVE=1` (or the `--run-live` flag, which sets it and prints what that
means) enables the whole process at once.  Take `tools/gamelock.py` first.  Live
runs are opt-in per process, never per test, so no offline run can inherit the
permission by accident.
"""
from __future__ import annotations

import os
import socket
import subprocess
import sys

LIVE_ENV = "CS2_RUN_LIVE"
#: Marker set in the environment of every child of an offline run (see
#: tests/conftest.py). It is informational -- the block itself is decided by
#: `LIVE_ENV` -- but it makes a leaked child's traceback say which run it came
#: from, which is the difference between a five-minute fix and an hour of doubt.
OFFLINE_ENV = "CS1CRP_OFFLINE_TESTS"
#: The bridge mod's port. Any connection to it during an offline run is a mistake.
BRIDGE_PORT = 8787
GAME_IMAGE = "cities2.exe"

#: `testcity.py` subcommands that act on the installation rather than read it.
TESTCITY_DRIVING = {"boot", "install", "rail", "consist", "shot"}
#: Scripts that boot, place into or screenshot the game on their own.
LIVE_SCRIPTS = {"live_shot.py", "asset_reimport.py"}
#: Programs that stop a process. Only a kill aimed at the game is blocked.
STOP_PROGRAMS = {"taskkill", "pkill", "kill", "killall", "stop-process", "tskill"}
#: Read-only process queries. These may legitimately mention Cities2.exe --
#: `testcity.status()` and `gamelock.status` are built on them, and they cannot
#: change the world -- so they are the one place the name is allowed through.
#: Deliberately only the four that cannot act: `powershell`/`wmic` are *not* here
#: even though they are often used to query, because `powershell -c Stop-Process`
#: is also a powershell call and the name alone cannot tell the two apart.
READONLY_PROBES = {"tasklist", "taskquery", "pgrep", "ps"}
#: Anything that mentions the game or the Steam launcher protocol is a drive
#: attempt, including the shape that has no exe in it at all:
#: `os.startfile("steam://rungameid/949230")` starts the game through Steam.
GAME_TOKENS = ("cities2", "cities 2", "steam://", "rungameid")

#: Every blocked attempt, so a swallowed block still fails the session.
ATTEMPTS: list[dict] = []
#: Set while the guard's own tests deliberately trip it.
_EXPECTING = 0


class LiveGameBlocked(RuntimeError):
    """Raised when an offline test tries to drive the installed game."""


def live_allowed() -> bool:
    return os.environ.get(LIVE_ENV, "") == "1"


def _basename(arg) -> str:
    if not isinstance(arg, str):
        return ""
    return os.path.basename(arg.replace("\\", "/")).lower()


def _as_args(cmd) -> list[str]:
    """Whatever `subprocess` accepts, flattened to a list of strings."""
    if cmd is None:
        return []
    if isinstance(cmd, bytes):
        cmd = cmd.decode("utf-8", "replace")
    if isinstance(cmd, os.PathLike):
        cmd = os.fspath(cmd)
    if isinstance(cmd, str):
        # A command line rather than a program list: keep it whole for the report.
        return [cmd]
    try:
        return [str(a) for a in cmd]
    except TypeError:
        return [str(cmd)]


def block_reason(cmd, shell: bool = False) -> "str | None":
    """Why this process creation is not allowed in an offline run, or None.

    Deliberately generous about what counts as "the game": a program whose
    *basename* is Cities2.exe, a kill aimed at anything named like it, the scripts
    that can boot it, `testcity.py` in a driving subcommand, and the bridge port.
    Being over-strict here costs one lane one explicit opt-in; being lax costs a
    save.
    """
    args = _as_args(cmd)
    if not args:
        return None
    bases = [_basename(a) for a in args]
    lowered = [a.replace("\\", "/").lower() for a in args]

    if bases[0] in READONLY_PROBES:
        # A query that cannot change the world. `testcity.status()` and
        # `gamelock.status` are built on exactly these, and the guard's own live
        # banner calls `tasklist` -- blocking them would block the lock tooling.
        return None

    # A shell command line is one string: it has to be judged as text, because the
    # program that ends up running is inside it (`cmd /c "start ... Cities2.exe"`).
    single_string = len(args) == 1 or shell
    joined = " ".join(lowered)
    if single_string and any(t in joined for t in GAME_TOKENS):
        if "steam://" in joined or "rungameid" in joined:
            return "start the game through Steam"
        return "launch the game (Cities2.exe)"

    # List form is judged per argument: a *string argument* that merely names the
    # game is not a launch. `python -c "... Cities2.exe ..."` runs a Python program
    # whose own `subprocess` call is what needs blocking, and blocking the parent
    # here would forbid the very test that proves the child guard works.
    if any(b in STOP_PROGRAMS for b in bases) and any(
            t in lowered[i] for i, b in enumerate(bases) if b not in STOP_PROGRAMS
            for t in GAME_TOKENS):
        return "stop the game (Cities2.exe)"
    if GAME_IMAGE in bases:
        return "launch the game (Cities2.exe)"

    for arg, base in zip(args, bases):
        low = (arg or "").lower()
        if "steam://" in low or "rungameid" in low:
            return "start the game through Steam"          # os.startfile has no program name
        if base in LIVE_SCRIPTS:
            return "run %s, which boots / places into / screenshots the game" % base
        if base == "testcity.py":
            tail = [a.lower() for a in args[args.index(arg) + 1:]]
            hit = [t for t in tail if t in TESTCITY_DRIVING]
            if hit:
                return "drive the test city (testcity.py %s)" % hit[0]
        if ":%d" % BRIDGE_PORT in low:
            return "call the deployed bridge on port %d" % BRIDGE_PORT

    return None


def _record(kind: str, detail: str) -> None:
    if _EXPECTING:
        return
    ATTEMPTS.append({"kind": kind, "detail": detail,
                     "test": os.environ.get("PYTEST_CURRENT_TEST", "")})


class expecting_blocks:
    """Context for the guard's own tests, which must trip it on purpose.

    Those tests need the block to happen -- that is the assertion -- but they must
    not make the session's end-of-run report accuse the suite of reaching for the
    game. Suppression is scoped to the `with` body, so anything that trips the
    guard *outside* it is still recorded and still fails the session.
    """

    def __enter__(self):
        global _EXPECTING
        _EXPECTING += 1
        return self

    def __exit__(self, *_exc):
        global _EXPECTING
        _EXPECTING -= 1
        return False


def guard_process(kind: str, cmd, shell: bool = False) -> None:
    if live_allowed():
        return
    reason = block_reason(cmd, shell=shell)
    if reason is None:
        return
    detail = "%s: %s" % (reason, cmd if isinstance(cmd, str) else " ".join(_as_args(cmd)))
    _record(kind, detail)
    raise LiveGameBlocked(
        "offline test run tried to %s. Refusing.\n"
        "  call: %s\n"
        "An offline run must never drive the shared game: it loads a save (which the game "
        "autosaves every 60 s) and takes an instance other lanes are waiting on.\n"
        "Stub the tool instead (tests/test_live_shot.py has a stub bridge), or take "
        "tools/gamelock.py and re-run the whole session with CS2_RUN_LIVE=1."
        % (reason, detail)
    )


def guard_address(address) -> None:
    if live_allowed():
        return
    if isinstance(address, tuple) and len(address) >= 2 and address[1] == BRIDGE_PORT:
        _record("socket", "connect to %s" % (address,))
        raise LiveGameBlocked(
            "offline test run tried to talk to the deployed bridge on port %d (%s). "
            "Refusing.\nStart a stub HTTP server on an ephemeral port and point the client "
            "at it (tests/test_live_shot.py does exactly that), or re-run the session with "
            "CS2_RUN_LIVE=1." % (BRIDGE_PORT, address)
        )


_INSTALLED = False


def _wrap_process(original, name: str):
    def wrapper(*args, **kwargs):
        cmd = args[0] if args else kwargs.get("args")
        guard_process("subprocess." + name, cmd, shell=bool(kwargs.get("shell")))
        return original(*args, **kwargs)

    wrapper.__name__ = name
    wrapper.__doc__ = getattr(original, "__doc__", None)
    return wrapper


def install() -> None:
    """Patch the two boundaries. Idempotent, and a no-op when live is allowed."""
    global _INSTALLED
    if _INSTALLED or live_allowed():
        return

    for name in ("Popen", "run", "call", "check_call", "check_output"):
        setattr(subprocess, name, _wrap_process(getattr(subprocess, name), name))

    original_system = os.system
    original_popen = os.popen
    original_startfile = getattr(os, "startfile", None)

    def guarded_system(command):
        guard_process("os.system", command, shell=True)
        return original_system(command)

    def guarded_popen(command, *a, **k):
        guard_process("os.popen", command, shell=True)
        return original_popen(command, *a, **k)

    os.system = guarded_system                      # type: ignore[assignment]
    os.popen = guarded_popen                        # type: ignore[assignment]

    if original_startfile is not None:
        def guarded_startfile(path, *a, **k):
            guard_process("os.startfile", path, shell=True)
            return original_startfile(path, *a, **k)
        os.startfile = guarded_startfile            # type: ignore[attr-defined]

    original_connect = socket.socket.connect
    original_connect_ex = socket.socket.connect_ex

    def guarded_connect(self, address):
        guard_address(address)
        return original_connect(self, address)

    def guarded_connect_ex(self, address):
        guard_address(address)
        return original_connect_ex(self, address)

    socket.socket.connect = guarded_connect        # type: ignore[assignment]
    socket.socket.connect_ex = guarded_connect_ex  # type: ignore[assignment]
    _INSTALLED = True


def game_running() -> "bool | None":
    """Is Cities2.exe up right now? None when that cannot be determined.

    For the live banner only. The guard does not depend on it: a game that is
    already running is not something a test can cause, and this query is read-only.
    """
    try:
        if os.name == "nt":
            ps = subprocess.run(["tasklist", "/FI", "IMAGENAME eq Cities2.exe", "/NH"],
                                capture_output=True, text=True, timeout=15)
            return "Cities2.exe" in (ps.stdout or "")
        ps = subprocess.run(["pgrep", "-f", "Cities2.exe"], capture_output=True, timeout=15)
        return ps.returncode == 0
    except Exception:
        return None


if __name__ == "__main__":          # self-check: `python tests/_liveguard.py`
    cases = [
        (["C:/Steam/Cities2.exe"], False),
        (["taskkill", "/IM", "Cities2.exe", "/F"], False),
        (["python", "tools/testcity.py", "boot", "--wait"], False),
        (["python", "tools/testcity.py", "status"], True),
        (["python", "tools/live_shot.py", "GOMP36PH"], False),
        (["tasklist", "/FI", "IMAGENAME eq Cities2.exe", "/NH"], True),
        ([sys.executable, "-c", "import time; time.sleep(1)"], True),
        (["curl", "http://127.0.0.1:8787/health"], False),
        (["git", "commit", "-m", "port 8787 is the bridge"], True),
        (["python", "tools/iterate.py", "ProjectFiles/GOMP36PH"], True),
    ]
    bad = 0
    for cmd, allowed in cases:
        got = block_reason(cmd)
        ok = (got is None) == allowed
        bad += 0 if ok else 1
        print("%-4s %-58s -> %s" % ("ok" if ok else "FAIL", " ".join(cmd)[:58], got))
    raise SystemExit(1 if bad else 0)
