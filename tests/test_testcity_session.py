"""Pin the session-identity checks that stand between a lane and the wrong city.

`tools/testcity.py` used to answer "in a city" and leave the identity of the city
to the caller. That is not enough for a tool whose whole job is to put objects in
the one save it is allowed to touch: `-startGame=<guid>` addresses the asset by
GUID, not by filename, and `is_test_city` is tri-state, so every verb that arms a
mod or POSTs to the bridge has to refuse unless the identity is *known* to be the
pinned one.

Everything here is a temp-dir exercise of the file formats and the log parser: no
game, no bridge, no `Saves/` folder, no real SceneFlow.log.
"""
import json
import os
import re
import time
import zipfile

import pytest

import testcity


PINNED = testcity.START_GAME_GUID


# --------------------------------------------------------------------------
# Fixtures: a user-data tree and a package shaped like the game writes one.
# --------------------------------------------------------------------------

def _write_package(path, name, *, guids=None, autosave=False, compress=zipfile.ZIP_STORED):
    """A save package with the pinned shape: per-suffix entries and `.cid` sidecars."""
    guids = dict(testcity.PINNED_GUIDS if guids is None else guids)
    meta = {
        "cityName": name,
        "autoSave": autosave,
        "saveGameData": guids["SaveGameData"],
        "preview": guids["Texture"],
    }
    with zipfile.ZipFile(path, "w", compress) as z:
        for suffix in testcity.ENTRY_SUFFIXES:
            entry = f"{name}.{suffix}"
            body = json.dumps(meta) if suffix == "SaveGameMetadata" else b"payload"
            z.writestr(entry, body)
            z.writestr(entry + ".cid", guids[suffix])


@pytest.fixture
def ud(tmp_path, monkeypatch):
    """A throwaway %CSII_USERDATAPATH% with one steam-id folder, patched in."""
    root = tmp_path / "userdata"
    (root / "Saves" / "00000000000000001").mkdir(parents=True)
    (root / "Mods" / "Cs1crpTestCity").mkdir(parents=True)
    (root / "Logs").mkdir()
    monkeypatch.setenv("CSII_USERDATAPATH", str(root))
    # The lock directory is *not* cleared: it is shared by every worktree on this
    # installation (`%LOCALAPPDATA%/cs1crp/game.lock` by default), so a test that
    # unset the override would read whichever lane is driving the game right now.
    # That failure was measured -- `boot` refused with "held by lane 'asset-proof'"
    # inside a test that had stubbed `status()` -- and it is the same class of bug
    # as trusting a filename: the answer came from the box, not from the fixture.
    monkeypatch.setenv("CS1CRP_GAMELOCK_DIR", str(root / "game.lock"))
    return root


@pytest.fixture
def quiet_subprocess(monkeypatch):
    """`status()` shells out to tasklist; give it a fixed answer instead."""
    class R:
        stdout = ""
        stderr = ""

    def run(*_a, **_k):
        return R()

    monkeypatch.setattr(testcity.subprocess, "run", run)


def _log(ud, lines, monkeypatch):
    log = ud / "Logs" / "SceneFlow.log"
    log.write_text("\n".join(lines) + "\n", encoding="utf-8")
    monkeypatch.setattr(testcity, "phase_log", lambda: log)
    return log


# --------------------------------------------------------------------------
# status(): the identity of the *current* session, and nothing older.
# --------------------------------------------------------------------------

def test_status_reports_the_pinned_city_as_the_test_city(ud, quiet_subprocess, monkeypatch):
    _log(ud, [
        "Command line: Cities2.exe -startGame=********************************",
        "Loading mode Game with purpose LoadGame",
        f"Starting game from 'CS1CRP Test City (SaveGameMetadata:{PINNED} $334 "
        "[assetdb://user/Saves/x/CS1CRP Test City.cok])'",
        "Loading completed",
    ], monkeypatch)
    st = testcity.status()
    assert st["phase"] == "in-city"
    assert st["is_test_city"] is True


def test_status_reports_another_city_as_not_the_test_city(ud, quiet_subprocess, monkeypatch):
    _log(ud, [
        "Command line: Cities2.exe",
        "Loading mode Game with purpose LoadGame",
        "Starting game from 'DemoCity (SaveGameMetadata:aaaabbbbccccddddeeeeffff00001111 $9 "
        "[assetdb://user/Saves/x/DemoCity.cok])'",
        "Loading completed",
    ], monkeypatch)
    st = testcity.status()
    assert st["phase"] == "in-city"
    assert st["is_test_city"] is False


