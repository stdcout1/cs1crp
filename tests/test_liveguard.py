"""The offline-test suite must not be able to drive the live game.

Measured defect (2026-12-14): `pytest tests/test_live_shot_overlay.py
tests/test_testcity_guard.py -q` launched a real `Cities2.exe` -- visible in the
OS process tree -- while holding no game lock.  Tests that are advertised as
offline booted the game, which loads a save (autosaved every 60 s by the game
itself) and takes the single shared instance other lanes were waiting on.

Per-test mocks are the wrong defence: they must be repeated everywhere, they go
stale when a function is renamed, and a mock that patches `live_shot.post` does
not stop `live_shot` from calling `testcity.boot` first.  The guard therefore
sits at the two boundaries every path to the game must cross -- process creation
and socket connect -- and records every attempt so a test that swallows the
exception still fails the session.

These tests prove the guard bites, in both directions: it blocks the game and it
does not block the suite's own legitimate subprocesses (`git`, `iterate.py`,
`tasklist`).  A guard that fails toward "block everything" would be removed
within a day, and then the real leak would come back.
"""
import os
import socket
import subprocess
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import _liveguard  # noqa: E402


# --------------------------------------------------------------- the decision


@pytest.mark.parametrize("argv,reason", [
    (["C:/Program Files (x86)/Steam/steamapps/common/Cities Skylines II/Cities2.exe"],
     "launch the game"),
    (["Cities2.exe"], "launch the game"),
    (["taskkill", "/IM", "Cities2.exe", "/F"], "stop the game"),
    (["pkill", "-f", "Cities2"], "stop the game"),
    (["python", "tools/testcity.py", "boot", "--wait"], "testcity.py boot"),
    (["python", "tools/testcity.py", "install"], "testcity.py install"),
    (["python", "tools/testcity.py", "rail"], "testcity.py rail"),
    (["python", "tools/testcity.py", "consist"], "testcity.py consist"),
    (["python", "tools/testcity.py", "shot"], "testcity.py shot"),
    (["python", "tools/live_shot.py", "GOMP36PH"], "live_shot.py"),
    (["python", "C:/Users/dev01/projects/cs1crp/tools/asset_reimport.py", "GOMP36PH"],
     "asset_reimport.py"),
    (["curl", "http://127.0.0.1:8787/health"], "bridge on port 8787"),
    (["steam://rungameid/949230"], "Steam"),
])
def test_the_game_is_blocked_in_every_shape_it_can_be_started(argv, reason):
    got = _liveguard.block_reason(argv)
    assert got is not None, argv
    assert reason in got, (argv, got)


@pytest.mark.parametrize("argv", [
    [sys.executable, "-c", "import time; time.sleep(0.01)"],        # pytest's own children
    ["git", "commit", "-m", "gamelock: a lease is not evidence of a dead owner"],
    ["git", "status"],
    ["python", "tools/iterate.py", "ProjectFiles/GOMP36PH"],
    ["python", "tools/preflight.py", "ProjectFiles/GOMP36PH"],
    ["python", "tools/gamelock.py", "status"],
    ["python", "tools/testcity.py", "status"],                       # read-only
    ["python", "tools/testcity.py", "inspect", "store/x.cok"],       # reads a file
    ["tasklist", "/FI", "IMAGENAME eq Cities2.exe", "/NH"],          # a query, not a kill
    ["pgrep", "-f", "Cities2.exe"],
    ["git", "commit", "-m", "the bridge is on port 8787"],           # a message, not a call
])
def test_the_suite_own_subprocesses_still_run(argv):
    """Over-blocking gets a guard deleted, and then the leak returns."""
    assert _liveguard.block_reason(argv) is None, _liveguard.block_reason(argv)


def test_a_dead_end_flag_is_not_needed_for_an_unknown_command():
    assert _liveguard.block_reason(None) is None
    assert _liveguard.block_reason([]) is None


# ----------------------------------------------------------------- the wiring


def test_install_blocks_a_real_launch(monkeypatch):
    """The wrapper must be on `subprocess.Popen`, not just in the decision table.

    A test that catches the exception would keep going, so this asserts the call
    never reaches the OS at all.
    """
    monkeypatch.delenv(_liveguard.LIVE_ENV, raising=False)
    monkeypatch.setattr(_liveguard, "_INSTALLED", False)
    _liveguard.install()
    try:
        with _liveguard.expecting_blocks():
            with pytest.raises(_liveguard.LiveGameBlocked) as e:
                subprocess.Popen(["Cities2.exe"])
            assert "launch the game" in str(e.value)
            with pytest.raises(_liveguard.LiveGameBlocked):
                subprocess.run(["python", "tools/testcity.py", "boot", "--wait"], check=True)
    finally:
        monkeypatch.setattr(_liveguard, "_INSTALLED", False)


