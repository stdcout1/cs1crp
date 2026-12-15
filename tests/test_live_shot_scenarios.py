"""The failure scenarios an unattended capture loop actually meets, offline.

`tests/test_live_shot.py` covers the gates one at a time. This file covers the
*situations*: more than one bridge listening, a frame from the previous run sitting
at the path, a city it cannot name, a placement that creates nothing, and a frame
with no subject in it. Each of these has produced a confident wrong report at some
point, so each is pinned with the assertion that would have caught it.

The distinction that keeps being lost, and which every test here re-states:

    a frame came out  !=  the frame shows the object this run placed

`ok` answers the first. `verdict` answers the second, and `claims` says which parts
of the second were actually measured. A test that only asserts `ok` is how a
screenshot of somebody else's parked train gets reported as evidence.
"""
from __future__ import annotations

import json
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


def _in_test_city():
    """The full answer -- see tests/city_info.py for why every field is needed."""
    return city_info.in_test_city()


@pytest.fixture()
def world(monkeypatch):
    with bridge_stub.StubBridge() as stub:
        monkeypatch.setattr(live_shot, "BRIDGE", stub.base_url)
        monkeypatch.setattr(live_shot, "loaded_city", _in_test_city)
        stub.world.shot_delay = 0.12
        yield stub


def _run(tmp_path, **kw):
    kw.setdefault("out", str(tmp_path / "shot.png"))
    return live_shot.shot("GOMP36PH", **kw)


# ------------------------------------------------------- two bridges, one of them real


class TestTwoBridgesListening:
    """The scenario the stub was built for: a second game instance is up.

    The real failure is not "two stubs disagree"; it is that a run talks to whichever
    port it was told to and reports on a world it never inspected. So the tool must
    say which bridge it spoke to, and the report must be enough to tell the two runs
    apart after the fact -- otherwise two lanes' evidence is indistinguishable.
    """

    def test_each_run_reports_which_bridge_it_used(self, monkeypatch, tmp_path):
        with bridge_stub.StubBridge() as a, bridge_stub.StubBridge() as b:
            assert a.base_url != b.base_url
            monkeypatch.setattr(live_shot, "BRIDGE", a.base_url)
            monkeypatch.setattr(live_shot, "loaded_city", _in_test_city)
            a.world.shot_delay = b.world.shot_delay = 0.1
            rep_a = _run(tmp_path, out=str(tmp_path / "a.png"))
            monkeypatch.setattr(live_shot, "BRIDGE", b.base_url)
            rep_b = _run(tmp_path, out=str(tmp_path / "b.png"))

        assert rep_a["opens"]["bridge"] == a.base_url
        assert rep_b["opens"]["bridge"] == b.base_url
        assert rep_a["opens"]["bridge"] != rep_b["opens"]["bridge"]
        # and each actually touched only its own world
        assert a.world.instances == [] and b.world.instances == []
        assert a.world.payloads("/object/place") and b.world.payloads("/object/place")

    def test_objects_placed_on_one_bridge_do_not_leak_into_the_other(
            self, monkeypatch, tmp_path):
        """A leftover on the other bridge must not be counted, framed or removed."""
        with bridge_stub.StubBridge() as a, bridge_stub.StubBridge() as b:
            b.world.add(x=200.0, z=40.0, yaw=90.0)      # sitting exactly on our target
            monkeypatch.setattr(live_shot, "BRIDGE", a.base_url)
            monkeypatch.setattr(live_shot, "loaded_city", _in_test_city)
            a.world.shot_delay = 0.1
            rep = _run(tmp_path)

            assert rep["verdict"] == "pass", rep.get("error")
            # The occupying instance is on the OTHER bridge: it must not have blocked
            # this run, and it must not have been deleted either.
            assert rep["world"]["instances_before"] == 0
            assert len(b.world.instances) == 1
            assert a.world.instances == []

    def test_a_dead_second_bridge_does_not_change_the_verdict(self, monkeypatch, tmp_path):
        """The tool talks to one base url; a stray listener elsewhere is irrelevant."""
        with bridge_stub.StubBridge() as live:
            with bridge_stub.StubBridge() as spare:
                spare.server.shutdown()          # now nothing answers on spare.port
                spare.server.server_close()
                monkeypatch.setattr(live_shot, "BRIDGE", live.base_url)
                monkeypatch.setattr(live_shot, "loaded_city", _in_test_city)
                live.world.shot_delay = 0.1
                rep = _run(tmp_path)
            assert rep["verdict"] == "pass", rep.get("error")
            assert rep["opens"]["bridge"] == live.base_url