def test_an_older_session_cannot_donate_its_identity(ud, quiet_subprocess, monkeypatch):
    """Measured defect: the asset survived into a session that never loaded one.

    SceneFlow.log is appended to and never rotated, so the `Starting game from`
    line from yesterday sits above today's `Command line:`. Only the newest
    section may be read, or a boot that never loaded anything reports as the test
    city.
    """
    _log(ud, [
        "Command line: Cities2.exe -startGame=old",
        "Loading mode Game with purpose LoadGame",
        f"Starting game from 'CS1CRP Test City (SaveGameMetadata:{PINNED} $334 [x])'",
        "Loading completed",
        "Command line: Cities2.exe -startGame=new",
        "Loading mode MainMenu with purpose Cleanup",
        "Loading completed",
    ], monkeypatch)
    st = testcity.status()
    assert st["phase"] == "main-menu"
    assert st["asset"] is None
    assert st["is_test_city"] is None


def test_a_mode_switch_clears_the_previous_asset(ud, quiet_subprocess, monkeypatch):
    """Game -> MainMenu -> Game is the sequence that used to leak the first load."""
    _log(ud, [
        "Command line: Cities2.exe",
        "Loading mode Game with purpose LoadGame",
        f"Starting game from 'CS1CRP Test City (SaveGameMetadata:{PINNED} $334 [x])'",
        "Loading completed",
        "Loading mode MainMenu with purpose Cleanup",
        "Loading completed",
        f"Starting game from 'DemoCity (SaveGameMetadata:{'a' * 32} $9 [x])'",
        "Loading completed",
    ], monkeypatch)
    st = testcity.status()
    assert st["is_test_city"] is False, st


def test_a_destroyed_game_manager_is_not_a_loaded_city(ud, quiet_subprocess, monkeypatch):
    _log(ud, [
        "Command line: Cities2.exe",
        "Loading mode Game with purpose LoadGame",
        f"Starting game from 'CS1CRP Test City (SaveGameMetadata:{PINNED} $334 [x])'",
        "Loading completed",
        "GameManager destroyed",
    ], monkeypatch)
    st = testcity.status()
    assert st["phase"] == "stopped"
    assert st["is_test_city"] is None
    # Kept for triage, but not as the identity of anything loaded now.
    assert st["last_asset"]


def test_a_real_asset_string_is_parsed_by_kind_and_guid(ud, quiet_subprocess, monkeypatch):
    """The GUID must be pinned to the `(Kind:<guid>` field, not merely present."""
    _log(ud, [
        "Command line: Cities2.exe",
        "Loading mode Game with purpose LoadGame",
        f"Starting game from 'x (SaveGameMetadata:{'a' * 24}{PINNED[:8]} $1 [x])'",
        "Loading completed",
    ], monkeypatch)
    st = testcity.status()
    assert st["is_test_city"] is False, "a GUID inside someone else's GUID matched"


# --------------------------------------------------------------------------
# The load marker: `Loading mode <mode> with purpose <purpose>`.
# --------------------------------------------------------------------------

#: Copied from the live `SceneFlow.log` line 93 read on 2026-12-14. This exact
#: string is the regression: `split()[2]` on it is `with`.
LIVE_MARKER = "Loading mode Game with purpose LoadGame"


def test_the_real_live_load_marker_parses_to_a_save_load():
    """Measured defect: this line parsed as `purpose='with'`.

    `GameManager.cs:1097` is `log.InfoFormat("Loading mode {0} with purpose {1}",
    mode, purpose)` and both arguments are enums, so the log carries the enum
    *names*. Splitting on whitespace and taking index 2 returned the connective.
    """
    assert testcity.parse_load_marker(LIVE_MARKER) == ("Game", "LoadGame")
    assert testcity.parse_load_marker("Loading mode MainMenu with purpose Cleanup") == (
        "MainMenu", "Cleanup")
    assert testcity.parse_load_marker("Loading mode Editor with purpose NewMap") == (
        "Editor", "NewMap")


def test_status_calls_the_live_marker_a_save_load(ud, quiet_subprocess, monkeypatch):
    _log(ud, [
        "Command line: Cities2.exe",
        LIVE_MARKER,
        f"Starting game from 'CS1CRP Test City (SaveGameMetadata:{PINNED} $334 [x])'",
        "Loading completed",
    ], monkeypatch)
    st = testcity.status()
    assert st["phase"] == "in-city"
    assert st["last_load"] == {"mode": "Game", "purpose": "LoadGame",
                              "is_save_load": True}
    assert st["malformed_loads"] == 0


@pytest.mark.parametrize("line", [
    "Loading mode Game",                          # truncated at the mode
    "Loading mode Game with purpose",             # truncated after the keyword
    "Loading mode Game with purpose ",            # truncated after the space
    "Loading mode Game with purpose 7",           # numeric rendering, no name
    "Loading mode  with purpose LoadGame",        # no mode at all
])
def test_a_malformed_load_marker_is_unreadable_not_guessed(line):
    """A marker this parser cannot read must say so rather than pick a field."""
    assert testcity.parse_load_marker(line) == (None, None)


