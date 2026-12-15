"""What the subject gate accepts and rejects, measured in pixels rather than asserted.

The gate's job is one question: *did the pixels change because the object this run
placed appeared, or for some other reason?* A gate that answers that with a colour
count answers nothing -- the modal screenshot that started this lane had 65,691
unique colours, a plausible mean RGB of (68, 76, 50) and 871 KB of perfectly
well-formed PNG, with the subject entirely hidden behind a "MILESTONE 1 UNLOCKED"
panel. So the measurements here are all *differential*: two frames, one difference.

Two things this file is careful about, because the earlier version of this work fell
into both:

* **No tautologies.** The pass branch is exercised by taking a real 4K in-game frame
  and pasting a rectangle into it. That is synthetic, and it is labelled as such: it
  calibrates the *thresholds* against real pixel noise and real terrain detail, which
  is what thresholds need, and it cannot tell you whether a train renders correctly.
  The refusal branch is exercised on two genuinely separate captures from the
  2026-12-14 session, where the answer is not ours to choose.
* **The negative controls are real captures.** Every real pair on disk turned out to
  be a re-framing, not an object appearing, so `subject_delta` must refuse all of
  them. That is the strongest available evidence that the upper bounds are not
  decoration.

Where the numbers come from, so a reader can check them rather than trust them:

    frame                      subject px     frac of frame   verdict
    1920x1080                     160x56         0.108%        reject (floor 0.2%)
    1920x1080                     204x84         0.207%        accept
    3840x2160                   2200x900        23.9%          accept
    3840x2160                   2800x1100       37.1%          reject (limit 35%)
    real re-framings        (whole scene)     61.7-93.6%       reject

The framed subject in a tool-driven shot sits at 3.6-9.5% of the frame (side and
front views, zoom = max(size)*1.6 at a 60 degree field of view, worked through in
`test_the_tool_s_own_framing_lands_well_inside_the_bounds`), so the accept window
0.2%-35% brackets the designed case by more than an order of magnitude at the floor
and by ~3.7x at the ceiling. The floor is the binding constraint, not the ceiling.
"""
from __future__ import annotations

import os
import sys
import tempfile

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "tools"))
sys.path.insert(0, HERE)

import live_shot  # noqa: E402

# Real in-game frames from the 2026-12-14 session, kept outside the repo. Absent on a
# fresh clone, so every test here skips rather than inventing a substitute: a
# calibration that runs on flat colour would calibrate against nothing.
_LIVE = os.path.join(HERE, "..", "out", "live")
CLEAN_4K = os.path.join(_LIVE, "logo-clean.png")
CLEAN_4K_B = os.path.join(_LIVE, "logo-clean-other.png")

_HAVE = pytest.mark.skipif(
    not os.path.exists(CLEAN_4K),
    reason=f"real in-game frame not present at {CLEAN_4K}")

# Real pairs, every one the same scene re-framed, so every one must be refused -- but
# not all for the same reason, and the third column is which bound does the work. Two
# different bounds earn their place here: a re-framing usually moves *most* pixels
# (volume bound), while a small camera nudge against a detailed background moves few
# pixels over a wide area (extent bound). A gate with only the volume bound would pass
# timing-warm-2 vs timing-warm-3 at 6% changed.
_REFRAME_PAIRS = [
    ("logo-final.png", "logo-final-overlay-probe.png", "volume"),
    ("logo-left.png", "logo-left-overlay-probe.png", "volume"),
    ("logo-verify.png", "logo-verify-overlay-probe.png", "volume"),
    ("logo-clean.png", "logo-clean-other.png", "volume"),
    ("pair-right.png", "pair-left.png", "volume"),
    ("timing-warm.png", "timing-warm-2.png", "volume"),
    ("timing-warm-3.png", "timing-warm-5.png", "volume"),
    ("timing-warm-2.png", "timing-warm-3.png", "extent"),
]


def _paste(base_png: str, w: int, h: int, colour=(40, 90, 160)) -> str:
    """A real frame with a solid subject-sized block over the centre.

    Solid on purpose: any real subject is textured, so a flat block is the *hardest*
    case for the fill prior and the easiest for a broken one to accept. If the gate
    rejects a real-looking subject it will reject this too.
    """
    import numpy as np
    from PIL import Image

    im = Image.open(base_png).convert("RGB")
    W, H = im.size
    a = np.asarray(im).copy()
    x0, y0 = int(0.5 * W - w / 2), int(0.5 * H - h / 2)
    a[y0:y0 + h, x0:x0 + w] = colour
    p = os.path.join(tempfile.mkdtemp(), f"subject-{w}x{h}.png")
    Image.fromarray(a).save(p)
    return p