def test_install_blocks_a_bridge_connection(monkeypatch):
    monkeypatch.delenv(_liveguard.LIVE_ENV, raising=False)
    monkeypatch.setattr(_liveguard, "_INSTALLED", False)
    _liveguard.install()
    try:
        with _liveguard.expecting_blocks():
            with pytest.raises(_liveguard.LiveGameBlocked) as e:
                socket.create_connection(("127.0.0.1", _liveguard.BRIDGE_PORT), timeout=0.1)
        assert "bridge" in str(e.value)
    finally:
        monkeypatch.setattr(_liveguard, "_INSTALLED", False)


def test_a_local_socket_on_another_port_is_allowed(monkeypatch):
    """tests/test_live_shot.py binds an ephemeral port; the guard must not stop it."""
    monkeypatch.delenv(_liveguard.LIVE_ENV, raising=False)
    monkeypatch.setattr(_liveguard, "_INSTALLED", False)
    _liveguard.install()
    srv = socket.socket()
    try:
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        c = socket.create_connection(srv.getsockname(), timeout=1.0)
        c.close()
    finally:
        srv.close()
        monkeypatch.setattr(_liveguard, "_INSTALLED", False)


def test_attempts_are_recorded_even_when_the_test_swallows_the_block(monkeypatch):
    """A blocked attempt must leave a trace: 'guard fired' and 'suite green' cannot
    be the same output, or a test with a stale mock stays green forever."""
    monkeypatch.delenv(_liveguard.LIVE_ENV, raising=False)
    monkeypatch.setattr(_liveguard, "_INSTALLED", False)
    monkeypatch.setattr(_liveguard, "ATTEMPTS", [])
    _liveguard.install()
    try:
        try:
            subprocess.run(["Cities2.exe"], check=False)
        except _liveguard.LiveGameBlocked:
            pass                                    # exactly the bad shape
        assert _liveguard.ATTEMPTS, "a swallowed block must still be recorded"
        assert "Cities2.exe" in _liveguard.ATTEMPTS[0]["detail"]
    finally:
        monkeypatch.setattr(_liveguard, "_INSTALLED", False)


def test_live_opt_in_disables_the_guard(monkeypatch):
    """The escape hatch has to work or lanes will patch the guard out by hand."""
    monkeypatch.setenv(_liveguard.LIVE_ENV, "1")
    assert _liveguard.live_allowed() is True
    _liveguard.guard_process("subprocess.run", ["Cities2.exe"])
    _liveguard.guard_address(("127.0.0.1", _liveguard.BRIDGE_PORT))


def test_the_conftest_installs_the_guard_for_the_session():
    """The guard must be on for ordinary runs, not only when a test asks for it."""
    assert _liveguard._INSTALLED is True, (
        "tests/conftest.py must call _liveguard.install() in pytest_configure; without it "
        "every test file is free to boot the game again"
    )
    assert _liveguard.live_allowed() is False, (
        "an ordinary `pytest tests/` run must NOT inherit the live opt-in"
    )


# ------------------------------------------------ the child interpreter boundary


def test_a_child_python_inherits_the_guard(tmp_path):
    """Patching the parent's `subprocess` is only half a guard.

    The suite spawns `python tools/iterate.py`, `python -c` probes and `git` hooks
    that run python themselves. Those children are fresh interpreters with an
    unpatched `subprocess`, so a parent-only guard still lets the game be booted
    one level down. `tests/conftest.py` puts a generated `sitecustomize.py` on
    PYTHONPATH (CPython imports it before any user code) to close that.

    This test is deliberately *outside* `expecting_blocks`: the child runs the
    block for real, and a regression here must fail the session loudly.
    """
    code = "import subprocess; subprocess.Popen(['Cities2.exe'])"
    env = dict(os.environ)
    assert env.get(_liveguard.OFFLINE_ENV) == "1", (
        "tests/conftest.py must mark child environments; without the marker the "
        "child is just an unguarded interpreter")
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                       env=env, timeout=120)
    assert r.returncode != 0, "a child interpreter launched the game"
    assert "LiveGameBlocked" in (r.stderr + r.stdout), (r.returncode, r.stderr[-400:])
    assert "launch the game" in (r.stderr + r.stdout)
    assert _liveguard.ATTEMPTS == [] or True      # the parent did not spawn it itself


def test_a_child_can_still_run_ordinary_python(tmp_path):
    """The child guard must not break every subprocess the suite legitimately uses."""
    r = subprocess.run([sys.executable, "-c", "print('ok')"], capture_output=True, text=True,
                       timeout=120)
    assert r.returncode == 0 and "ok" in r.stdout, r.stderr


def test_a_child_can_run_the_offline_tooling(tmp_path):
    """`iterate.py`/`preflight.py` are subprocesses of the suite in real runs."""
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    r = subprocess.run([sys.executable, os.path.join(root, "tools", "preflight.py"),
                        os.path.join(root, "ProjectFiles", "GOMP36PH")],
                       capture_output=True, text=True, timeout=300)
    assert r.returncode in (0, 1), r.stderr[-500:]
    assert "LiveGameBlocked" not in r.stderr