def test_a_malformed_newest_marker_makes_the_phase_unknown(ud, quiet_subprocess, monkeypatch):
    """A truncated marker at end-of-file is not a city.

    The log can end mid-write (the game killed during a load, a tail read while the
    process is flushing). Reporting `in-city` from the *previous* section's
    `Loading completed` would be exactly the stale-identity bug with a different
    trigger, so the phase is `unknown` and every guard refuses on it.
    """
    _log(ud, [
        "Command line: Cities2.exe",
        "Loading mode Game with purpose",
        "Loading completed",
    ], monkeypatch)
    st = testcity.status()
    assert st["phase"] == "unknown", st
    assert st["malformed_loads"] == 1
    assert st["last_load"]["purpose"] is None


def test_a_boot_into_a_new_game_is_not_a_save_load(ud, quiet_subprocess, monkeypatch):
    """`NewGame`/`NewMap` reach a city without reading the pinned save."""
    _log(ud, [
        "Command line: Cities2.exe",
        "Loading mode Game with purpose NewGame",
        "Starting game from 'None'",
        "Loading completed",
    ], monkeypatch)
    st = testcity.status()
    assert st["phase"] == "in-city"
    assert st["last_load"]["is_save_load"] is False


# --------------------------------------------------------------------------
# The real line order: the asset line comes FIRST, the load marker second.
# --------------------------------------------------------------------------
#
# Measured, not assumed. `out/asset-lab/20261214-171511/reimport-scene.txt` and its
# `-guid.txt` sibling are dumped from a live `SceneFlow.log` on 2026-12-14:
#
#   line 91  18:46:08.608  Starting game from 'CS1CRP Test City (SaveGameMetadata:c51c…a1 …)'
#   line 92  18:46:08.609  Loading mode Game with purpose LoadGame
#   line 97  18:46:24.273  Loading completed
#
# The asset is written 1 ms *before* the marker, because `AutoLoad` announces the
# asset and then calls `Load`. `status()` cleared the asset when the marker arrived,
# so a perfectly good boot reported `is_test_city = None` and an exact `guard`
# refused the live session the lane had just started.

#: The three lines above, verbatim in shape (the GUID is the pinned one).
REAL_ASSET_LINE = (f"Starting game from 'CS1CRP Test City (SaveGameMetadata:{PINNED} "
                   "$336 [assetdb://user/Saves/00000000000000001/"
                   "CS1CRP%20Test%20City.cok@CS1CRP%20Test%20City.SaveGameMetadata])'")


def test_the_measured_live_order_reports_the_test_city(ud, quiet_subprocess, monkeypatch):
    """The regression: asset line, then marker, then completed -- one city, identified."""
    _log(ud, [
        "Command line: Cities2.exe -startGame=c51c00000000000000000000000000a1",
        REAL_ASSET_LINE,
        LIVE_MARKER,
        "WaitForModsLoaded (0.5848ms)",
        "Loading completed",
    ], monkeypatch)
    st = testcity.status()
    assert st["phase"] == "in-city", st
    assert st["asset"] == st["asset"] and st["asset"] is not None
    assert st["asset_kind"] == "SaveGameMetadata"
    assert st["asset_guid"] == PINNED
    assert st["is_test_city"] is True, (
        "the asset written just before the load marker was discarded; the real order "
        "is asset-then-marker (SceneFlow.log lines 91-92)"
    )
    assert st["last_load"] == {"mode": "Game", "purpose": "LoadGame",
                              "is_save_load": True}
    assert st["malformed_loads"] == 0


def test_the_measured_live_order_clears_an_exact_guard(ud, quiet_subprocess,
                                                      monkeypatch):
    """End to end: real log order + a fresh arm -> guard passes, with no mocks.

    This is the check that failed in integration: `status()` said the identity was
    unknown, and `guard` refuses unknown by design (`'cannot tell' is not 'safe to
    edit'`), so a correct boot was refused.
    """
    _log(ud, [REAL_ASSET_LINE, LIVE_MARKER, "Loading completed"], monkeypatch)
    monkeypatch.setattr(testcity, "_foreign_session", lambda: None)
    testcity.arm("capture")
    rep = testcity.guard("capture")
    assert rep["ok"] is True, rep["reasons"]
    assert rep["is_test_city"] is True
    assert rep["asset_guid"] == PINNED


def test_the_marker_then_asset_order_still_works(ud, quiet_subprocess, monkeypatch):
    """The order the older fixtures used must keep working: neither is privileged."""
    _log(ud, [
        "Command line: Cities2.exe",
        LIVE_MARKER,
        f"Starting game from 'CS1CRP Test City (SaveGameMetadata:{PINNED} $334 [x])'",
        "Loading completed",
    ], monkeypatch)
    st = testcity.status()
    assert st["phase"] == "in-city"
    assert st["is_test_city"] is True