@pytest.fixture(scope="module")
def frame():
    if not os.path.exists(CLEAN_4K):
        pytest.skip(f"no real frame at {CLEAN_4K}")
    return CLEAN_4K


# --------------------------------------------------------------- the accept branch


class TestASubjectThatIsReallyThereIsAccepted:
    """The pass branch, on real pixel noise rather than a fabricated flat field.

    Without this class the gate could reject everything and every test would still
    pass -- a gate that says no to everything is as useless as one that says yes, and
    much harder to notice.
    """

    @_HAVE
    def test_a_real_sized_subject_is_accepted(self, frame):
        r = live_shot.subject_delta(frame, _paste(frame, 600, 240))
        assert r["ok"] is True, r.get("reasons")
        assert r["centroid"] is not None
        assert 0.35 <= r["centroid"][0] <= 0.65, r["centroid"]
        assert 0.40 <= r["centroid"][1] <= 0.60, r["centroid"]

    @_HAVE
    @pytest.mark.parametrize("w,h", [(204, 84), (300, 120), (900, 340), (1600, 600)])
    def test_subjects_from_the_floor_to_the_ceiling_are_accepted(self, frame, w, h):
        """A spread across the window, so one lucky size cannot carry the class."""
        r = live_shot.subject_delta(frame, _paste(frame, w, h))
        assert r["ok"] is True, (w, h, r.get("reasons"))

    @_HAVE
    def test_the_accepted_subject_is_attributed_to_the_centre(self, frame):
        """Accepting the frame is not enough: it must name where the subject is."""
        r = live_shot.subject_delta(frame, _paste(frame, 800, 300))
        assert r["ok"] is True
        cx, cy = r["centroid"]
        assert abs(cx - 0.5) < 0.10 and abs(cy - 0.5) < 0.10, r["centroid"]
        assert r["centre_band_changed"] is True


# -------------------------------------------------------------- the reject branch


class TestASubjectTooSmallToAttributeIsRejected:
    """The floor is what stops "3 changed pixels" reading as a rendered train."""

    @_HAVE
    @pytest.mark.parametrize("w,h", [(20, 8), (40, 14), (60, 20), (160, 56)])
    def test_a_speck_is_rejected(self, frame, w, h):
        r = live_shot.subject_delta(frame, _paste(frame, w, h))
        assert r["ok"] is False, (w, h, r)
        assert any("differ on only" in x for x in r["reasons"]), r["reasons"]

    @_HAVE
    def test_the_floor_sits_between_0_11_and_0_21_percent(self, frame):
        """Pin where the floor actually falls, in the units of the thing it controls.

        A 160x56 block on 4K is 0.108% of the frame and must fail; 204x84 is 0.207%
        and must pass. Those two sizes straddle the 0.2% constant, so if the constant
        moves (or the diff threshold moves underneath it) this test says so numerically
        instead of just failing somewhere inside the gate.
        """
        r_small = live_shot.subject_delta(frame, _paste(frame, 160, 56))
        r_big = live_shot.subject_delta(frame, _paste(frame, 204, 84))
        assert r_small["changed_frac"] < 0.002 < r_big["changed_frac"], (
            r_small["changed_frac"], r_big["changed_frac"])
        assert r_small["ok"] is False and r_big["ok"] is True


class TestGlobalChangesAreNeverAttributedToTheSubject:
    """A lighting or weather change moves every pixel and proves nothing about the object.

    This is the reason the gate has an upper bound at all: a presence-only check is
    *satisfied* by a frame-wide change, and would report it as a verified subject.
    """

    @_HAVE
    @pytest.mark.parametrize("w,h", [(2800, 1100), (3200, 1500), (3400, 1700)])
    def test_a_change_covering_most_of_the_frame_is_rejected(self, frame, w, h):
        r = live_shot.subject_delta(frame, _paste(frame, w, h))
        assert r["ok"] is False, (w, h, r)
        # It is refused for being too *large*, not for being invisible: the reason
        # must name the scene, or the reader is sent to look for a framing bug.
        assert any("of the frame" in x for x in r["reasons"]), r["reasons"]

    @_HAVE
    def test_a_tinted_frame_is_rejected_as_a_scene_change(self, frame):
        """A uniform brightening is the real shape of a time-of-day change."""
        import numpy as np
        from PIL import Image

        im = Image.open(frame).convert("RGB")
        lit = np.clip(np.asarray(im, dtype=np.int16) + 18, 0, 255).astype("uint8")
        p = os.path.join(tempfile.mkdtemp(), "brighter.png")
        Image.fromarray(lit).save(p)
        r = live_shot.subject_delta(frame, p)
        assert r["ok"] is False, r
        assert any("of the frame" in x or "spans" in x for x in r["reasons"]), r["reasons"]