# ------------------------------------------------------------------- stale frames


class TestStaleFramesAreNeverAccepted:
    def test_a_frame_from_the_previous_run_at_the_exact_path_is_not_this_runs(
            self, world, tmp_path):
        """The strongest form: a real, decodable, correctly-sized PNG already there.

        Nothing about that file is malformed. The only thing wrong with it is that
        this run did not produce it -- so `mtime` is the evidence, and the run must
        fail rather than hand back last run's picture under this run's name.
        """
        out = tmp_path / "shot.png"
        world.world.old_mtime = True             # the writer backdates the file
        rep = _run(tmp_path, out=str(out), views=["right"], timeout=3.0)
        assert rep["verdict"] != "pass", rep
        assert rep["ok"] is False
        assert rep["claims"]["captured"] is False
        assert ("predates" in (rep.get("error") or "")
                or "never appeared" in (rep.get("error") or "")), rep.get("error")

    def test_the_stale_file_is_not_published_under_the_out_name(self, world, tmp_path):
        """`--out` is what a human is shown, so a failed run must not fill it."""
        out = tmp_path / "shot.png"
        out.write_bytes(b"not a png from this run")
        world.world.write_frames = False
        rep = _run(tmp_path, out=str(out), views=["right"], timeout=2.0)
        assert rep["verdict"] != "pass"
        assert rep["out_updated"] is False
        assert out.read_bytes() == b"not a png from this run", \
            "a failed run must not overwrite --out with a frame it could not verify"

    def test_a_preexisting_file_is_reported_by_what_it_was(self, world, tmp_path):
        """The report must say whether a file was there: 'absent' vs 'existed'."""
        from PIL import Image
        out = tmp_path / "shot.right.png"
        Image.new("RGB", (bridge_stub.FRAME_W, bridge_stub.FRAME_H),
                  (10, 20, 30)).save(out)
        assert out.exists()
        world.world.write_frames = False
        rep = _run(tmp_path, views=["right"], timeout=2.0)
        assert "existed" in (rep.get("error") or ""), rep.get("error")


# ------------------------------------------------------------------- the city gate


class TestAnUnnameableCityRefuses:
    def test_no_loaded_city_at_all_refuses(self, monkeypatch, tmp_path):
        monkeypatch.setattr(live_shot, "loaded_city",
                            lambda: city_info.in_test_city(
                                asset=None, asset_kind=None, asset_guid=None,
                                is_test_city=False, phase="main-menu",
                                mode=None, purpose=None, loads=0, session=None))
        with bridge_stub.StubBridge() as stub:
            monkeypatch.setattr(live_shot, "BRIDGE", stub.base_url)
            rep = _run(tmp_path)
            assert rep["verdict"] == "refused"
            assert stub.world.payloads("/object/place") == []

    def test_a_city_whose_name_cannot_be_read_refuses_rather_than_guessing(
            self, monkeypatch, tmp_path):
        """Unknown is not 'probably fine'. The cost of guessing is a mutated save."""
        monkeypatch.setattr(live_shot, "loaded_city",
                            lambda: city_info.in_test_city(
                                asset="", asset_kind=None, asset_guid=None,
                                is_test_city=False))
        with bridge_stub.StubBridge() as stub:
            monkeypatch.setattr(live_shot, "BRIDGE", stub.base_url)
            rep = _run(tmp_path)
            assert rep["verdict"] == "refused", rep
            assert stub.world.payloads("/object/place") == []
            assert stub.world.payloads("/screenshot") == []

    def test_the_refusal_names_the_city_it_found(self, monkeypatch, tmp_path):
        """A refusal that cannot say what it found is unactionable."""
        monkeypatch.setattr(live_shot, "loaded_city",
                            lambda: city_info.in_test_city(
                                asset="DemoCity (SaveGameMetadata:ffff)",
                                asset_kind=None, asset_guid=None, is_test_city=False))
        with bridge_stub.StubBridge() as stub:
            monkeypatch.setattr(live_shot, "BRIDGE", stub.base_url)
            rep = _run(tmp_path)
        assert rep["verdict"] == "refused"
        assert "DemoCity" in rep["error"], rep["error"]