def test_an_aborted_load_does_not_lend_its_asset_to_the_next_one(ud, quiet_subprocess,
                                                                monkeypatch):
    """A pending asset is one fresh asset, tied to the load it was written for.

    Sequence: the game announces an asset, the load never completes (killed, or the
    log ends mid-load), then a second load starts with no asset of its own and
    completes. Inheriting the first asset here would be the stale-identity bug with
    a new trigger -- and it is the dangerous direction, because it reports *the test
    city* for a load that never read it.
    """
    _log(ud, [
        "Command line: Cities2.exe",
        REAL_ASSET_LINE,
        LIVE_MARKER,                       # load 1 opens, never completes
        LIVE_MARKER,                       # load 2 opens, no asset line
        "Loading completed",               # load 2 completes
    ], monkeypatch)
    st = testcity.status()
    assert st["is_test_city"] is None, st
    assert st["asset"] is None
    assert st["loads"] == 2


def test_a_finished_load_does_not_donate_its_asset_to_an_assetless_one(ud,
                                                                       quiet_subprocess,
                                                                       monkeypatch):
    """After a completion the pending asset is spent; a later load starts empty."""
    _log(ud, [
        "Command line: Cities2.exe",
        LIVE_MARKER,
        REAL_ASSET_LINE,
        "Loading completed",
        LIVE_MARKER,                       # a second load, e.g. a map or a cleanup
        "Loading completed",
    ], monkeypatch)
    st = testcity.status()
    assert st["asset"] is None, st
    assert st["is_test_city"] is None


def test_a_stale_asset_line_above_the_session_start_is_not_pending(ud, quiet_subprocess,
                                                                   monkeypatch):
    """The previous session's asset line is not this session's pending asset."""
    _log(ud, [
        REAL_ASSET_LINE,                   # yesterday's boot
        LIVE_MARKER,
        "Loading completed",
        "Command line: Cities2.exe -startGame=c51c00000000000000000000000000a1",
        LIVE_MARKER,
        "Loading completed",
    ], monkeypatch)
    st = testcity.status()
    assert st["is_test_city"] is None, "an older session's asset was carried forward"
    assert st["loads"] == 1


def test_only_the_newest_pending_asset_is_used(ud, quiet_subprocess, monkeypatch):
    """One fresh pending asset: a later `Starting game from` replaces an earlier one."""
    _log(ud, [
        "Command line: Cities2.exe",
        f"Starting game from 'DemoCity (SaveGameMetadata:{'a' * 32} $9 [x])'",
        REAL_ASSET_LINE,
        LIVE_MARKER,
        "Loading completed",
    ], monkeypatch)
    st = testcity.status()
    assert st["asset_guid"] == PINNED, st
    assert st["is_test_city"] is True


def test_an_unidentified_asset_before_the_marker_is_still_unknown(ud, quiet_subprocess,
                                                                 monkeypatch):
    """`Starting game from 'None'` before a marker must not become an identity."""
    _log(ud, [
        "Command line: Cities2.exe",
        "Starting game from 'None'",
        LIVE_MARKER,
        "Loading completed",
    ], monkeypatch)
    st = testcity.status()
    assert st["asset"] is None
    assert st["is_test_city"] is None


def test_an_aborted_load_is_refused_by_an_exact_guard(ud, quiet_subprocess, monkeypatch):
    """Accepting the real order must not turn into accepting an unfinished load.

    The pending asset is per-load, so an abandoned load leaves no identity; the
    exact guard then refuses for the right reason (unknown identity, not "wrong
    city"), which is the direction that cannot damage a city.
    """
    _log(ud, [REAL_ASSET_LINE, LIVE_MARKER], monkeypatch)
    monkeypatch.setattr(testcity, "_foreign_session", lambda: None)
    testcity.arm("capture")
    st = testcity.status()
    assert st["phase"] == "loading", st
    with pytest.raises(SystemExit) as e:
        testcity.guard("capture")
    assert "identity is unknown" in str(e.value)


# --------------------------------------------------------------------------
# guard(): unknown is not safe, and an unarmed session is not safe either.
# --------------------------------------------------------------------------

@pytest.fixture
def guard_env(ud, monkeypatch):
    """Patch the two inputs `guard` reads, so each test varies exactly one."""
    state = {"status": {"phase": "in-city", "asset": None, "asset_guid": PINNED,
                        "is_test_city": True,
                        "last_load": {"mode": "Game", "purpose": testcity.SAVE_LOAD_PURPOSE,
                                      "is_save_load": True}},
             "foreign": None}
    monkeypatch.setattr(testcity, "status", lambda: state["status"])
    monkeypatch.setattr(testcity, "_foreign_session", lambda: state["foreign"])
    return state


def test_guard_passes_for_the_pinned_city_with_a_fresh_arm(ud, guard_env):
    testcity.arm("capture")
    rep = testcity.guard("capture")
    assert rep["ok"] is True
    assert rep["armed"] is True
    assert rep["reasons"] == []


def test_guard_refuses_the_operators_city(ud, guard_env):
    guard_env["status"] = {"phase": "in-city", "asset": "DemoCity (...) [#1]",
                           "asset_guid": "a" * 32, "is_test_city": False,
                           "last_load": {"mode": "Game",
                                         "purpose": testcity.SAVE_LOAD_PURPOSE}}
    testcity.arm("capture")
    with pytest.raises(SystemExit) as e:
        testcity.guard("capture")
    assert "not the test city" in str(e.value)