class TestRealReframingsAreRefused:
    """Every real pair on disk is a re-framing. None of them may pass this gate.

    These are not synthetic. They are the frames from the session that produced the
    bug, which makes them the only negative controls not authored by the same person
    who wrote the thresholds.
    """

    @pytest.mark.parametrize("a,b,bound", _REFRAME_PAIRS)
    def test_a_reframed_scene_is_not_an_object(self, a, b, bound):
        pa, pb = os.path.join(_LIVE, a), os.path.join(_LIVE, b)
        if not (os.path.exists(pa) and os.path.exists(pb)):
            pytest.skip(f"real pair {a}/{b} not present")
        from PIL import Image
        if Image.open(pa).size != Image.open(pb).size:
            pytest.skip(f"{a} and {b} differ in size, not a comparable pair")
        r = live_shot.subject_delta(pa, pb)
        assert r["ok"] is False, (
            f"{a} vs {b} was attributed to a placed object at "
            f"{r['changed_frac']:.1%} of the frame changed -- two camera angles of one "
            "scene must never pass as evidence that a placed object rendered")
        # And it must be refused for the reason this pair was chosen to exercise.
        # Otherwise a pair listed as "extent" could quietly start being rejected by
        # the volume bound and the extent bound would lose its only real coverage.
        if bound == "volume":
            assert r["changed_frac"] > live_shot.SUBJECT_MAX_FRAC, (
                f"{a} vs {b} is listed as a volume-bound case but now changes only "
                f"{r['changed_frac']:.1%}; the bound is "
                f"{live_shot.SUBJECT_MAX_FRAC:.0%}")
            assert any("of the frame" in x for x in r["reasons"]), r["reasons"]
        else:
            assert r["changed_frac"] < live_shot.SUBJECT_MAX_FRAC, (
                f"{a} vs {b} is listed as an extent-bound case, but it now changes "
                f"{r['changed_frac']:.1%} -- more than the volume limit, so the volume "
                "bound is doing the work and the extent bound is untested here")
            assert r["bbox_frac"] is not None
            assert r["bbox_frac"] > live_shot.SUBJECT_MAX_BBOX_FRAC, r["bbox_frac"]
            assert any("frame's area" in x for x in r["reasons"]), r["reasons"]


# ------------------------------------------------------- is the window the right one


class TestTheWindowMatchesTheToolSOwnFraming:
    """The bounds are only defensible if the designed case lands inside them.

    `shot()` aims with `zoom = max(size) * 1.6` (front/back add the carriage length).
    At a 60 degree field of view that puts a 22 m vehicle across ~9.5% of a side view
    and ~3.6% of a front view. Both are inside 0.2%-35% with room, and the margin is
    lopsided -- ~18x above the floor, ~3.7x below the ceiling -- so the floor is the
    constraint that matters and this test fails first if someone raises it.
    """

    def test_the_tool_s_own_framing_lands_well_inside_the_bounds(self):
        import math

        L, height = 22.0, 4.0
        tan_half = math.tan(math.radians(30.0))
        aspect = 16.0 / 9.0

        # side view: zoom from max(size)*1.6
        zoom = max(L, height) * 1.6
        vis_w = 2 * zoom * tan_half
        vis_h = vis_w / aspect
        side = (L * height) / (vis_w * vis_h)

        # end view: the bridge's own fit for front/back
        zoom_end = L * 0.5 + max(3.0, height) * 2.5
        vis_w_end = 2 * zoom_end * tan_half
        vis_h_end = vis_w_end / aspect
        front = (3.0 * height) / (vis_w_end * vis_h_end)

        for name, frac in (("side", side), ("front", front)):
            assert live_shot.SUBJECT_MIN_FRAC < frac < live_shot.SUBJECT_MAX_FRAC, (
                f"the {name} view puts the subject at {frac:.2%} of the frame, "
                f"outside {live_shot.SUBJECT_MIN_FRAC:.1%}-"
                f"{live_shot.SUBJECT_MAX_FRAC:.0%}")
            assert frac > live_shot.SUBJECT_MIN_FRAC * 8, (
                f"the {name} view is only {frac / live_shot.SUBJECT_MIN_FRAC:.1f}x the "
                "presence floor: too close to the noise for a headless gate to be "
                "trusted on a compressed or low-detail frame")
        assert live_shot.SUBJECT_MAX_FRAC - side > 0.20, (
            "the ceiling must leave real room above the designed subject, or a slightly "
            f"closer camera fails as a scene change (side view is {side:.1%})")
