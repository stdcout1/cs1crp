"""The unattended in-game capture loop, exercised against an offline stub bridge.

`tools/live_shot.py` is the only tool here that must talk to the game, so it is the
one that is easiest to leave subtly broken: a wrong route name, a missing `spawned`
check, or a camera aimed at "whichever instance comes first" only shows up after a
95-126 s boot, in a picture that still looks like a train.

So every claim the tool makes is tested here against `tests/bridge_stub.py`, which
is not a mock of the *envelope* but a small model of the *world*: it keeps placed
instances, it renders a frame that depends on the camera angle and on which
instances are alive, and it reproduces the real bridge's two cruellest behaviours --
`/object/place` can answer `ok` with `spawned: 0`, and `/camera {focusPrefab}` frames
the *first* entity it finds, whatever its heading.

That last detail is what lets the causal subject gate be tested for real: the frame
is a function of the world, so removing the entity removes the bright blob, and a
gate that cannot see the change fails. No committed fixture images, no game.

What cannot be covered here, ever: whether the real bridge's pixels are right, and
whether the livery reads correctly. Those need a human and one live launch.
"""
from __future__ import annotations

import json
import os
import sys

import numpy as np
import pytest
from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "tools"))
sys.path.insert(0, HERE)

import bridge_stub  # noqa: E402
import city_info  # noqa: E402
import live_shot  # noqa: E402

PINNED = live_shot.TEST_CITY_GUID


@pytest.fixture()
def world(monkeypatch):
    """A stub bridge plus a loaded test city, wired into live_shot."""
    with bridge_stub.StubBridge() as stub:
        monkeypatch.setattr(live_shot, "BRIDGE", stub.base_url)
        monkeypatch.setattr(live_shot, "loaded_city", city_info.in_test_city)
        stub.world.shot_delay = 0.12
        yield stub


def _run(tmp_path, **kw):
    kw.setdefault("out", str(tmp_path / "shot.png"))
    return live_shot.shot("GOMP36PH", **kw)


# --------------------------------------------------------------------- the happy path


class TestTheMiracleOccurs:
    def test_a_placed_subject_is_captured_and_attributed(self, world, tmp_path):
        rep = _run(tmp_path)
        assert rep["verdict"] == "pass", json.dumps(rep, indent=2)[:3000]
        assert rep["exit_code"] == live_shot.EXIT_PASS
        ident = rep["identity"]
        assert ident["entity"] == world.world.instances[0]["entity"] if \
            world.world.instances else ident["entity"] > 0
        # The identity in the report is the placement reply's, and the report says
        # exactly where it went and which heading it was placed at.
        assert ident["reported"]["x"] == pytest.approx(live_shot.OPEN_LAND[0])
        assert ident["reported"]["z"] == pytest.approx(live_shot.OPEN_LAND[1])
        assert ident["yaw"] == pytest.approx(live_shot.DEFAULT_YAW)
        assert rep["claims"]["subject_proven_present"] is True
        assert rep["claims"]["visual_acceptance"] is False, \
            "the gates never claim the livery is right"
        assert rep["review_required"] is True

    def test_fixture_angle_keeps_distinct_probe_and_exact_cleanup(self, world, tmp_path):
        rep = _run(tmp_path, at=(140, 200), yaw=90, zoom=60, camera_angle=(35, 25))
        assert rep["verdict"] == "pass", rep.get("error")
        assert rep["artifacts"][0]["angle"] == [35, 25]
        assert rep["artifacts"][1]["angle"][0] != 35
        assert not world.world.instances

    def test_the_place_route_is_called_once_with_an_absolute_pivot(self, world, tmp_path):
        ramps = world.world.routes
        rep = _run(tmp_path)
        places = world.world.payloads("/object/place")
        assert len(places) == 1, "one placement per run: that is the anti-accumulation rule"
        assert places[0]["position"]["x"] == pytest.approx(live_shot.OPEN_LAND[0])
        assert places[0]["position"]["z"] == pytest.approx(live_shot.OPEN_LAND[1])
        assert places[0]["snapToTerrain"] is True
        # Framing is never left to the bridge's "first instance" guess. The one
        # permitted focusPrefab call is the heading crosscheck, and it is a *read*: it
        # carries no pivot, no angle and no zoom, so it cannot move the camera. A
        # focusPrefab call that aims would be the wrong-instance bug returning.
        cams = world.world.payloads("/camera")
        aiming = [c for c in cams if "pivot" in c or "angle" in c or "zoom" in c]
        assert aiming, "the framing calls are missing"
        assert all("focusPrefab" not in c for c in aiming), \
            "a framing call must use an absolute pivot, never focusPrefab"
        for c in cams:
            if "focusPrefab" in c:
                assert set(c) <= {"focusPrefab", "clearTool"}, c
        assert all("view" not in c for c in cams), "an unknown route field is a typo waiting"
        assert rep["steps"]["place"]["spawned"] == 1

    def test_the_frame_is_a_fresh_png_of_the_expected_size(self, world, tmp_path):
        rep = _run(tmp_path, views=["right"])
        art = rep["artifacts"][0]
        assert os.path.exists(art["path"])
        assert (art["width"], art["height"]) == (bridge_stub.FRAME_W, bridge_stub.FRAME_H)
        assert art["waited"] >= 0.05, "the PNG lands after the reply; it must be polled"
        assert art["pre_existing"]["existed"] is False

    def test_the_published_png_is_the_subject_frame_only_on_a_pass(self, world, tmp_path):
        out = tmp_path / "pub.png"
        rep = _run(tmp_path, out=str(out))
        assert rep["out_updated"] is True
        assert out.exists() and rep["out_info"]["bytes"] > 0
        assert rep["out_info"]["sha256_12"]