def test_guard_refuses_an_unknown_identity(ud, guard_env):
    """'Cannot tell' is a refusal here, even though live_shot only warns.

    The asymmetry is the point: a warning is for a read-only shot, this gate is for
    the verbs that place objects and emit geometry.
    """
    guard_env["status"] = {"phase": "in-city", "asset": None,
                           "asset_guid": None, "is_test_city": None,
                           "last_load": {"mode": "Game",
                                         "purpose": testcity.SAVE_LOAD_PURPOSE}}
    testcity.arm("capture")
    with pytest.raises(SystemExit) as e:
        testcity.guard("capture")
    assert "identity is unknown" in str(e.value)


def test_guard_refuses_when_the_mod_was_not_armed(ud, guard_env):
    with pytest.raises(SystemExit) as e:
        testcity.guard("capture")
    assert "not armed" in str(e.value)
    assert "missing" in str(e.value)


def test_guard_refuses_an_arm_older_than_the_mods_own_lifetime(ud, guard_env, monkeypatch):
    """The Python side must age the arm exactly as `Control.IsArmedFile` does.

    A guard that reported "armed" for a 20-minute-old file would clear a session
    the mod then refuses, which reads as a broken builder rather than an expired
    licence.
    """
    path = testcity.arm("consist")
    old = time.time() - (testcity.ARM_LIFETIME_SECONDS + 60)
    os.utime(path, (old, old))
    with pytest.raises(SystemExit) as e:
        testcity.guard("consist")
    assert "expired" in str(e.value)


def test_an_arm_with_the_wrong_content_is_not_an_arm(ud, guard_env):
    """The mod reads the file, so the guard must read it too.

    `PinnedCity.ArmAllows` requires the pinned GUID as content. A guard that only
    stat()ed the file would call an empty leftover from an older revision "armed"
    and let a verb proceed into a session the mod then refuses.
    """
    path = testcity.mod_dir() / testcity.ROLE_ARMS["capture"]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("", encoding="utf-8")
    with pytest.raises(SystemExit) as e:
        testcity.guard("capture")
    assert "content is not the pinned GUID" in str(e.value)
    assert path.exists(), "the guard must not delete a file it merely judged"


def test_arm_and_guard_agree_on_the_content(ud, guard_env):
    """`arm()` writes exactly what `_arm_state()` demands."""
    path = testcity.arm("capture")
    assert path.read_text(encoding="utf-8") == testcity.ARM_CONTENT
    assert testcity.guard("capture")["ok"] is True


def test_an_arm_dated_in_the_future_is_not_fresh(ud, guard_env):
    """`now - mtime` goes negative, and `age <= lifetime` would hold forever."""
    path = testcity.arm("capture")
    future = time.time() + testcity.ARM_CLOCK_SKEW_SECONDS + 3600
    os.utime(path, (future, future))
    with pytest.raises(SystemExit) as e:
        testcity.guard("capture")
    assert "dated in the future" in str(e.value)


def test_the_csharp_gate_and_the_tool_pin_the_same_guid_and_lifetime():
    """Nothing links the two languages, so this reads the C# source.

    `PinnedCity.kSaveGuid` is what the mod compares the live `LoadGameSystem`
    context against, and `PinnedCity.kArmLifetime` is what it ages the arm by. If
    either drifts away from the Python constants, the mod starts refusing a
    session the tool just armed -- which reads as "the builder is broken".
    """
    cs = (testcity.mod_source_dir() / "CityGate.cs").read_text(encoding="utf-8")
    guid = re.search(r'kSaveGuid\s*=\s*"([0-9a-f]{32})"', cs)
    minutes = re.search(r"kArmLifetime\s*=\s*TimeSpan\.FromMinutes\((\d+)\)", cs)
    skew = re.search(r"kClockSkew\s*=\s*TimeSpan\.FromSeconds\((\d+)\)", cs)
    assert guid, "could not find kSaveGuid in CityGate.cs"
    assert minutes, "could not find kArmLifetime in CityGate.cs"
    assert skew, "could not find kClockSkew in CityGate.cs"
    assert guid.group(1) == testcity.START_GAME_GUID
    assert int(minutes.group(1)) * 60 == testcity.ARM_LIFETIME_SECONDS
    assert int(skew.group(1)) == testcity.ARM_CLOCK_SKEW_SECONDS


def test_guard_does_not_delete_an_expired_arm(ud, guard_env):
    """Reading must not mutate: the mod deletes the arm, the guard only judges it."""
    path = testcity.arm("capture")
    old = time.time() - (testcity.ARM_LIFETIME_SECONDS + 60)
    os.utime(path, (old, old))
    testcity.guard("capture", strict=False)
    assert path.exists()


