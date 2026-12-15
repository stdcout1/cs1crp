"""The city gate at the point of capture: exact identity, and a world that stays put.

`tests/test_testcity_guard.py` pins the *shape* of the gate (no override, unknown
refuses, `--boot` does not skip it). This file pins the two things that were still
weak after that:

  * **the identity is the parsed field, not a substring.** The pre-merge
    `loaded_city()` answered `TEST_CITY_GUID in asset`, which is true for any save
    name or path that happens to contain the 32 characters -- including the pinned
    GUID sitting in the *path* of someone else's save. A `True` from that check is
    indistinguishable from a `True` from a real test city, so it has to stop being
    the check rather than be "added to".
  * **the world is compared before and after.** Placement hands back an entity id,
    and `/object/remove {entity, version}` deletes whatever holds that id in the
    world that is loaded *then*. If a mode switch, a reload or another lane's boot
    lands mid-run, the id names someone else's object: the frame is real, the
    cleanup is a write into a different city. So the fingerprint is recorded before
    placement and re-read before every removal, and a difference means leave it
    alone and say so.

Nothing here launches the game or opens a socket: the bridge is
`tests/bridge_stub.py`, the log is a monkeypatched `testcity.status()`.
"""
import os
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "tools"))
sys.path.insert(0, HERE)

import bridge_stub  # noqa: E402
import city_info  # noqa: E402
import live_shot  # noqa: E402

PINNED = live_shot.TEST_CITY_GUID


def _test_city():
    """What the real `loaded_city()` returns for the test city, in full."""
    return city_info.in_test_city()


def _other_city():
    return city_info.in_test_city(asset=f"DemoCity (SaveGameMetadata:{'b' * 32} $9 [x])",
                                  asset_guid="b" * 32, is_test_city=False)


class _CityThatChanges:
    """`loaded_city()` that answers correctly for `after` calls, then swaps worlds.

    Counting calls is what makes the mid-run switch deterministic: the gate and the
    before-placement fingerprint are calls 1 and 2, so a swap after the second call
    is a world change that happens *after* this run placed its object.
    """

    def __init__(self, after=2, then=None):
        self.calls = 0
        self.after = after
        self.then = then or _other_city

    def __call__(self):
        self.calls += 1
        return dict(_test_city()) if self.calls <= self.after else dict(self.then())


@pytest.fixture()
def world(monkeypatch):
    with bridge_stub.StubBridge() as stub:
        monkeypatch.setattr(live_shot, "BRIDGE", stub.base_url)
        stub.world.shot_delay = 0.12
        yield stub


def _run(tmp_path, **kw):
    kw.setdefault("out", str(tmp_path / "shot.png"))
    return live_shot.shot("GOMP36PH", **kw)


# ------------------------------------------------- exact identity, not a substring


def test_a_save_that_merely_contains_the_guid_in_its_path_refuses(monkeypatch):
    """The old check's false positive, stated as a refusal.

    `is_test_city` is deliberately `True` here, because that is what the substring
    check *used to* answer for this asset. If the gate ever falls back to it, this
    test is the one that fails.
    """
    asset = (f"DemoCity (SaveGameMetadata:{'b' * 32} $9 "
             f"[assetdb://user/Saves/00000000000000001/{PINNED}.cok])")
    monkeypatch.setattr(live_shot, "loaded_city",
                        lambda: city_info.in_test_city(
                            asset=asset, asset_guid=None, asset_kind=None))
    with pytest.raises(live_shot.Refusal) as e:
        live_shot.require_test_city()
    assert "pinned save identity" in e.value.message
    assert f"({PINNED})" not in e.value.message.split("parsed:")[1].split("\n")[0], \
        "the parsed GUID must be the save's own, not the one it contains"


def test_a_substring_save_never_reaches_the_bridge(world, monkeypatch, tmp_path):
    """And the refusal is before any write, not after placement."""
    asset = (f"DemoCity (SaveGameMetadata:{'b' * 32} $9 "
             f"[assetdb://user/Saves/x/{PINNED}.cok])")
    monkeypatch.setattr(live_shot, "loaded_city",
                        lambda: city_info.in_test_city(
                            asset=asset, asset_guid=None, asset_kind=None))
    rep = _run(tmp_path)
    assert rep["verdict"] == "refused", rep
    assert rep["exit_code"] == live_shot.EXIT_IDENTITY
    assert world.world.payloads("/object/place") == []
    assert world.world.instances == []


