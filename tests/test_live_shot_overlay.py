"""`live_shot.py` must refuse to call a frame-with-a-modal a pass.

The defect this pins, measured on 2026-12-14 during the five-vehicle port wave:

    live_shot.shot("GOMP36PH") -> ok: true, spawned: 1, 871 KB, 1920x1080,
    mean RGB (68, 76, 50), 65,691 unique colours

and the subject was completely hidden behind the "MILESTONE 1 UNLOCKED / TINY
VILLAGE" modal. Every cheap sanity check -- non-zero size, plausible exposure,
colour variety, placement succeeded -- passes on that frame, because a modal over
a city is still a colourful, well-exposed picture of a city.

Three colour/shape detectors were built and **rejected on measurement** before the
differential one was kept. Those rejections are pinned here too: they are the
reason the shipped detector looks the way it does, and a future reader who
"simplifies" it back to a colour test should fail these tests.

  1. "large dark-navy centred block".  Night sky: upper gradient is navy, uniform
     and centred -> flagged. FALSE POSITIVE on a legitimate shot.
  2. "flat uniform cells".  Smooth night sky: 100% of cells uniform. Modal frame:
     13%. It separates sky from panel, not panel from world.
  3. "one dominant quantised colour forming a big rectangle".  The modal's own
     body colour covers 6.5% of the frame in a 1882x790 bbox at 9% fill -- the
     panel has gradients, an illustration and text, so it is not flat.

What survives: **static UI does not move when the camera does.** Two views, look
for a large rectangle of bit-identical pixels near frame centre. Nothing rendered
is identical across a camera move.

The synthetic frames here are built, not captured, so these tests run everywhere.
The real-pixel evidence (7.3% / centre (0.67, 0.49) on the contaminated frame) is
recorded in the docstring of `live_shot.static_overlay` and reproduced by
`test_the_real_contaminated_frame_is_flagged` when the image is present.
"""
from __future__ import annotations

import os
import sys

import numpy as np
import pytest
from PIL import Image

_HERE = os.path.dirname(os.path.abspath(__file__))
_REPO = os.path.dirname(_HERE)
sys.path.insert(0, os.path.join(_REPO, "tools"))

import live_shot  # noqa: E402
import city_info  # noqa: E402


# ---------------------------------------------------------------- frame builders


def _world(seed: int = 0, w: int = 640, h: int = 360) -> np.ndarray:
    """A noisy, textured 'city' -- what a real render looks like: never flat."""
    rng = np.random.default_rng(seed)
    y = np.linspace(0, 1, h)[:, None, None]
    base = np.empty((h, w, 3), np.float32)
    base[:, :, 0] = 40 + 70 * y[:, :, 0]
    base[:, :, 1] = 60 + 60 * y[:, :, 0]
    base[:, :, 2] = 30 + 40 * y[:, :, 0]
    base += rng.normal(0, 18, base.shape)          # texture everywhere
    # a few hard-edged dark blocks, like buildings
    for _ in range(25):
        x0 = rng.integers(0, w - 30)
        bw = rng.integers(12, 40)
        bh = rng.integers(20, 90)
        base[h - bh:, x0:x0 + bw] = rng.integers(10, 40, 3)
    return np.clip(base, 0, 255).astype(np.uint8)