def test_guard_refuses_when_another_lane_drives_the_game(ud, guard_env):
    testcity.arm("capture")
    guard_env["foreign"] = {"lane": "capture", "since": "2026-12-14T17:00:00"}
    with pytest.raises(SystemExit) as e:
        testcity.guard("capture")
    assert "another lane" in str(e.value)


def test_guard_refuses_a_city_reached_without_a_save_load(ud, guard_env):
    """`in-city` plus a right-looking asset is still not a save load."""
    guard_env["status"] = {"phase": "in-city", "asset": "CS1CRP Test City",
                           "asset_guid": PINNED, "is_test_city": True,
                           "last_load": {"mode": "Game", "purpose": "NewGame",
                                         "is_save_load": False}}
    testcity.arm("capture")
    with pytest.raises(SystemExit) as e:
        testcity.guard("capture")
    assert "not reached by loading a save" in str(e.value)


def test_guard_reports_every_reason_at_once(ud, guard_env):
    guard_env["status"] = {"phase": "main-menu", "asset": None,
                           "asset_guid": None, "is_test_city": None,
                           "last_load": {"mode": "MainMenu", "purpose": "Cleanup"}}
    rep = testcity.guard("capture", strict=False)
    assert rep["ok"] is False
    assert len(rep["reasons"]) == 3, rep["reasons"]


def test_the_armers_do_not_need_a_pre_existing_arm(ud, guard_env):
    """`rail` and `consist` write the arm; demanding one would deadlock them."""
    rep = testcity.guard("capture", requires_arm=False)
    assert rep["ok"] is True
    rep = testcity.guard("consist", requires_arm=False)
    assert rep["ok"] is True


def test_the_armers_write_the_arm_file_the_mod_reads(ud, guard_env):
    """`rail` and `consist` must go through `arm()`, not hand-write the path.

    Both verbs used to do `<mod_dir>/"arm"` and `<mod_dir>/"consist.arm"`
    themselves, with the GUID pasted inline. That is two places to get the name
    wrong and two places to get the *content* wrong once the mod started checking
    it (`PinnedCity.ArmAllows` requires the pinned GUID as content, so an arm
    written as an empty touch would be refused in-sim with only a log line).
    """
    src = (testcity.REPO / "tools" / "testcity.py").read_text(encoding="utf-8")
    for verb in ("def rail(", "def consist("):
        body = src[src.index(verb):]
        body = body[:body.index("\ndef ")]
        role = "capture" if "rail" in verb else "consist"
        assert f'arm("{role}")' in body, f"{verb} does not arm through arm()"
        assert "arm.write_text" not in body, f"{verb} still hand-writes the arm file"


def test_an_unknown_role_is_an_error_not_a_default(ud, guard_env):
    with pytest.raises(SystemExit) as e:
        testcity.guard("screenshot")
    assert "unknown role" in str(e.value)


def test_the_guard_verb_exits_nonzero_when_it_refuses(ud, guard_env):
    """The exit code is the answer, so a shell can gate on it."""
    testcity.arm("capture")
    assert testcity.main(["guard", "--role", "capture"]) == 0
    path = testcity.mod_dir() / "arm"
    old = time.time() - (testcity.ARM_LIFETIME_SECONDS + 60)
    os.utime(path, (old, old))
    assert testcity.main(["guard", "--role", "capture"]) == 2


def test_arm_writes_the_name_the_mod_reads(ud):
    """`Control.arm`/`consistArm` in Mod.cs are `arm` and `consist.arm`."""
    cs = (testcity.mod_source_dir() / "Mod.cs").read_text(encoding="utf-8")
    assert '"arm"' in cs and '"consist.arm"' in cs
    assert testcity.ROLE_ARMS["capture"] == "arm"
    assert testcity.ROLE_ARMS["consist"] == "consist.arm"
    assert testcity.arm("consist").name == "consist.arm"


# --------------------------------------------------------------------------
# install()/boot(): the name and the package are checked, not assumed.
# --------------------------------------------------------------------------

def test_install_refuses_a_name_that_is_not_the_test_city(ud):
    with pytest.raises(SystemExit) as e:
        testcity.install("DemoCity")
    assert "owns exactly one city" in str(e.value)


def test_install_copies_the_store_and_pins_the_sidecar(ud, monkeypatch):
    store = ud / "store"
    store.mkdir()
    _write_package(store / f"{testcity.TEST_CITY_NAME}.cok", testcity.TEST_CITY_NAME)
    monkeypatch.setattr(testcity, "STORE", store)
    out = testcity.install()
    dst = ud / "Saves" / "00000000000000001" / f"{testcity.TEST_CITY_NAME}.cok"
    assert out["installed"] == str(dst)
    assert dst.exists()
    assert (ud / "Saves" / "00000000000000001"
            / f"{testcity.TEST_CITY_NAME}.cok.cid").read_text() == testcity.PINNED_GUIDS["package"]