# --------------------------------------------------------------- nothing was created


class TestAPlacementThatCreatesNothing:
    def test_zero_entities_is_not_a_capture(self, world, tmp_path):
        world.world.spawn_ok = False             # ok:true, spawned:0
        rep = _run(tmp_path)
        assert rep["verdict"] == "failed"
        assert rep["claims"]["captured"] is False
        assert world.world.payloads("/screenshot") == []
        assert world.world.payloads("/object/remove") == [], \
            "nothing was created, so there is nothing to remove"

    def test_zero_entities_is_not_confused_with_a_subject_that_did_not_render(
            self, world, tmp_path):
        """Both produce 'no diff', but they are different failures with different fixes.

        One is a placement failure (nothing exists); the other is a rendering or
        framing failure (it exists, somewhere else). Reporting the second as the first
        sends someone to re-place an object that is already there.
        """
        world.world.spawn_ok = False
        rep_zero = _run(tmp_path, out=str(tmp_path / "zero.png"))
        assert "nothing was created" in rep_zero["error"]

        world.world.spawn_ok = True
        world.world.render_subject = False
        rep_unrendered = _run(tmp_path, out=str(tmp_path / "unrendered.png"))
        assert rep_unrendered["error"] != rep_zero["error"]
        assert "nothing was rendered" in rep_unrendered["error"]

    def test_a_prefab_the_world_does_not_know_is_reported_by_route(
            self, world, tmp_path):
        """The stub answers an unknown prefab the way the real bridge does: no spawn."""
        world.world.spawn_ok = False
        rep = live_shot.shot("NO_SUCH_PREFAB", out=str(tmp_path / "x.png"))
        assert rep["verdict"] == "failed"
        assert "spawned" in json.dumps(rep["steps"]["place"])


# ------------------------------------------------------------------ no subject case


class TestAFrameWithNoSubjectInIt:
    def test_the_subject_gate_refuses_to_call_an_empty_frame_a_pass(
            self, world, tmp_path):
        world.world.render_subject = False
        rep = _run(tmp_path)
        assert rep["verdict"] == "visual-fail", rep.get("error")
        assert rep["claims"]["subject_proven_present"] is False
        assert rep["claims"]["visual_acceptance"] is False
        # the artifacts are still kept: the picture is the evidence of the failure
        assert rep["artifacts"], "the failed frame must be available for inspection"

    def test_an_empty_frame_still_cleans_up(self, world, tmp_path):
        world.world.render_subject = False
        _run(tmp_path)
        assert world.world.instances == []

    def test_the_report_distinguishes_captured_from_proven(self, world, tmp_path):
        """`captured` and `subject_proven_present` must be able to disagree."""
        world.world.render_subject = False
        rep = _run(tmp_path)
        assert rep["claims"]["captured"] is True, "a PNG did come out"
        assert rep["claims"]["subject_proven_present"] is False, \
            "but nothing in it was proven to be the object"