def test_the_exact_field_is_accepted(monkeypatch):
    monkeypatch.setattr(live_shot, "loaded_city", _test_city)
    info = live_shot.require_test_city()
    assert (info["asset_kind"], info["asset_guid"]) == ("SaveGameMetadata", PINNED)


# ---------------------------------------------------------- which load produced it


def test_a_new_game_load_is_refused(monkeypatch):
    """`in-city` is not enough: a map autoloaded as a new game never read the save."""
    monkeypatch.setattr(live_shot, "loaded_city",
                        lambda: city_info.in_test_city(purpose="NewGame", is_save_load=False))
    with pytest.raises(live_shot.Refusal) as e:
        live_shot.require_test_city()
    assert "not reached by loading a save" in e.value.message


def test_a_load_in_another_mode_is_refused(monkeypatch):
    monkeypatch.setattr(live_shot, "loaded_city",
                        lambda: city_info.in_test_city(mode="MainMenu"))
    with pytest.raises(live_shot.Refusal) as e:
        live_shot.require_test_city()
    assert "game mode" in e.value.message


def test_a_foreign_session_refuses(monkeypatch):
    """Two lanes in one world make every report ambiguous; the other lane owns it."""
    monkeypatch.setattr(live_shot, "loaded_city",
                        lambda: city_info.in_test_city(
                            foreign_session={"lane": "asset-proof", "since": 1.0}))
    with pytest.raises(live_shot.Refusal) as e:
        live_shot.require_test_city()
    assert "another lane's session" in e.value.message


def test_the_real_loaded_city_reports_the_load_and_the_identity(monkeypatch):
    """`loaded_city()` itself, unpatched, over a stubbed `testcity.status()`.

    This is what stops the "`last_load` is only checked when present" tolerance from
    becoming a hole in the live path: with the real function, the field is always
    there, and it is the one the gate reads.
    """
    import testcity

    monkeypatch.setattr(testcity, "status", lambda: {
        "phase": "in-city", "asset": _test_city()["asset"],
        "asset_kind": "SaveGameMetadata", "asset_guid": PINNED, "is_test_city": True,
        "last_load": {"mode": "Game", "purpose": "LoadGame", "is_save_load": True},
        "loads": 1, "session": "31:0123456789ab", "log_offset": 31})
    monkeypatch.setattr(testcity, "_foreign_session", lambda: None)
    info = live_shot.loaded_city()
    assert info["last_load"]["purpose"] == "LoadGame"
    assert info["asset_guid"] == PINNED
    assert live_shot.require_test_city()["is_test_city"] is True


def test_the_identity_in_the_report_is_the_field_the_gate_checked(monkeypatch, tmp_path):
    with bridge_stub.StubBridge() as stub:
        monkeypatch.setattr(live_shot, "BRIDGE", stub.base_url)
        monkeypatch.setattr(live_shot, "loaded_city", _test_city)
        stub.world.shot_delay = 0.1
        rep = _run(tmp_path)
    assert rep["verdict"] == "pass", rep.get("error")
    assert rep["city"]["asset_guid"] == PINNED
    assert rep["city"]["asset_kind"] == "SaveGameMetadata"
    assert rep["city"]["load"]["purpose"] == "LoadGame"
    fp = rep["world_fingerprint"]
    assert fp["asset_guid"] == PINNED and fp["asset_kind"] == "SaveGameMetadata"
    assert (fp["mode"], fp["purpose"]) == ("Game", "LoadGame")
    assert fp["loads"] == 1, "the fingerprint must say which load put this world here"
    assert fp["session"] == "31:0123456789ab"
    assert fp["foreign_lane"] is None


# ------------------------------------------------ a world that changes mid-run