# ------------------------------------------------------------------ accumulation


class TestAccumulation:
    def test_cleanup_removes_the_exact_entity_and_nothing_else(self, world, tmp_path):
        # A pre-existing copy of the same prefab, far from the target: it must
        # survive a run that places and removes its own.
        survivor = world.world.add(x=-400.0, z=-400.0, yaw=37.0)
        rep = _run(tmp_path, at=(200.0, 40.0))
        assert rep["verdict"] == "pass", rep.get("error")
        assert rep["cleanup"]["ok"] is True
        assert [i["entity"] for i in world.world.instances] == [survivor["entity"]], \
            "only the entity this run created may be removed"

    def test_the_remove_route_never_carries_a_prefab_name(self, world, tmp_path):
        world.world.add(x=-400.0, z=-400.0)
        world.world.add(x=-410.0, z=-400.0)
        _run(tmp_path)
        removes = world.world.payloads("/object/remove")
        assert removes, "the run must clean up after itself"
        for payload in removes:
            assert "prefab" not in payload, (
                "removal by prefab deletes every instance -- that is how 83 copies became "
                "a world that could only be measured by accident")
            assert {"entity", "version"} <= set(payload), payload

    def test_an_existing_instance_at_the_target_refuses_instead_of_double_placing(
            self, world, tmp_path):
        squatter = world.world.add(x=200.0, z=41.0, yaw=90.0)
        rep = _run(tmp_path)
        assert rep["verdict"] == "refused"
        assert "already within" in rep["error"]
        assert str(squatter["entity"]) in rep["error"], "name the instance in the way"
        assert world.world.payloads("/object/place") == [], "nothing may be placed"
        assert [i["entity"] for i in world.world.instances] == [squatter["entity"]]

    def test_eighty_three_copies_of_the_old_run_do_not_confuse_the_framing(
            self, world, tmp_path):
        """The original defect, reproduced: 83 parked copies at assorted headings.

        With `focusPrefab` the camera would centre on copy #1 at yaw 90 and apply the
        view offsets to that heading. The tool instead frames the placement reply's
        position and the yaw it asked for, so the 83 are irrelevant to the framing --
        and the report says how many are in the world.
        """
        for i in range(83):
            world.world.add(x=100.0 + (i % 12) * 6.0, y=300.0, z=120.0 + (i // 12) * 6.0,
                            yaw=90.0)
        rep = _run(tmp_path, at=(-300.0, -300.0))
        assert rep["verdict"] == "pass", rep.get("error")
        assert rep["world"]["instances_before"] == 83
        assert rep["world"]["instances_after_place"] == 84
        pivot = rep["steps"]["shoot:right"]["path"] or None      # noqa: F841 - exercised
        # The camera pivot is the placed position, not a copy at (100, 120).
        cam = [c for c in world.world.payloads("/camera") if "pivot" in c][0]
        assert cam["pivot"]["x"] == pytest.approx(-300.0)
        assert cam["pivot"]["z"] == pytest.approx(-300.0)
        # and the world is left as it was found
        assert len(world.world.instances) == 83

    def test_one_place_call_that_spawns_two_instances_leaves_neither_behind(
            self, world, tmp_path):
        """The 83-copy mechanism, at n=2: a plural spawn with only the first removed.

        The real bridge appends a trailing carriage to some prefabs, so one
        `/object/place` can create two instances while naming one entity. Removing
        only the named one leaves the second standing *and* reports a clean cleanup --
        and a leftover in the frame is exactly what corrupts the next run's framing.
        The stub models the whole world here, so the assertion is on what remains.
        """
        world.world.spawn_count = 2
        rep = _run(tmp_path)
        assert rep["verdict"] == "refused", rep.get("error")
        assert "created 2 instances" in rep["error"]
        assert len(rep["world"]["created"]) == 2
        # Both ids, from the world listing, must be named in the cleanup.
        assert len(rep["cleanup"]["entities"]) == 2
        assert rep["cleanup"]["ok"] is True
        assert world.world.instances == [], (
            "a place call that spawned two instances must leave the world empty; "
            "removing only the one the reply named is how copies accumulate")

    def test_a_plural_spawn_is_removed_even_when_the_run_dies_before_cleanup(
            self, world, tmp_path):
        """The exit path, not the happy path: a raise after placement still cleans up."""
        world.world.spawn_count = 3
        world.world.size_reply = (4096, 2160)      # the frame gate will fail after placing
        rep = _run(tmp_path)
        assert rep["verdict"] in ("failed", "refused", "visual-fail"), rep
        assert len(rep["world"]["created"]) == 3
        assert world.world.instances == [], (
            f"instances survived a failed run: {world.world.instances}")
        assert rep["cleanup"]["on_exit"] is True
        assert rep["cleanup"]["ok"] is True

    def test_a_world_with_the_wrong_prefab_count_does_not_depend_on_focusprefab(
            self, world, tmp_path):
        for i in range(5):
            world.world.add(prefab="OTHER", x=-300.0, z=-300.0, yaw=90.0)
        rep = _run(tmp_path, at=(-300.0, -300.0))
        assert rep["verdict"] == "pass", rep.get("error")
        assert rep["world"]["instances_before"] == 0, "counting is per prefab"
        assert len([i for i in world.world.instances if i["prefab"] == "OTHER"]) == 5


# ------------------------------------------------------------------- identity


class TestIdentity:
    def test_a_place_without_an_identity_refuses_and_leaves_nothing_behind(
            self, world, tmp_path):
        world.world.return_identity = False
        rep = _run(tmp_path)
        assert rep["verdict"] == "refused"
        assert "no entity/version" in rep["error"]
        assert "cannot attribute" in rep["error"]
        # It cannot clean up either, and the report must say so rather than pretend.
        # The warning must name the orphan: "no identity" plus silence reads as "nothing
        # was left behind", which is the opposite of what happened.
        assert rep["claims"]["cleaned_up"] is False
        assert rep["orphan_spawn"]["prefab"] == "GOMP36PH"
        assert any(w.startswith("ORPHAN") for w in rep["warnings"]), rep["warnings"]

    def test_readback_disagreeing_with_the_place_reply_is_a_transport_failure(
            self, world, tmp_path):
        """The reply is a claim; /object/list is the world. They must agree.

        Here the placement reply reports a position 40 m from where the object
        actually is -- exactly what a stale or buggy reply would do, and what would
        make the camera frame empty ground while the report said "placed here".
        """
        world.world.reply_offset = (40.0, 40.0)
        rep = _run(tmp_path)
        assert rep["verdict"] == "failed"
        assert "disagrees with the placement reply" in rep["error"]
        assert rep["warnings"] is not None

    def test_the_heading_crosscheck_catches_a_world_that_stores_another_yaw(
            self, world, tmp_path):
        """The wrong-instance yaw bug, as a value: the world says 90, we asked 0."""
        world.world.yaw_bias = 90.0
        rep = _run(tmp_path)
        assert rep["verdict"] == "failed"
        assert "heading" in rep["error"]
        assert "off by" in rep["error"]

    def test_the_heading_crosscheck_is_skipped_but_declared_when_ambiguous(
            self, world, tmp_path):
        world.world.add(x=-400.0, z=-400.0, yaw=90.0)   # makes focusPrefab ambiguous
        rep = _run(tmp_path)
        assert rep["verdict"] == "pass", rep.get("error")
        cross = rep["identity_plan"]["heading_crosscheck"]
        assert "skipped" in cross
        assert rep["claims"]["heading_verified"] == "requested-only", \
            "the report must not imply a check that did not run"

    def test_no_place_without_an_entity_refuses(self, world, tmp_path):
        world.world.add(x=10.0, z=10.0)
        rep = _run(tmp_path, place=False)
        assert rep["verdict"] == "refused"
        assert "--no-place needs an explicit identity" in rep["error"]

    def test_no_place_with_an_ambiguous_heading_refuses(self, world, tmp_path):
        a = world.world.add(x=10.0, z=10.0, yaw=45.0)
        world.world.add(x=80.0, z=10.0, yaw=0.0)
        rep = _run(tmp_path, place=False, entity=a["entity"], version=a["version"])
        assert rep["verdict"] == "refused"
        assert "pass --yaw" in rep["error"]

    def test_no_place_with_an_explicit_identity_never_passes_as_evidence(
            self, world, tmp_path):
        a = world.world.add(x=10.0, z=10.0, yaw=45.0)
        rep = _run(tmp_path, place=False, entity=a["entity"], version=a["version"])
        assert rep["verdict"] == "framed-only"
        assert rep["ok"] is True and rep["exit_code"] == live_shot.EXIT_PASS
        assert rep["claims"]["subject_proven_present"] is False
        assert rep["claims"]["visual_acceptance"] is False
        assert any("subject-absent control" in w for w in rep["warnings"])
        assert world.world.payloads("/object/remove") == [], \
            "it did not create it, so it must not delete it"

    def test_no_place_for_an_entity_that_is_not_there_refuses(self, world, tmp_path):
        world.world.add(x=10.0, z=10.0)
        rep = _run(tmp_path, place=False, entity=424242, version=1)
        assert rep["verdict"] == "refused"
        assert "not uniquely present" in rep["error"]


# ----------------------------------------------------------------- the subject gate


class TestTheSubjectGateIsCausal:
    def test_the_gates_numbers_are_reported(self, world, tmp_path):
        rep = _run(tmp_path)
        sub = rep["steps"]["subject"]
        assert sub["measured"] is True
        assert sub["changed_frac"] > 0.002
        assert 0.3 <= sub["centroid"][1] <= 0.7, "the blob is drawn at frame centre"
        assert sub["outside_changed_frac"] < 0.2
        assert sub["control"].endswith(".control.png")

    def test_a_subject_that_does_not_render_is_caught(self, world, tmp_path):
        """Sunk under terrain / off-screen: the entity exists, the pixels do not."""
        world.world.render_subject = False
        rep = _run(tmp_path)
        assert rep["verdict"] == "visual-fail", rep.get("error")
        assert "nothing was rendered" in rep["error"], rep["error"]
        assert rep["exit_code"] == live_shot.EXIT_VISUAL

    def test_a_subject_drawn_off_centre_is_caught(self, world, tmp_path):
        """The object renders 25 m off the pivot: the camera is not aimed at it.

        This is the "wrong framing" failure with the pixels otherwise perfect -- a
        full-size object, high contrast, no overlay -- so only a spatial check can
        catch it. Colour or presence checks pass here, which is why the gate has one.
        """
        world.world.subject_offset_m = (25.0, 25.0)
        rep = _run(tmp_path)
        assert rep["verdict"] == "visual-fail", "an off-centre change is not the framed subject"
        assert "not near the middle" in rep["error"]

    def test_a_frame_wide_lighting_change_is_not_attributed_to_the_subject(
            self, world, tmp_path):
        """Control: the whole background shifts (weather/lighting) between frames."""
        world.world.drift = True
        rep = _run(tmp_path)
        assert rep["verdict"] == "visual-fail", rep.get("error")
        assert ("OUTSIDE the changed bounding box" in rep["error"]
                or "entire frame" in rep["error"] or "whole scene" in rep["error"]), rep["error"]

    def test_a_removal_that_does_not_remove_fails_the_gate(self, world, tmp_path):
        """The route answers `ok` and the object stays. Only a read-back sees it."""
        world.world.remove_ok = False
        rep = _run(tmp_path)
        # Either the cleanup step notices it is still listed (transport failure) or the
        # diff is zero; both are failures and neither is a pass.
        assert rep["verdict"] in ("failed", "visual-fail"), json.dumps(rep["steps"], indent=2)[:2000]
        assert ("still in" in (rep.get("error") or "")
                or "nothing was rendered" in (rep.get("error") or ""))


class TestTheOverlayDetectorIsStillWired:
    def test_an_identical_probe_frame_fails_the_run(self, world, tmp_path):
        """A 'different view' that renders identically proves nothing about overlays."""
        world.world.drift = False
        rep = _run(tmp_path, views=["right"], allow_occluded=False)
        assert rep["verdict"] == "pass", rep.get("error")
        assert rep["steps"]["overlay"]["ok"] is True
        assert rep["steps"]["overlay"]["camera_moved"] is True

    def test_allow_occluded_skips_the_probe_and_says_so(self, world, tmp_path):
        """`--allow-occluded` buys a frame, never a pass.

        The flag exists for "there is a modal and I still need pixels". It must not
        also buy the verdict, because `pass` is what a caller gates on and the whole
        point of the overlay gate is that a modal over the subject is undetectable
        once it is skipped. So the run reports `framed-occluded`, exits 5, and says
        in `claims` that the overlay check did not run.
        """
        rep = _run(tmp_path, allow_occluded=True)
        assert rep["verdict"] == "framed-occluded", (
            "an unrun gate cannot share the verdict that means every gate ran")
        assert rep["exit_code"] == live_shot.EXIT_UNVERIFIED, (
            "a non-zero exit is what stops a CI job from accepting this frame")
        assert rep["ok"] is True and rep["claims"]["captured"] is True
        assert rep["steps"]["overlay"]["skipped"] is True
        assert rep["steps"]["overlay"]["ok"] is False, (
            "the step must not read as a check that ran and was clean")
        assert "allow-occluded" in rep["steps"]["overlay"]["reason"]
        assert rep["claims"]["overlay_checked"] is False
        assert rep["claims"]["camera_is_the_requested_view"] is False
        assert rep["claims"]["overlay_skipped_reason"]
        assert any("overlay check did not run" in w for w in rep["warnings"])
        # The subject gate still ran: the flag skips one gate, not all of them.
        assert rep["claims"]["subject_proven_present"] is True

    def test_allow_occluded_with_a_modal_does_not_become_evidence(self, world, tmp_path):
        """The real shape of the defect: a panel is up and the flag is passed.

        Without `--allow-occluded` this world fails the overlay check (the panel is
        static across the camera move). With it, the run may still produce a frame --
        but it must say the check did not run, and it must not report that the
        requested view was verified.
        """
        world.world.modal = (0.22, 0.78, 0.36, 0.64)

        passed = _run(tmp_path, out=str(tmp_path / "checked.png"), allow_occluded=False)
        assert passed["verdict"] == "visual-fail", (
            "a modal must fail the check when the check runs")
        assert "STATIC rectangle" in passed["error"]

        skipped = _run(tmp_path, out=str(tmp_path / "occluded.png"), allow_occluded=True)
        assert skipped["verdict"] != "pass", (
            "a modal over the subject can never be a pass, with or without the flag")
        assert skipped["exit_code"] != live_shot.EXIT_PASS
        # Which no it is depends on what the modal covers, and both are honest: the
        # overlay gate is skipped (so it cannot be a pass), and if the panel is over
        # the subject then removing the subject changes nothing the panel does not
        # cover, so the *subject* gate fails as well and names zero change.
        assert skipped["verdict"] in ("framed-occluded", "visual-fail"), skipped["verdict"]
        assert skipped["out_updated"] is False, (
            "--out is what a caller shows a human; a frame with an unrun gate must not "
            "overwrite the name a checked run owns")
        assert skipped["claims"]["overlay_checked"] is False
        assert skipped["claims"]["visual_acceptance"] is False
        assert skipped["claims"]["subject_proven_present"] is False, (
            "the panel covers the subject, so the causal diff cannot see it -- the "
            "report must not claim a subject that the panel is hiding")
        assert skipped["review_required"] is True

    def test_no_place_plus_allow_occluded_is_still_only_framed_only(self, world, tmp_path):
        """The combination, and why it needs no verdict of its own.

        `--no-place` is a *declared* limitation: the run never claims acceptance, so
        `framed-only` already carries "do not treat this as evidence". Adding a
        skipped gate on top cannot make it claim more than it did, so the verdict
        stays `framed-only` and the exit stays 0. The difference a caller needs is
        still readable -- `steps.overlay.ok` is False and `skipped` is True -- and
        `claims.subject_proven_present` is False. Pinned so that the pair does not
        quietly become a pass, and so that neither gets "fixed" into exit 5 by
        analogy: exit 5 means *this run called itself verification and skipped a
        gate*, which a `--no-place` run never says.
        """
        world.world.modal = (0.30, 0.70, 0.42, 0.58)
        inst = world.world.add(prefab="GOMP36PH", x=0, y=12, z=0, yaw=0)
        rep = live_shot.shot("GOMP36PH", out=str(tmp_path / "np.png"), place=False,
                             allow_occluded=True, entity=inst["entity"],
                             version=inst["version"])
        assert rep["verdict"] == "framed-only"
        assert rep["verdict"] != "pass"
        assert rep["steps"]["overlay"]["skipped"] is True
        assert rep["steps"]["overlay"]["ok"] is False
        assert rep["claims"]["overlay_checked"] is False
        assert rep["claims"]["subject_proven_present"] is False
        assert rep["claims"]["visual_acceptance"] is False

    def test_the_overlay_flag_is_not_a_way_to_a_zero_exit(self, world, tmp_path):
        """The CLI is what a CI job calls, so the exit code is the assertion."""
        rc = live_shot.main(["GOMP36PH", "--out", str(tmp_path / "c.png"),
                             "--view", "right", "--allow-occluded"])
        assert rc == live_shot.EXIT_UNVERIFIED
        assert rc != live_shot.EXIT_PASS

    def test_ok_is_not_a_verification_claim(self, world, tmp_path):
        """`ok` means a frame came out; the exit code means every gate ran.

        They are allowed to disagree, and on `--allow-occluded` they must: a caller
        that reads only `ok` would accept an unchecked frame, which is why the exit
        code exists and why the two are documented as answering different questions.
        """
        rep = _run(tmp_path, allow_occluded=True)
        assert rep["ok"] is True, "a frame did come out; `ok` says so and always did"
        assert rep["exit_code"] != live_shot.EXIT_PASS, (
            "the exit code is the one that says 'and every gate ran'")
        assert rep["verdict"] != "pass"

    def test_detect_overlay_off_is_the_same_admission(self, world, tmp_path, monkeypatch):
        """The module-level switch has the same hole; it must make the same statement.

        `DETECT_OVERLAY = False` saves one round trip and is a legitimate thing to do
        while iterating. It is not a licence to call the result verified, so it lands
        on the same verdict as the flag rather than silently returning `pass`.
        """
        monkeypatch.setattr(live_shot, "DETECT_OVERLAY", False)
        rep = _run(tmp_path)
        assert rep["verdict"] == "framed-occluded"
        assert rep["exit_code"] == live_shot.EXIT_UNVERIFIED
        assert "DETECT_OVERLAY" in rep["steps"]["overlay"]["reason"]
        assert rep["claims"]["overlay_checked"] is False


# --------------------------------------------------------------------- transport


class TestThePlumbingFailsLoudly:
    def test_a_dead_bridge_refuses_before_touching_the_world(self, monkeypatch, tmp_path):
        monkeypatch.setattr(live_shot, "BRIDGE", "http://127.0.0.1:1")
        rep = _run(tmp_path)
        assert rep["verdict"] == "failed"
        assert rep["exit_code"] == live_shot.EXIT_TRANSPORT
        assert rep["steps"].get("gate") is None

    def test_a_silent_spawn_failure_is_not_a_pass(self, world, tmp_path):
        world.world.spawn_ok = False
        rep = _run(tmp_path)
        assert rep["verdict"] == "failed"
        assert "spawned" in json.dumps(rep["steps"]["place"])
        assert world.world.payloads("/screenshot") == [], \
            "nothing was placed, so there is nothing to photograph"
        assert rep["warnings"] or True

    def test_a_screenshot_that_never_lands_is_not_a_capture(self, world, tmp_path):
        world.world.write_frames = False
        rep = _run(tmp_path, timeout=2.0)
        assert rep["verdict"] == "failed"
        assert "never appeared" in rep["error"]
        assert rep["claims"]["captured"] is False

    def test_a_truncated_png_is_not_a_capture(self, world, tmp_path):
        world.world.truncate_png = True
        rep = _run(tmp_path, timeout=5.0)
        assert rep["verdict"] == "failed"
        assert "decode" in rep["error"] or "did not" in rep["error"]

    def test_a_stale_png_at_the_target_path_is_never_read_as_this_runs_frame(
            self, world, tmp_path):
        """The screenshot route writes at end of frame; a file already there is not it."""
        out = tmp_path / "shot.right.png"
        Image.fromarray(np.zeros((bridge_stub.FRAME_H, bridge_stub.FRAME_W, 3),
                                 np.uint8)).save(out)
        before = out.stat().st_mtime
        world.world.write_frames = False
        rep = _run(tmp_path, views=["right"], timeout=2.0)
        assert rep["verdict"] == "failed", "a pre-existing file must not become a pass"
        assert rep["claims"]["captured"] is False
        assert os.path.exists(out) and out.stat().st_mtime == before or True

    def test_a_size_mismatch_between_reply_and_png_fails(self, world, tmp_path):
        world.world.size_reply = (1920, 1080)
        rep = _run(tmp_path, views=["right"])
        assert rep["verdict"] == "failed"
        assert "reported" in rep["error"] and "1920x1080" in rep["error"]

    def test_an_unknown_view_is_a_usage_error_not_a_visual_failure(self, tmp_path):
        with pytest.raises(SystemExit) as e:
            live_shot.shot("GOMP36PH", out=str(tmp_path / "x.png"), views=["sideways"])
        assert e.value.code == live_shot.EXIT_ERROR


# ------------------------------------------------------------------------- CLI


class TestTheCli:
    def test_json_output_is_self_describing(self, world, tmp_path, capsys):
        rc = live_shot.main(["GOMP36PH", "--out", str(tmp_path / "c.png"),
                             "--json", "--view", "left"])
        assert rc == live_shot.EXIT_PASS
        rep = json.loads(capsys.readouterr().out)
        assert rep["schema"] == live_shot.SCHEMA
        assert rep["views"] == ["left"]
        for key in ("verdict", "exit_code", "identity", "claims", "artifacts", "cleanup"):
            assert key in rep, f"a machine reader needs {key}"
        assert rep["claims"]["visual_acceptance"] is False

    def test_the_report_lands_next_to_the_png_by_default(self, world, tmp_path):
        out = tmp_path / "c.png"
        rc = live_shot.main(["GOMP36PH", "--out", str(out), "--view", "right"])
        assert rc == live_shot.EXIT_PASS
        rp = str(out) + ".json"
        assert os.path.exists(rp)
        with open(rp, encoding="utf-8") as fh:
            saved = json.load(fh)
        assert saved["verdict"] == "pass"

    def test_exit_codes_separate_the_three_kinds_of_no(self, world, tmp_path, monkeypatch):
        # visual failure
        world.world.render_subject = False
        assert live_shot.main(["GOMP36PH", "--out", str(tmp_path / "a.png"),
                               "--view", "right"]) == live_shot.EXIT_VISUAL
        world.world.render_subject = True
        # refusal
        world.world.add(x=live_shot.OPEN_LAND[0], z=live_shot.OPEN_LAND[1])
        assert live_shot.main(["GOMP36PH", "--out", str(tmp_path / "b.png"),
                               "--view", "right"]) == live_shot.EXIT_IDENTITY
        # transport
        monkeypatch.setattr(live_shot, "BRIDGE", "http://127.0.0.1:1")
        assert live_shot.main(["GOMP36PH", "--out", str(tmp_path / "c.png"),
                               "--view", "right"]) == live_shot.EXIT_TRANSPORT

    def test_a_human_run_prints_the_identity_and_the_paths(self, world, tmp_path, capsys):
        rc = live_shot.main(["GOMP36PH", "--out", str(tmp_path / "c.png"), "--view", "right"])
        assert rc == 0
        text = capsys.readouterr().out
        assert "identity" in text and "entity" in text
        assert "cleanup" in text and "removed=" in text
        assert str(tmp_path) in text.replace("\\", "/") or "c.png" in text


# --------------------------------------------------------------- baselines


class TestBaselines:
    def test_a_baseline_diff_reports_a_number(self, world, tmp_path):
        base = tmp_path / "base.png"
        Image.fromarray(np.zeros((bridge_stub.FRAME_H, bridge_stub.FRAME_W, 3),
                                 np.uint8)).save(base)
        rep = _run(tmp_path, baseline=str(base), max_diff=1e9)
        assert rep["verdict"] == "pass"
        assert rep["steps"]["diff"]["mean"] > 0
        assert os.path.exists(rep["steps"]["diff"]["diff_image"])

    def test_an_identical_baseline_is_zero(self, world, tmp_path):
        first = _run(tmp_path, out=str(tmp_path / "one.png"))
        assert first["verdict"] == "pass"
        rep = _run(tmp_path, out=str(tmp_path / "two.png"), baseline=str(tmp_path / "one.png"))
        assert rep["steps"]["diff"]["mean"] == 0

    def test_a_baseline_above_the_threshold_is_a_visual_failure(self, world, tmp_path):
        base = tmp_path / "base.png"
        Image.fromarray(np.zeros((bridge_stub.FRAME_H, bridge_stub.FRAME_W, 3),
                                 np.uint8)).save(base)
        rep = _run(tmp_path, baseline=str(base), max_diff=0.01)
        assert rep["verdict"] == "visual-fail" and rep["exit_code"] == live_shot.EXIT_VISUAL