def _with_modal(world: np.ndarray, w_frac=(0.36, 0.63), h_frac=(0.22, 0.76)) -> np.ndarray:
    """The same world with a static, rounded, gradient panel over the centre."""
    out = world.astype(np.float32).copy()
    h, w, _ = out.shape
    y0, y1 = int(h * h_frac[0]), int(h * h_frac[1])
    x0, x1 = int(w * w_frac[0]), int(w * w_frac[1])
    # A panel is not one flat colour: give it a vertical gradient, a bright
    # illustration, buttons and text-like speckle. This matters -- the real modal
    # has a trophy illustration, four text blocks and two buttons on it, which is
    # exactly why a "dominant flat colour" detector could not find it (its body
    # colour covers 6.5% of the frame at 9% fill of its bbox).
    for y in range(y0, y1):
        t = (y - y0) / max(1, (y1 - y0))
        out[y, x0:x1] = (18 + 22 * t, 24 + 24 * t, 40 + 34 * t)
    out[y0 + 20:y0 + 70, x0 + 40:x1 - 40] = (240, 170, 150)      # the trophy art
    out[y1 - 34:y1 - 12, x0 + 20:x1 // 2 - x0 // 2 + 4] = (40, 190, 130)   # buttons
    out[y1 - 34:y1 - 12, (x0 + x1) // 2 + 6:x1 - 20] = (40, 190, 130)
    # text rows: horizontal speckle, like the reward list
    rng = np.random.default_rng(11)
    for band in (y0 + 100, y0 + 130, y0 + 160):
        for y in range(band, band + 9):
            xs = rng.integers(x0 + 30, x1 - 30, 26)
            out[y, xs] = (225, 228, 235)
    return np.clip(out, 0, 255).astype(np.uint8)


def _save(tmp_path, name, arr):
    p = str(tmp_path / name)
    Image.fromarray(arr).save(p)
    return p


def _night_sky(w: int = 640, h: int = 360, noise: float = 0.0) -> np.ndarray:
    y = np.linspace(0, 1, h)[:, None]
    out = np.zeros((h, w, 3), np.float32)
    out[:, :, 0] = 8 + 40 * y
    out[:, :, 1] = 12 + 50 * y
    out[:, :, 2] = 34 + 45 * y
    if noise:
        out += np.random.default_rng(7).normal(0, noise, out.shape)
    return np.clip(out, 0, 255).astype(np.uint8)


# --------------------------------------------------------------------- the gate


class TestTheDifferentialDetector:
    def test_a_static_large_centred_panel_is_flagged(self, tmp_path):
        """The defect: modal over the subject, two views, panel does not move."""
        w = _world(1)
        a = _with_modal(w)
        b = _with_modal(np.roll(w, 90, axis=1))     # same panel, different world
        r = live_shot.static_overlay(_save(tmp_path, "a.png", a),
                                     _save(tmp_path, "b.png", b))
        assert r["overlay"] is True, r
        assert r["camera_moved"] is True, r
        assert 0.25 < r["centre"][0] < 0.75 and 0.25 < r["centre"][1] < 0.75

    def test_a_clean_pair_is_not_flagged(self, tmp_path):
        """Negative control: the world changes everywhere, nothing is overlaid."""
        a = _world(2)
        b = np.roll(a, 120, axis=1)                 # a camera move: all pixels differ
        r = live_shot.static_overlay(_save(tmp_path, "a.png", a),
                                     _save(tmp_path, "b.png", b))
        assert r["overlay"] is False, r

    def test_identical_frames_are_not_reported_as_an_overlay(self, tmp_path):
        """A non-moving camera is a different defect and must be named as one."""
        a = _world(3)
        p = _save(tmp_path, "a.png", a)
        r = live_shot.static_overlay(p, p)
        assert r["overlay"] is False, "identical frames are not evidence of an overlay"
        assert r["camera_moved"] is False, "but the caller must be told the camera did not move"

    def test_a_size_mismatch_is_an_error_not_a_pass(self, tmp_path):
        a = _save(tmp_path, "a.png", _world(4, 640, 360))
        b = _save(tmp_path, "b.png", _world(4, 320, 180))
        r = live_shot.static_overlay(a, b)
        assert "error" in r, r


class TestTheRejectedColourHeuristicsStayRejected:
    """Each of these is why the shipped detector is differential, not chromatic.

    If one of these ever starts passing, the detector has regressed to a colour
    test and the night-sky false positive is back.
    """

    def test_a_night_sky_is_not_an_overlay(self, tmp_path):
        """Rejected heuristic 1 (navy + centred) and 2 (flat cells) both fail here."""
        a = _save(tmp_path, "sky_a.png", _night_sky())
        b = _save(tmp_path, "sky_b.png", _night_sky(noise=25.0))
        # A camera move on a night sky changes the noise, so the differential holds.
        r = live_shot.static_overlay(a, b)
        assert r["overlay"] is False, "a navy centred sky is not a modal -- " + str(r)

    def test_no_single_colour_covers_most_of_the_panel(self):
        """Rejected heuristic 3: why 'dominant flat colour' could not find the panel.

        The claim is not that the panel is many-coloured -- a smooth gradient is
        only a few dozen distinct RGB values. The claim that killed heuristic 3 is
        that the panel's *largest single quantised colour* is a small minority of
        it, because the illustration, the text and the buttons break it up. A
        detector looking for one big flat rectangle of a dominant colour therefore
        finds the panel's bbox at ~9% fill and has to reject it.
        """
        w = _with_modal(_world(5))
        h, _wd, _ = w.shape
        centre = w[int(h * 0.22):int(h * 0.76), int(_wd * 0.36):int(_wd * 0.63)]
        q = centre // 8
        keys = q[:, :, 0].astype(np.int32) * 4096 + q[:, :, 1] * 64 + q[:, :, 2]
        _vals, counts = np.unique(keys.ravel(), return_counts=True)
        dominant = counts.max() / keys.size
        assert dominant < 0.70, (
            f"the largest single colour covers {dominant:.0%} of the panel; if that "
            "were true, a dominant-flat-colour detector would have worked and the "
            "differential one would be unnecessary complexity")


@pytest.mark.skipif(
    not os.path.exists(os.path.join(_REPO, "out", "live", "pair-right.png")),
    reason="real contaminated frame pair from the 2026-12-14 session is not present")
def test_the_real_contaminated_frame_is_flagged():
    """The actual evidence: the milestone modal over the MP36PH, right vs left."""
    r = live_shot.static_overlay(os.path.join(_REPO, "out", "live", "pair-right.png"),
                                 os.path.join(_REPO, "out", "live", "pair-left.png"))
    assert r["overlay"] is True, r
    assert r["frac"] > 0.05, r
    assert r["camera_moved"] is True, r


def _in_test_city() -> dict:
    """What `loaded_city()` reports when the pinned test city is the one loaded."""
    return city_info.in_test_city()


class TestTheWiringIntoShot:
    def test_shot_refuses_to_pass_when_the_overlay_check_cannot_run(self, monkeypatch, tmp_path):
        """An unmeasured gate must fail, not silently pass -- that is how the modal shipped.

        Driven through the offline world stub rather than a hand-rolled route table, so
        the identity, subject and overlay gates all see one consistent little world.
        The injected defect is the one that matters here: the camera is asked to move
        but the frames come back identical, so a static overlay cannot be ruled out.
        """
        import bridge_stub

        with bridge_stub.StubBridge() as stub:
            monkeypatch.setattr(live_shot, "BRIDGE", stub.base_url)
            monkeypatch.setattr(live_shot, "alive", lambda *a, **k: True)
            monkeypatch.setattr(live_shot, "loaded_city", _in_test_city)
            stub.world.frozen_frames = True      # identical frames, whatever the camera
            rep = live_shot.shot("GOMP36PH", out=str(tmp_path / "s.png"), view="right")

        # A gate that could not be measured is a plumbing failure, not a pass and not
        # a visual verdict: the exit code has to say "the tool could not answer", so a
        # caller does not retry it as if the picture were wrong.
        assert rep["ok"] is False, rep
        assert rep["verdict"] == "failed", rep
        assert rep["exit_code"] == live_shot.EXIT_TRANSPORT, rep
        assert "not different" in rep["error"] or "could not run" in rep["error"], rep
        # The raw measurement is still published, so the operator can see *why*.
        assert rep["steps"]["overlay"]["camera_moved"] is False, rep["steps"]["overlay"]