def test_a_world_switch_during_the_run_skips_the_cleanup(world, monkeypatch, tmp_path):
    """The subject gate wants to remove the entity; the world is no longer that world.

    The id `world.world.instances[0]` would be a *guess* in the new world -- that is
    precisely the call that deletes an operator's object. So: no `/object/remove`
    at all, the stub world keeps its instance, and the report says `skipped`.
    """
    cities = _CityThatChanges(after=1)
    monkeypatch.setattr(live_shot, "loaded_city", cities)
    rep = _run(tmp_path)
    assert rep["verdict"] == "refused", rep
    assert rep["exit_code"] == live_shot.EXIT_IDENTITY
    assert "changed during this run" in rep["error"]
    assert world.world.payloads("/object/remove") == [], \
        "cleanup removed by an entity id in a world this run did not place into"
    assert len(world.world.instances) == 1, "the placed instance must be left standing"
    assert rep["cleanup"]["skipped"] is True
    assert rep["cleanup"]["ok"] is False, "a skipped cleanup is not a clean one"
    assert rep["cleanup"]["drift"], "the report must name what changed"
    assert any(w.startswith("CLEANUP SKIPPED") for w in rep["warnings"]), rep["warnings"]


def test_a_world_switch_is_caught_even_when_no_frame_was_taken(world, monkeypatch,
                                                              tmp_path):
    """The exit path re-decides, because an exception can land before the subject step.

    Here the screenshot never lands, so the run raises `Transport` before the subject
    gate. The cleanup in `finally` is the only chance to write -- and it must still
    notice the world moved.
    """
    cities = _CityThatChanges(after=1)
    monkeypatch.setattr(live_shot, "loaded_city", cities)
    world.world.write_frames = False
    # The stub will never deliver a frame. Exercise the real timeout/cleanup
    # path without waiting for the 30s production deadline.
    rep = _run(tmp_path, timeout=1.0)
    assert rep["verdict"] in ("failed", "refused"), rep
    assert world.world.payloads("/object/remove") == []
    assert len(world.world.instances) == 1
    assert rep["cleanup"]["skipped"] is True, rep.get("cleanup")


def test_an_unchanged_world_still_cleans_up_before_the_control_frame(world, monkeypatch,
                                                                     tmp_path):
    """The guard must not turn a normal run into a skipped cleanup."""
    monkeypatch.setattr(live_shot, "loaded_city", _test_city)
    rep = _run(tmp_path)
    assert rep["verdict"] == "pass", rep.get("error")
    assert rep["cleanup"]["ok"] is True
    assert rep["cleanup"].get("skipped") is None
    assert world.world.instances == []


# ------------------------------------------------------------- the drift helper


def test_no_drift_for_an_identical_world(monkeypatch):
    monkeypatch.setattr(live_shot, "loaded_city", _test_city)
    before = live_shot.fingerprint()
    assert live_shot.world_drift(before) == []


def test_drift_names_every_field_that_moved(monkeypatch):
    before = live_shot.fingerprint(_test_city())
    other = _other_city()
    other["phase"] = "loading"          # a reload: the world is being replaced
    other["foreign_session"] = {"lane": "asset-proof", "since": 1.0}
    monkeypatch.setattr(live_shot, "loaded_city", lambda: other)
    drift = live_shot.world_drift(before)
    assert any(d.startswith("asset_guid:") for d in drift), drift
    # One changed field would be enough to refuse; the report lists them all so the
    # reader can tell a reload from another lane taking the lock mid-run.
    for field in ("phase", "foreign_lane"):
        assert any(d.startswith(field + ":") for d in drift), (field, drift)


def test_an_unreadable_world_counts_as_drift(monkeypatch):
    """Cannot confirm the world -> cannot delete in it. Same rule as the gate."""
    def boom():
        raise RuntimeError("no env")

    monkeypatch.setattr(live_shot, "fingerprint", boom)
    drift = live_shot.world_drift({"asset_guid": PINNED, "loads": 1,
                                   "session": "31:0123456789ab", "mode": "Game",
                                   "purpose": "LoadGame"})
    assert drift and "could not be re-read" in drift[0]


def test_a_missing_fingerprint_is_drift():
    """"We forgot to record it" is not "it did not change"."""
    assert live_shot.world_drift(None)


# ------------------------------- a reload of the *same* save is still a new world
#
# The review's sharpest point: comparing asset GUID alone cannot see a reload, because
# the GUID string is identical. The load counter and the session name are what move.


def test_a_second_load_of_the_same_guid_is_drift(monkeypatch):
    """Same save, same GUID, second load: the entity ids from the first are gone."""
    before = live_shot.fingerprint(_test_city())
    monkeypatch.setattr(live_shot, "loaded_city",
                        lambda: city_info.in_test_city(loads=2))
    drift = live_shot.world_drift(before)
    assert any(d.startswith("loads:") for d in drift), drift