def test_install_refuses_a_store_package_with_the_wrong_identity(ud, monkeypatch):
    """A right-named blob in `store/` is not evidence that it is our save."""
    store = ud / "store"
    store.mkdir()
    wrong = dict(testcity.PINNED_GUIDS, SaveGameMetadata="a" * 32)
    _write_package(store / f"{testcity.TEST_CITY_NAME}.cok", testcity.TEST_CITY_NAME,
                   guids=wrong)
    monkeypatch.setattr(testcity, "STORE", store)
    with pytest.raises(SystemExit) as e:
        testcity.install()
    assert "pinned is" in str(e.value)


def test_boot_refuses_an_uninstalled_city(ud, monkeypatch):
    monkeypatch.setenv("CSII_INSTALLATIONPATH", str(ud))
    (ud / "Cities2.exe").write_bytes(b"")
    # The real `status()` here would read this machine's SceneFlow.log and could see
    # a game another lane is legitimately running; a test must answer that question
    # itself, never inherit it from whoever owns the box right now.
    monkeypatch.setattr(testcity, "status", lambda: {"process": False, "phase": "stopped"})
    with pytest.raises(SystemExit) as e:
        testcity.boot()
    assert "no installed test city" in str(e.value)


def test_boot_refuses_while_the_game_is_running(ud, monkeypatch):
    monkeypatch.setenv("CSII_INSTALLATIONPATH", str(ud))
    (ud / "Cities2.exe").write_bytes(b"")
    monkeypatch.setattr(testcity, "status", lambda: {"process": True, "phase": "in-city"})
    with pytest.raises(SystemExit) as e:
        testcity.boot()
    assert "already running" in str(e.value)


@pytest.mark.parametrize("capture", [False, True])
def test_boot_writes_run_once_and_arms_before_launching(ud, monkeypatch, capture):
    """Both files must exist at the moment the process starts, and be checked first."""
    monkeypatch.setenv("CSII_INSTALLATIONPATH", str(ud))
    (ud / "Cities2.exe").write_bytes(b"")
    dst = ud / "Saves" / "00000000000000001" / f"{testcity.TEST_CITY_NAME}.cok"
    _write_package(dst, testcity.TEST_CITY_NAME)
    seen = {}

    class Proc:
        pid = 4242

    def fake_popen(args, **kw):
        seen["argv"] = args
        seen["run_once"] = (ud / "runOnce.txt").read_text()
        seen["armed"] = (ud / "Mods" / "Cs1crpTestCity" / "arm").exists()
        return Proc()

    monkeypatch.setattr(testcity, "status", lambda: {"process": False, "phase": "stopped"})
    monkeypatch.setattr(testcity.subprocess, "Popen", fake_popen)
    out = testcity.boot(state_capture=capture)
    assert seen["run_once"] == f"-startGame={PINNED}" + (" -cs1crpStateCapture" if capture else "")
    assert seen["armed"] is True
    assert out["pid"] == 4242
    assert out["start_game"] == PINNED


def test_boot_preserves_pending_request_and_cleans_its_own_failed_launch(ud, monkeypatch):
    monkeypatch.setenv("CSII_INSTALLATIONPATH", str(ud))
    (ud / "Cities2.exe").write_bytes(b"")
    _write_package(testcity.saves_dir() / f"{testcity.TEST_CITY_NAME}.cok", testcity.TEST_CITY_NAME)
    monkeypatch.setattr(testcity, "status", lambda: {"process": False})
    def unavailable(*args, **kw):
        raise OSError("failed to launch")
    monkeypatch.setattr(testcity.subprocess, "Popen", unavailable)
    request = ud / "runOnce.txt"
    request.write_text("owned by someone else")
    with pytest.raises(SystemExit, match="existing launch"):
        testcity.boot()
    assert request.read_text() == "owned by someone else"
    request.unlink()
    with pytest.raises(OSError, match="failed to launch"):
        testcity.boot(state_capture=True)
    assert not request.exists() and not (testcity.mod_dir() / "arm").exists()


def test_shot_uses_live_guard_after_builder_consumes_arm(ud, guard_env, monkeypatch):
    import gamelock
    import live_shot

    monkeypatch.setattr(gamelock, "_read", lambda: None)
    with pytest.raises(SystemExit, match="active game lease"):
        testcity.shot()
    monkeypatch.setattr(gamelock, "_read", lambda: {"lane": "mine"})
    monkeypatch.setattr(gamelock, "_is_my_owner", lambda rec: True)
    monkeypatch.setattr(gamelock, "_lease_expired", lambda rec: False)

    def verified(name, **kw):
        assert kw["at"] == testcity.SHOT_POINT and kw["camera_angle"] == (12, 34)
        return {"verdict": "pass", "out_updated": True, "seconds": {"place": .1},
                "total_seconds": 1, "identity": {"entity": 20, "version": 9, "reported": {}}}

    outfile = ud / "fixture.png"
    outfile.write_bytes(b"mock")
    monkeypatch.setattr(live_shot, "shot", verified)
    assert testcity.shot(out=outfile, angle=(12, 34))["version"] == 9
    monkeypatch.setattr(live_shot, "shot", lambda *a, **kw: {"verdict": "failed"})
    with pytest.raises(SystemExit, match="failed"):
        testcity.shot(out=outfile)


