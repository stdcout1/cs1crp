"""No test may start, drive or reach the game. These tests prove the guard has teeth.

The incident this pins, 2026-12-14: `python -m pytest tests/test_live_shot_overlay.py
tests/test_testcity_guard.py -q` started `Cities2.exe` for real. The mechanism was a
module-identity split --

    tools/live_shot.py does   `import testcity`      -> sys.modules["testcity"]
    the test wrote            `from tools import testcity`  -> sys.modules["tools.testcity"]

(there is no `tools/__init__.py`) -- so `monkeypatch.setattr(testcity, "status", ...)`
patched a module object the code under test never calls. The patch was a silent no-op,
execution fell through to the real `testcity.boot()`, and `boot()` launches the game
via `subprocess.Popen`.

`tests/conftest.py` now fixes both halves: it aliases the two import names onto one
module object, and it sandboxes every game-facing path (install dir with no
`Cities2.exe`, temp user-data dir, bridge on a dead loopback port) so a *future*
missed patch fails instead of launching.

These tests check the guard from the outside, which is the only way a guard can be
trusted: they assert on the *effect* (an exception, a refusal), not on whether some
particular mock was called.
"""
from __future__ import annotations

import os
import subprocess
import sys

import pytest
import _liveguard

pytestmark = pytest.mark.skipif(_liveguard.live_allowed(), reason="offline guard probes only")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import testcity  # noqa: E402
import live_shot  # noqa: E402


class TestTheModuleIdentitySplitCannotComeBack:
    def test_both_import_names_are_one_module_object(self):
        """The root cause. If this ever fails, every `from tools import x` patch is a lie."""
        import importlib

        for name in ("testcity", "live_shot"):
            flat = sys.modules[name]
            dotted = importlib.import_module(f"tools.{name}")
            assert flat is dotted, (
                f"`{name}` and `tools.{name}` are different module objects; a monkeypatch "
                f"on one is invisible to code that imported the other (this is what "
                f"launched the game)")

    def test_the_split_is_real_when_the_alias_is_removed(self, monkeypatch):
        """Shows the aliasing is load-bearing: drop it and the modules diverge.

        Without this, someone could delete the aliasing as "redundant" and no test
        would notice until the next pytest run launched the game.
        """
        import importlib

        assert "tools.live_shot" in sys.modules
        monkeypatch.delitem(sys.modules, "tools.live_shot", raising=False)
        rebuilt = importlib.import_module("tools.live_shot")
        # Same underlying file, genuinely different module object.
        assert rebuilt is not sys.modules["live_shot"]
        assert (os.path.realpath(rebuilt.__file__)
                == os.path.realpath(sys.modules["live_shot"].__file__)), \
            "the two names must at least point at one file"


class TestTheInstallPathSandbox:
    """Even a successful mock miss must not reach a real executable."""

    def test_the_install_path_points_at_no_game(self):
        install = os.environ.get("CSII_INSTALLATIONPATH") or ""
        assert install, "the sandbox must set CSII_INSTALLATIONPATH to an empty directory"
        exe = os.path.join(install, "Cities2.exe")
        assert not os.path.exists(exe), (
            f"{exe} exists: the test environment is pointed at a real game install. The "
            f"sandbox in tests/conftest.py must win over the shell's CSII_INSTALLATIONPATH")

    def test_boot_refuses_and_writes_nothing(self, tmp_path, monkeypatch):
        """boot() must fail at `exe.exists()`, before runOnce.txt or the arm file.

        `status()` is patched to "no process" on purpose. `boot()` checks for a
        running game *before* the install path, so on a machine where a colleague
        is driving the game this test would refuse with "already running" instead
        and assert about the wrong refusal -- it would go red for a reason that has
        nothing to do with the sandbox. Pinning the process state makes it test the
        install-path sandbox, which is what its name claims.
        """
        monkeypatch.setenv("CSII_USERDATAPATH", str(tmp_path / "ud"))
        monkeypatch.setattr(testcity, "status", lambda: {"process": None})
        (tmp_path / "ud").mkdir()
        with pytest.raises(SystemExit) as e:
            testcity.boot()
        assert "no Cities2.exe" in str(e.value), e.value
        # Nothing was staged, so a later real launch cannot inherit an arm file or a
        # -startGame flag from a test run.
        assert not (tmp_path / "ud" / "runOnce.txt").exists()
        assert not (testcity.mod_dir() / "arm").exists()

    def test_boot_refuses_when_a_game_is_already_running(self, tmp_path, monkeypatch):
        """The other refusal, and the one that actually happens on a shared machine.

        `boot()` returns before the install path, so a launch can never stack a
        second game onto a live one -- and it must still write nothing while doing
        it, because the arm file it would otherwise leave behind is single-use.
        """
        monkeypatch.setenv("CSII_USERDATAPATH", str(tmp_path / "ud"))
        monkeypatch.setattr(testcity, "status", lambda: {"process": 28984})
        (tmp_path / "ud").mkdir()
        with pytest.raises(SystemExit) as e:
            testcity.boot()
        assert "already running" in str(e.value), e.value
        assert not (tmp_path / "ud" / "runOnce.txt").exists()
        assert not (testcity.mod_dir() / "arm").exists()

    def test_the_user_data_path_is_a_temporary_directory(self):
        import pathlib

        ud = os.path.realpath(str(testcity.user_data_path()))
        real = os.path.realpath(os.path.expandvars(
            r"%LOCALAPPDATA%\..\LocalLow\Colossal Order\Cities Skylines II"))
        assert ud != real, (
            "the tests are pointed at the real game user-data directory, which holds the "
            "operator's cities and autosaves")
        assert "pytest-sandbox" in ud, ud

    def test_launching_a_game_executable_raises(self):
        """The last line of defence: a direct Popen of the exe must not succeed."""
        exe = os.path.join(os.environ["CSII_INSTALLATIONPATH"], "Cities2.exe")
        with _liveguard.expecting_blocks(), pytest.raises(_liveguard.LiveGameBlocked, match="Cities2.exe"):
            subprocess.Popen([exe])

    def test_reaching_the_real_bridge_port_raises(self):
        """A test that forgets to stub must fail loudly, not screenshot a live city."""
        import socket

        s = socket.socket()
        try:
            with _liveguard.expecting_blocks(), pytest.raises(_liveguard.LiveGameBlocked, match="8787"):
                s.connect(("127.0.0.1", 8787))
        finally:
            s.close()

    def test_an_ephemeral_port_is_still_allowed(self):
        """The guard must not break the offline stubs, which use ephemeral ports."""
        import socket

        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        try:
            c = socket.socket()
            try:
                c.connect(srv.getsockname())      # must not raise
            finally:
                c.close()
        finally:
            srv.close()


class TestTheBridgeDefaultIsNotTheRealOne:
    def test_live_shot_defaults_to_a_dead_port(self):
        """`live_shot.BRIDGE` is read at import, so the sandbox must set env at import."""
        assert "8787" not in live_shot.BRIDGE, (
            f"live_shot.BRIDGE={live_shot.BRIDGE!r} points at the real Cs2Bridge port; a "
            f"test that forgets to patch BRIDGE would drive the running game")