def test_a_new_session_with_the_same_load_count_is_drift(monkeypatch):
    """"A session loaded the same save once" and "the same session did" differ."""
    before = live_shot.fingerprint(_test_city())
    monkeypatch.setattr(live_shot, "loaded_city",
                        lambda: city_info.in_test_city(session="140:ffffffffffff",
                                                       log_offset=140))
    drift = live_shot.world_drift(before)
    assert any(d.startswith("session:") for d in drift), drift


def test_a_reread_that_cannot_name_the_load_is_drift(monkeypatch):
    """Absence of evidence is not sameness: the write it authorises is a delete."""
    before = live_shot.fingerprint(_test_city())
    monkeypatch.setattr(live_shot, "loaded_city",
                        lambda: city_info.in_test_city(loads=None, session=None))
    drift = live_shot.world_drift(before)
    assert len(drift) == 1 and "could not be identified" in drift[0], drift


def test_a_skipped_cleanup_is_not_undone_when_the_world_looks_right_again(
        world, monkeypatch, tmp_path):
    """The exit path may not overrule the skip.

    The scenario the review named: the run places, the world flips (so the subject
    gate skips the removal), then the world flips *back* -- which is exactly what a
    reload of the same save looks like. If the finally-block re-decided on the
    current read it would now find "the same world", and remove an entity id that
    the reload has already invalidated.
    """
    reads = {"n": 0}
    real = live_shot.loaded_city

    def flapping():
        reads["n"] += 1
        # 1: the gate. 2: the drift check before the removal -> the world has moved,
        # so the removal is skipped. 3+: every later read says "the test city again",
        # which is what a reload of the same save looks like.
        return _other_city() if reads["n"] == 2 else _test_city()

    monkeypatch.setattr(live_shot, "loaded_city", flapping)
    rep = _run(tmp_path)
    assert rep["verdict"] == "refused", rep
    assert rep["cleanup"]["skipped"] is True
    assert world.world.payloads("/object/remove") == [], (
        "the exit path removed by an id the reload had already invalidated"
    )
    assert len(world.world.instances) == 1


# --------------------------- the load, the mode and the session fail closed


@pytest.mark.parametrize("over", [
    {"mode": None, "purpose": None},
    {"purpose": "NewGame"},
    {"loads": None},
    {"loads": 0},
    {"session": None},
    {"log_offset": None},
])
def test_the_gate_refuses_when_it_cannot_say_which_load_this_is(monkeypatch, over):
    """Every one of these is "cannot tell", and "cannot tell" is a refusal here."""
    monkeypatch.setattr(live_shot, "loaded_city",
                        lambda: city_info.in_test_city(**over))
    with pytest.raises(live_shot.Refusal) as e:
        live_shot.require_test_city()
    assert e.value.exit_code == live_shot.EXIT_IDENTITY


def test_a_harness_that_omits_the_loading_entirely_is_refused(monkeypatch):
    """The tolerance this replaces: "no `last_load` key means an old caller".

    That read as harmless and was not -- it is precisely the claim that separates a
    loaded save from an autoloaded map, omitted by the party being checked.
    """
    monkeypatch.setattr(live_shot, "loaded_city",
                        lambda: {"asset": city_info.ASSET,
                                 "is_test_city": True, "phase": "in-city"})
    with pytest.raises(live_shot.Refusal) as e:
        live_shot.require_test_city()
    assert "not reached by loading a save" in e.value.message


def test_the_seed_fingerprint_is_the_read_the_gate_checked(world, monkeypatch, tmp_path):
    """The seed must be the dict the gate validated, not a fresh read taken after it.

    This is causal, not decorative: the world is correct for exactly one read (the
    gate's) and different for every read after it. If `shot()` re-read the world to
    seed its fingerprint, the seed would already say "different world", the drift
    check before cleanup would compare two matching reads, find nothing, and delete
    by an id it cannot vouch for. So the assertion is the absence of that delete --
    which can only happen if the seed came from the gate's answer.
    """
    monkeypatch.setattr(live_shot, "loaded_city", _CityThatChanges(after=1))
    rep = _run(tmp_path)
    assert rep["verdict"] == "refused", rep
    assert rep["world_fingerprint"]["asset_guid"] == PINNED, (
        "the recorded fingerprint is the world the gate accepted")
    assert rep["world_fingerprint"]["loads"] == 1
    assert world.world.payloads("/object/remove") == []