def test_boot_refuses_when_another_lane_holds_the_session(ud, monkeypatch):
    monkeypatch.setenv("CSII_INSTALLATIONPATH", str(ud))
    (ud / "Cities2.exe").write_bytes(b"")
    dst = ud / "Saves" / "00000000000000001" / f"{testcity.TEST_CITY_NAME}.cok"
    _write_package(dst, testcity.TEST_CITY_NAME)
    monkeypatch.setattr(testcity, "status", lambda: {"process": False, "phase": "stopped"})
    monkeypatch.setattr(testcity, "_foreign_session", lambda: {"lane": "capture"})
    with pytest.raises(SystemExit) as e:
        testcity.boot()
    assert "held by lane 'capture'" in str(e.value)
    assert not (ud / "runOnce.txt").exists(), "a refused boot wiped the next human launch"


# --------------------------------------------------------------------------
# verify_boot(): a loop that ended is not a boot that worked.
# --------------------------------------------------------------------------

def test_verify_boot_accepts_only_the_pinned_city(ud, monkeypatch):
    log = _log(ud, [], monkeypatch)
    ok = testcity.verify_boot(
        {"phase": "in-city", "asset": "CS1CRP Test City", "is_test_city": True,
         "last_load": {"mode": "Game", "purpose": testcity.SAVE_LOAD_PURPOSE}}, log)
    assert ok["phase"] == "in-city"


def test_verify_boot_refuses_a_city_that_is_not_the_test_city(ud, monkeypatch):
    log = _log(ud, [], monkeypatch)
    with pytest.raises(SystemExit) as e:
        testcity.verify_boot(
            {"phase": "in-city", "asset": "DemoCity (SaveGameMetadata:aaa)", "is_test_city": False,
             "last_load": {"mode": "Game", "purpose": testcity.SAVE_LOAD_PURPOSE}},
            log)
    assert "not the pinned test city" in str(e.value)


def test_an_unregistered_asset_is_named_as_the_cause(ud, monkeypatch):
    """The failure that used to cost three minutes and a log dig.

    `AutoLoad` falls through to the main menu with
    `Couldn't load '<guid>'. Asset doesn't exist!` -- the boot loop then returned a
    dict that looked like a slow success.
    """
    log = _log(ud, [
        "Command line: Cities2.exe",
        f"Couldn't load '{PINNED}'. Asset doesn't exist!",
        "Loading mode MainMenu with purpose Cleanup",
        "Loading completed",
    ], monkeypatch)
    with pytest.raises(SystemExit) as e:
        testcity.verify_boot({"phase": "main-menu", "is_test_city": None}, log)
    assert "Asset doesn't exist" in str(e.value)
    assert "STORED" in str(e.value)


def test_verify_boot_refuses_a_city_reached_without_loading_the_save(ud, monkeypatch):
    """Identity is not enough: the pinned asset must have been *loaded*.

    A boot that autoloads a map as a new game reaches `in-city` with no asset, and
    a session that wandered through `Cleanup` can be `in-city` with an identity
    field left over from an earlier load. Neither read the pinned `.cok`.
    """
    log = _log(ud, [], monkeypatch)
    with pytest.raises(SystemExit) as e:
        testcity.verify_boot(
            {"phase": "in-city", "asset": "CS1CRP Test City", "is_test_city": True,
             "last_load": {"mode": "Game", "purpose": "NewGame"}}, log)
    assert "not by loading the pinned save" in str(e.value)


def test_verify_boot_keeps_the_log_tail_for_triage(ud, monkeypatch):
    _log(ud, ["a" * 3, "b" * 3], monkeypatch)
    out = testcity.verify_boot(
        {"phase": "in-city", "is_test_city": True,
         "last_load": {"mode": "Game", "purpose": testcity.SAVE_LOAD_PURPOSE}},
        testcity.phase_log())
    assert out["log_tail"] == ["aaa", "bbb"]


# --------------------------------------------------------------------------
# A result file that predates the request belongs to somebody else.
# --------------------------------------------------------------------------

def test_a_stale_result_file_is_refused(tmp_path):
    res = tmp_path / "build.result.json"
    res.write_text("{}")
    old = time.time() - 600
    os.utime(res, (old, old))
    with pytest.raises(SystemExit) as e:
        testcity._fresh_result(res, time.time())
    assert "another session's answer" in str(e.value)


def test_a_result_written_after_the_request_is_accepted(tmp_path):
    res = tmp_path / "build.result.json"
    res.write_text("{}")
    now = time.time()
    assert testcity._fresh_result(res, now - 0.5)["mtime"] > 0
