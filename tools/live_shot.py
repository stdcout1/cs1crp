#!/usr/bin/env python3
"""One unattended, *attributed* in-game screenshot of a ported prefab: place, frame, shoot, verify, clean up.

    python tools/live_shot.py GOMP36PH
    python tools/live_shot.py GOMP36PH --views right,left --out out/live/x.png
    python tools/live_shot.py GOMP36PH --at 200,40 --yaw 0 --json
    python tools/live_shot.py GOMP36PH --no-place --entity 63069:1   # frame what is already there
    python tools/live_shot.py GOMP36PH --diff out/live/base.png      # judged delta vs a baseline

The previous version of this tool could produce a confident, wrong picture. Three
defects, all measured on this repo, are what the current shape exists to prevent.

1. WRONG INSTANCE. `/camera {focusPrefab}` centres on the *first* entity carrying
   that prefab (`BridgeWorld.cs:807-852`, `es.FirstOrDefault(...)`). After one
   abandoned run left **83 copies of GOMP36PH** in the test city -- some parked, at
   whatever yaw they were spawned with -- "first" was no longer the copy that had
   just been placed, so both the framing and the *object's own heading* came from a
   different instance. The fix is not a better search: `/object/place` returns the
   exact `entity` + `version` + `position` + `yaw` it created, so this tool never
   asks the bridge to guess. It frames an explicit `pivot` and an explicit
   `angle` = requested yaw + the view's offset, and reads the applied camera state
   back from the reply.

2. ACCUMULATION. Copy 84 is not evidence about copy 84 if you cannot say which one
   is in frame, and nothing was removing them. This tool places exactly once, at a
   deterministic patch of open land, refuses if anything of the same prefab is
   already standing there, and removes **only the exact entity+version it created**
   on every exit path -- including failures. It never calls `/object/remove` with a
   prefab name, because that is how one bad run deletes the world it is measuring.

3. STALE PIXELS. `/screenshot` writes the PNG at end of frame, and a pre-existing
   file at the target path made "the file exists" true before the request was even
   answered. The capture now deletes any pre-existing file, records its bytes and
   sha, requires the new file's mtime to be at/after the request, decodes it, and
   checks its real dimensions against the reply. Nothing is accepted because a
   path exists.

What "the subject is in the picture" now means
----------------------------------------------
Colour statistics cannot answer it -- `tests/test_live_shot_overlay.py` documents
three colour/shape detectors that were built, measured and rejected. So the subject
gate is **causal**: capture the frame with the subject in it, remove the subject
(the exact entity), capture the *same camera* again, and diff. The only thing that
can differ between those two frames is the object this run placed, at the position
this run placed it. Then require the change to be

  * present      -- >= 0.2% of the frame; a zero diff means it was not rendered at
                    all (sunk under terrain, under water, off-screen, too small),
  * localised    -- <= 20% of pixels outside the changed bounding box changed; a
                    frame that moved or a lighting change fails here rather than
                    being attributed to the subject,
  * centred      -- the changed region's centroid is inside the central 60% box and
                    the frame's centre band contains changed pixels, which is where
                    a camera aimed at the placed position must project it.

That proves presence and placement. It does **not** prove the livery, the shape or
the articulation -- those are pixels a human has to look at, and the report says so
(`review_required`), with absolute paths.

Honest limits
-------------
* A frame of open water or sky with the subject hidden is caught (zero diff), but
  "the subject is on grass, not on track" is not: open land is deliberately off the
  rail loop so the background carries nothing of ours. Pass `--at` to shoot
  somewhere else; the identity and subject gates still apply.
* `--no-place` has no subject-absent control (it must not delete an object it did
  not create), so it reports `verdict: "framed-only"` and never "pass".
* `--allow-occluded` does not buy a pass. It buys a *frame*: the overlay gate is
  skipped, so the run reports `verdict: "framed-occluded"` and exits 5. A skipped
  gate is not a passed gate, and collapsing the two is how a modal behind a
  milestone panel becomes evidence.
* Two `/object/list` reads and one `/prefab/ecs` read are needed per run. They are
  main-thread round trips with no frame wait.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import shutil
import sys
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, HERE)

BRIDGE = os.environ.get("CS2_BRIDGE_BASE", "http://127.0.0.1:8787")
DEFAULT_OUT = os.path.join(REPO, "out", "live")

SCHEMA = "live_shot/2"

# The test city's asset GUID is pinned inside the .cok, so it is a constant
# (testcity.py install rewrites the inner .cid members; see its module docstring).
TEST_CITY_GUID = "c51c00000000000000000000000000a1"

# Exit codes are part of the contract: a caller must be able to tell "the picture
# is bad" (2) from "I refused to take it" (3) from "the plumbing broke" (4).
# 5 is "a frame came out and one gate did not run", which is neither: a CI job that
# only checks for 0 would otherwise accept a frame nobody checked for a modal.
EXIT_PASS, EXIT_ERROR, EXIT_VISUAL, EXIT_IDENTITY, EXIT_TRANSPORT = 0, 1, 2, 3, 4
EXIT_UNVERIFIED = 5

# Views the bridge understands, in its own offsets from "looking at the object's
# front", plus the pitch it uses. Kept as a table here (not by calling
# focusPrefab) so framing is computed from the heading we asked for.
# BridgeWorld.cs:867-880 is the source of these numbers; `test_framing_matches_the
# _bridge_table` pins them.
VIEW_OFFSETS = {
    "front": (180.0, 10.0),
    "back": (0.0, 10.0),
    "left": (90.0, 10.0),
    "right": (270.0, 10.0),
    "top": (180.0, 85.0),
    "three-quarter": (135.0, 25.0),
}
VIEWS = tuple(VIEW_OFFSETS)

# The opposite flank, used as the overlay probe when only one view was asked for.
PROBE_VIEW = {"right": "left", "left": "right", "three-quarter": "left",
              "front": "back", "back": "front", "top": "top"}

# Overlay detection is differential (two views, look for a static rectangle).
# Set to False to save one screenshot round trip; the cost is that a modal over
# the subject is then reported as a pass.
DETECT_OVERLAY = True

# Deterministic open land, in world metres: 100 m due south of the ring's station.
# The test city builds a rail loop centred on (200, 200) with a 60 m radius and a
# terminus station at (200, 140); the depot the consist system places is at
# (294, 200). This point is clear of all three, so the centre of the frame holds
# nothing but the subject and terrain -- which is what makes the subject-absent
# control frame mean something. Pinned by
# `tests/test_live_shot_capture.py::test_the_open_land_is_clear_of_the_city`.
OPEN_LAND = (200.0, 40.0)
DEFAULT_YAW = 0.0

# Any instance of the same prefab this close to the target makes the spot
# ambiguous: two objects occupy the same pixels and the control diff measures the
# pair, not the one we placed. Refuse rather than report a smaller number.
CLEAR_RADIUS = 15.0
# Further away than that is only a warning: the causal diff still attributes the
# change, but the reviewer should know a neighbour is in frame.
NEIGHBOUR_WARN_M = 60.0

# Subject gate thresholds. Documented above, pinned by negative-control tests.
#
# A lower bound alone is not enough: a lighting change, a camera nudge or a weather
# transition moves 100% of the pixels, and that satisfies "more than 0.2% changed"
# perfectly well while proving nothing about the object. So the gate is a *size and
# shape* prior about what an object in the frame can look like, on top of presence:
#
#   MIN_FRAC     the change must be big enough to be an object rather than noise
#   MAX_FRAC     ... and small enough that it is not the whole scene moving
#   MAX_BBOX     ... and its bounding box cannot be most of the frame (a global
#                    change has a full-frame bbox even when it is smooth)
#   MIN_FILL     ... and it must be solid within that box, not scattered dither
#
# These are priors, not proofs; the honest reading is in `claims`, and a human still
# looks at the picture. They are all pinned with negative controls in
# tests/test_live_shot.py::TestTheSubjectGateIsCausal.
SUBJECT_MIN_FRAC = 0.002
SUBJECT_MAX_FRAC = 0.35
SUBJECT_MAX_BBOX_FRAC = 0.50
SUBJECT_MIN_FILL = 0.25
SUBJECT_MAX_OUTSIDE_FRAC = 0.20
SUBJECT_CENTRE = (0.35, 0.65, 0.40, 0.60)      # row0, row1, col0, col1
SUBJECT_BAND = (0.20, 0.80, 0.20, 0.80)        # centroid must land in here


# --------------------------------------------------------------------- refusals


class Refusal(SystemExit):
    """A deliberate refuse-to-operate. `exit_code` says which kind.

    Subclasses SystemExit so an uncaught refusal prints its message and leaves a
    non-zero status instead of a traceback -- and so the historic
    `pytest.raises(SystemExit)` contract in the guard tests still holds.
    """

    def __init__(self, message: str, code: int = EXIT_IDENTITY):
        super().__init__(message)
        self.message = message
        self.exit_code = int(code)
        # `SystemExit.code` is what the interpreter exits with. An int keeps the exit
        # contract (2 = bad picture, 3 = refused, 4 = plumbing) instead of collapsing
        # to a bare 1 with the message on stderr; `main()` prints the message itself.
        self.code = int(code)

    def __str__(self) -> str:                              # pragma: no cover - trivial
        return self.message


class Transport(Exception):
    """The bridge, the engine or the file system did not do what was asked."""


# ------------------------------------------------------------------------ http


def post(route: str, payload: dict, timeout: float = 120.0) -> dict:
    req = urllib.request.Request(BRIDGE + route, data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        return {"ok": False, "error": f"HTTP {e.code}: {e.read().decode()[:400]}"}
    except Exception as e:                                  # connection refused etc.
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}


def alive(timeout: float = 3.0) -> bool:
    try:
        return bool(post("/health", {}, timeout).get("data", {}).get("ok"))
    except Exception:
        return False


def _post_ok(route: str, payload: dict, timeout: float = 120.0) -> dict:
    """POST and insist on `ok`, turning a refusal into a Transport."""
    env = post(route, payload, timeout)
    if not env.get("ok"):
        raise Transport(f"{route}: {env.get('error') or 'refused without a reason'}")
    return env


# ------------------------------------------------------------------ city guard


def loaded_city() -> dict:
    """Which save is loaded right now, as the identity `shot()` gates on.

    This does **not** re-parse SceneFlow.log. `testcity.status()` already owns that
    parser and its rules (only the current session's lines are read; the asset line
    may precede the load marker; a malformed marker makes the phase `unknown`; the
    GUID must be the `(Kind:<guid>` field, not merely a substring). A second copy
    here is how the two drift -- and the copy that lived here was the weak one: it
    accepted `TEST_CITY_GUID in asset`, so any save name or path that happened to
    contain those 32 characters counted as the test city.

    Returns `is_test_city` tri-state, plus the load the session actually performed,
    because "a city is loaded" and "the pinned save was loaded" are different
    claims: a map autoloaded as a new game is `in-city` with no save load at all.

    Also carries the *session* that loaded it (`session`, `log_offset`) and how many
    loads that session has performed (`loads`). Identity alone cannot tell a reload
    of the same GUID from the load this run started in: the asset string is
    identical, and the entity ids in flight are not.
    """
    import testcity

    try:
        st = testcity.status()
    except Exception as e:                                  # env not loaded etc.
        return {"asset": None, "is_test_city": None, "phase": None,
                "mode": None, "purpose": None, "loads": None,
                "session": None, "log_offset": None,
                "error": f"{type(e).__name__}: {e}"}
    load = st.get("last_load") or {}
    info = {
        "asset": st.get("asset"),
        "asset_kind": st.get("asset_kind"),
        "asset_guid": st.get("asset_guid"),
        "is_test_city": st.get("is_test_city"),
        "phase": st.get("phase"),
        "last_load": st.get("last_load"),
        # The load that produced the identity, and the session that performed it.
        # `loads` is what makes a second load of the same save visible.
        "mode": load.get("mode"),
        "purpose": load.get("purpose"),
        "loads": st.get("loads"),
        "session": st.get("session"),
        "log_offset": st.get("log_offset"),
        "foreign_session": None,
    }
    try:
        foreign = testcity._foreign_session()
    except Exception as exc:
        # A lock we could not read is not evidence of exclusive access.
        foreign = {"lane": f"unknown ({type(exc).__name__})"}
    if foreign:
        info["foreign_session"] = {"lane": foreign.get("lane"),
                                   "since": foreign.get("since")}
    return info


def require_test_city() -> dict:
    """Refuse unless the loaded save is provably the pinned test city, and only it.

    There is deliberately **no override**. Placing an object in a loaded city
    writes it into that city's in-memory world, and the game autosaves every 60 s
    while a city is open -- so "just this once, in someone else's save" is a write
    to that save. The previous version skipped this check whenever `--boot` was
    passed, which also skipped it when the city was *already loaded*: `--boot` with
    the operator's city open returned "already-in-city" and shot it.

    Five separate checks, because the interesting failures are the ones where most
    pass and one does not:

    * the phase is `in-city` -- nothing can be placed into a menu or a load;
    * the newest load in this session is `purpose == LoadGame` -- a city reached by
      `NewGame`/`NewMap` never read the pinned save;
    * the identity is exactly `SaveGameMetadata:<pinned GUID>`, matched on the
      parsed field (`testcity.asset_identity`), not on a substring;
    * no other lane's session owns the game lock -- two lanes placing into one
      world makes every report ambiguous;
    * and `is_test_city` is True, not None: an unknown city is a refusal.
    """
    info = loaded_city()
    phase = info.get("phase")
    if info.get("is_test_city") is False:
        raise Refusal(
            "refusing: the loaded city is not the test city.\n"
            f"  loaded: {info.get('asset')}\n"
            f"  pinned: {TEST_CITY_GUID}\n"
            "  There is no override: anything placed here lands in this city, and the\n"
            "  game autosaves it. Quit the game, then `python tools/testcity.py boot --wait`.")
    if phase != "in-city" and info.get("is_test_city") is True:
        raise Refusal(
            f"refusing: the game is not in a city (phase={phase!r}). A prefab can only be\n"
            "  placed into a loaded world; boot the test city with\n"
            "  `python tools/testcity.py boot --wait`.")
    if info.get("is_test_city") is not True:
        raise Refusal(
            "refusing: cannot confirm which city is loaded, so this run could be shooting\n"
            f"  someone else's save. asset={info.get('asset')!r} "
            f"phase={phase!r} error={info.get('error')!r}\n"
            "  Boot the test city with `python tools/testcity.py boot --wait` and re-run.")
    # The identity is matched on the parsed field. A stubbed `loaded_city()` that only
    # supplies `asset` (the shape every test and the old in-tool parser used) is
    # parsed here with testcity's own function, so the exact check applies to it too
    # rather than being skipped for want of a field.
    kind, guid = info.get("asset_kind"), info.get("asset_guid")
    if kind is None or guid is None:
        import testcity

        kind, guid = testcity.asset_identity(info.get("asset"))
    # Which load produced this world, and in which session. Both are required: a
    # harness that supplies only `asset` is asking to be trusted about the *reason*
    # the city is loaded, and "cannot tell" is a refusal everywhere else in this tool.
    # The older tolerance ("no `last_load` key means an old caller, check the
    # identity only") was the hole the parent review named: it let the one claim that
    # separates "the pinned save was loaded" from "a map was autoloaded as a new game"
    # be omitted by the caller.
    load = info.get("last_load") or {}
    mode = info.get("mode", load.get("mode"))
    purpose = info.get("purpose", load.get("purpose"))
    if mode != "Game" or purpose != "LoadGame":
        raise Refusal(
            "refusing: the city was not reached by loading a save in game mode "
            f"(mode={mode!r} purpose={purpose!r}, wanted 'Game'/'LoadGame').\n"
            "  A map autoloaded as a new game reports `in-city` too, and it is not the\n"
            "  pinned save. Boot with `python tools/testcity.py boot --wait`.")
    loads = info.get("loads")
    if not isinstance(loads, int) or isinstance(loads, bool) or loads < 1:
        raise Refusal(
            "refusing: cannot tell which load produced the loaded city "
            f"(loads={loads!r}).\n"
            "  Without a load count, a reload of this same save is indistinguishable from\n"
            "  the load this run started in, and the entity ids in flight are not the same.")
    if not info.get("session") or info.get("log_offset") is None:
        raise Refusal(
            "refusing: cannot name the log session the loaded city came from "
            f"(session={info.get('session')!r}, log_offset={info.get('log_offset')!r}).\n"
            "  Identity without a session cannot tell 'this session loaded the pinned save'\n"
            "  from 'an earlier session did and this one merely inherited the log'.")
    if (kind, guid) != ("SaveGameMetadata", TEST_CITY_GUID):
        raise Refusal(
            "refusing: the loaded asset is not the pinned save identity.\n"
            f"  parsed: ({kind}:{guid})\n"
            f"  wanted: (SaveGameMetadata:{TEST_CITY_GUID})\n"
            "  A save name or path that merely contains the GUID is not the test city.")
    foreign = info.get("foreign_session")
    if foreign:
        raise Refusal(
            "refusing: another lane's session is driving this game "
            f"(lane {foreign.get('lane')!r} since {foreign.get('since')}).\n"
            "  Two lanes placing into one world make every report ambiguous. Wait for\n"
            "  that lane, or `python tools/gamelock.py status` to see who holds it.")
    # The parsed identity, now that it has been accepted, so the caller (and the
    # report) reads the exact field the gate checked rather than re-parsing.
    info["asset_kind"], info["asset_guid"] = kind, guid
    return info


#: The fields a fingerprint compares. `mode`/`purpose`/`loads`/`session` are what
#: make a *reload of the same save* visible; asset GUID alone does not.
FINGERPRINT_FIELDS = ("asset_kind", "asset_guid", "phase", "mode", "purpose",
                      "loads", "session", "log_offset", "foreign_lane")


def fingerprint(info: dict | None = None) -> dict:
    """A cheap, comparable statement of "which world is loaded, which load put it
    there, in which session, and as whom".

    Recorded before placement and re-read before any cleanup, because cleanup is the
    one write that must never land in a world this run did not place into. A mode
    switch, a different save, a *reload of the same save*, or a foreign session all
    change this, and a changed fingerprint makes the run refuse to remove anything
    rather than delete an entity id that now belongs to someone else's world.

    `info` is the dict `require_test_city()` validated: the seed must be the read that
    was actually checked, not a fresh unvalidated one taken milliseconds later. When
    it is omitted (the re-reads before cleanup) this reads the world again -- and a
    read that cannot name the load or the session is drift, see `world_drift`.
    """
    info = loaded_city() if info is None else info
    kind, guid = info.get("asset_kind"), info.get("asset_guid")
    if kind is None or guid is None:
        import testcity

        kind, guid = testcity.asset_identity(info.get("asset"))
    load = info.get("last_load") or {}
    return {
        "asset_kind": kind,
        "asset_guid": guid,
        "phase": info.get("phase"),
        "mode": info.get("mode", load.get("mode")),
        "purpose": info.get("purpose", load.get("purpose")),
        "loads": info.get("loads"),
        "session": info.get("session"),
        "log_offset": info.get("log_offset"),
        "foreign_lane": (info.get("foreign_session") or {}).get("lane"),
    }


def world_drift(before: dict | None) -> list:
    """What changed between `before` and now, as `field: was -> now` strings.

    An empty list means "the same world, as the same lane". Anything else -- a mode
    switch, a different save, a reload, a second lane taking the lock mid-run -- makes
    every entity id this run holds a guess about someone else's world, so the caller
    must not write with them.

    A fingerprint that cannot be read at all is drift, not sameness: the cost of
    refusing a cleanup is a stray object someone removes by hand, and the cost of
    deleting a stranger's entity is their city.
    """
    if not before:
        return ["no fingerprint was recorded before placement"]
    try:
        now = fingerprint()
    except Exception as e:                                  # noqa: BLE001
        return [f"the world identity could not be re-read ({type(e).__name__}: {e})"]
    # A re-read that cannot say which load and which session it saw is not evidence
    # that the world is the same one -- it is the absence of evidence, and the write
    # it would authorise deletes by entity id.
    missing = [f for f in ("mode", "purpose", "loads", "session") if now.get(f) in (None, "")]
    if missing:
        return [f"the world could not be identified on re-read ({', '.join(missing)} "
                "unreadable)"]
    return [f"{k}: {before.get(k)!r} -> {now.get(k)!r}"
            for k in FINGERPRINT_FIELDS
            if k in before and before.get(k) != now.get(k)]


# ------------------------------------------------------------------- png utils


def _sha12(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()[:12]


def png_info(path: str) -> dict:
    """Size and a content hash of a PNG, refusing a truncated encode."""
    from PIL import Image

    with Image.open(path) as im:
        im.verify()                                        # CRC check; raises if truncated
    with Image.open(path) as im:
        w, h = im.size
    return {"width": int(w), "height": int(h), "bytes": os.path.getsize(path),
            "sha256_12": _sha12(path)}


def _rgb(path: str):
    import numpy as np
    from PIL import Image

    return np.asarray(Image.open(path).convert("RGB"), dtype=np.int16)


def _largest_true_rect(grid) -> tuple:
    """Largest all-True axis-aligned rectangle in a boolean grid: (area, r0, r1, c0, c1)."""
    import numpy as np
    rows, cols = grid.shape
    heights = np.zeros(cols, dtype=np.int32)
    best = (0, 0, 0, 0, 0)
    for r in range(rows):
        heights = (heights + 1) * grid[r]
        stack = []
        for c in range(cols + 1):
            h = heights[c] if c < cols else 0
            start = c
            while stack and stack[-1][1] >= h:
                s0, sh = stack.pop()
                area = sh * (c - s0)
                if area > best[0]:
                    best = (int(area), r - sh + 1, r, s0, c - 1)
                start = s0
            stack.append((start, h))
    return best


def static_overlay(png_a: str, png_b: str) -> dict:
    """Find a STATIC rectangle covering the centre of two frames of the same scene.

    Why this is a differential and not a colour test
    -----------------------------------------------
    The failure this catches: `shot()` returned `ok: true`, `spawned: 1`, 871 KB,
    1920x1080, mean RGB (68, 76, 50), 65,691 unique colours -- and the subject was
    completely hidden behind the "MILESTONE 1 UNLOCKED / TINY VILLAGE" modal.

    Three colour/shape heuristics were tried and rejected, each measured:

      * "large dark-navy centred block" flagged a plausible night sky, whose upper
        gradient is navy, uniform and centred -- a false positive that would have
        blocked a legitimate shot.
      * "flat uniform cells" (std < 1.0) was TRUE for 100% of a smooth night sky
        and for 13% of the modal frame -- it separates sky from panel, not panel
        from world.
      * "one dominant quantised colour forming a big rectangle" found the modal's
        body colour covering 6.5% of the frame in a 1882x790 bbox at only 9% fill:
        the panel has gradients, an illustration and text on it, so it is not flat.

    What is actually invariant: **a UI panel does not move when the camera does.**
    So take two shots of the same scene from different angles and look for a large
    rectangle of pixels that are bit-identical between them AND centred in frame.
    Nothing in the rendered world is identical across a camera move; the overlay is.

    Measured on this machine (1920x1080, 32x32 px cells, tolerance 6/255):

      modal present, right vs left flank        7.3% rect, centre (0.67, 0.49) -> True
      no overlay, original vs re-framed copy    1.5% rect, centre (0.09, 0.09) -> False
      no camera move, identical frames        100.0% rect, centre (0.48, 0.49) -> True

    The last case is reported separately as `camera_moved: false`: it is a real
    defect (the frame did not change, so the "different view" was not different)
    but not an overlay, and the caller should see the distinction.
    """
    out: dict = {"overlay": False, "frac": 0.0, "centre": None, "rect_px": None,
                 "camera_moved": True}
    try:
        from PIL import Image
        import numpy as np
    except Exception as e:                                    # pragma: no cover
        out["error"] = f"{type(e).__name__}: {e}"
        return out
    a = np.asarray(Image.open(png_a).convert("RGB"), dtype=np.int16)
    b = np.asarray(Image.open(png_b).convert("RGB"), dtype=np.int16)
    if a.shape != b.shape:
        out["error"] = f"size mismatch {a.shape} vs {b.shape}"
        return out
    h, w, _ = a.shape
    still = np.abs(a - b).max(axis=2) < 6
    cell = max(8, min(32, w // 60))
    hh, ww = h // cell * cell, w // cell * cell
    blocks = still[:hh, :ww].reshape(hh // cell, cell, ww // cell, cell).mean(axis=(1, 3))
    grid = blocks > 0.98
    area, r0, r1, c0, c1 = _largest_true_rect(grid)
    gy, gx = grid.shape
    frac = area / float(grid.size) if grid.size else 0.0
    cy = (r0 + r1) / 2.0 / gy
    cx = (c0 + c1) / 2.0 / gx
    out["frac"] = round(float(frac), 4)
    out["centre"] = (round(float(cy), 3), round(float(cx), 3))
    out["rect_px"] = (int((c1 - c0 + 1) * cell), int((r1 - r0 + 1) * cell))
    if frac > 0.95:
        # Every pixel identical: the camera did not move, so this pair proves nothing.
        out["camera_moved"] = False
        return out
    out["overlay"] = bool(frac > 0.05 and 0.25 < cy < 0.75 and 0.25 < cx < 0.75)
    return out


def subject_delta(png_with: str, png_without: str, thr: int = 8) -> dict:
    """Diff a frame that has the subject against the same camera without it.

    This is the subject gate, and it is deliberately not a colour/variance test:
    the same two frames differ by exactly the object that was placed between them,
    so the question "is the thing in the picture" becomes "did removing it change
    the pixels, and where". A colour count cannot answer that -- a modal, a lake or
    a night sky all produce confident, well-exposed, wrong answers.

    Returns the measurements the verdict is made from, plus `ok`.
    """
    out: dict = {"ok": False, "thr": int(thr), "changed_frac": 0.0, "centroid": None,
                 "bbox": None, "bbox_frac": None, "fill": None,
                 "outside_changed_frac": None, "centre_band_changed": False}
    try:
        import numpy as np
    except Exception as e:                                    # pragma: no cover
        out["error"] = f"{type(e).__name__}: {e}"
        return out
    a = _rgb(png_with)
    b = _rgb(png_without)
    if a.shape != b.shape:
        out["error"] = f"size mismatch {a.shape} vs {b.shape}; the camera moved between frames"
        return out
    d = np.abs(a - b).max(axis=2)
    changed = d > thr
    h, w = changed.shape
    frac = float(changed.mean())
    out["changed_frac"] = round(frac, 5)
    out["max_delta"] = int(d.max()) if d.size else 0
    if changed.any():
        ys, xs = np.nonzero(changed)
        r0, r1, c0, c1 = int(ys.min()), int(ys.max()), int(xs.min()), int(xs.max())
        out["centroid"] = (round(float(ys.mean() / h), 3), round(float(xs.mean() / w), 3))
        out["bbox"] = {"x": c0, "y": r0, "w": int(c1 - c0 + 1), "h": int(r1 - r0 + 1)}
        out["fill"] = round(float(changed[r0:r1 + 1, c0:c1 + 1].mean()), 3)
        out["bbox_frac"] = round(float((r1 - r0 + 1) * (c1 - c0 + 1)) / float(h * w), 4)
        outside = changed.copy()
        outside[r0:r1 + 1, c0:c1 + 1] = False
        out["outside_changed_frac"] = round(float(outside.mean()), 5)
        band = tuple(int(round(v * (h if i < 2 else w))) for i, v in enumerate(SUBJECT_CENTRE))
        out["centre_band_changed"] = bool(changed[band[0]:band[1], band[2]:band[3]].any())
    else:
        out["outside_changed_frac"] = 0.0

    cy, cx = out["centroid"] or (0.5, 0.5)
    reasons = []
    if frac < SUBJECT_MIN_FRAC:
        reasons.append(
            f"the two frames differ on only {frac * 100:.3f}% of pixels (need "
            f">= {SUBJECT_MIN_FRAC * 100:.1f}%): nothing was rendered where the object was "
            "placed. Likely causes: it is under the terrain or the water surface, it is "
            "outside the frame, or the placement did not land where /object/place said")
    if frac > SUBJECT_MAX_FRAC:
        reasons.append(
            f"removing the object changed {frac * 100:.1f}% of the frame (limit "
            f"{SUBJECT_MAX_FRAC * 100:.0f}%), which is far more than an object occupies: the "
            "whole scene changed between the two frames (lighting, weather, time of day, or "
            "the camera moved), so the diff cannot be attributed to the placed object")
    if (out["bbox_frac"] or 0.0) > SUBJECT_MAX_BBOX_FRAC:
        reasons.append(
            f"the changed pixels span {out['bbox_frac'] * 100:.0f}% of the frame's area "
            f"(limit {SUBJECT_MAX_BBOX_FRAC * 100:.0f}%): a global change has a full-frame "
            "bounding box even when it is smooth, so this is a scene change, not an object")
    if out["fill"] is not None and out["fill"] < SUBJECT_MIN_FILL:
        reasons.append(
            f"only {out['fill'] * 100:.0f}% of the changed bounding box actually changed "
            f"(need >= {SUBJECT_MIN_FILL * 100:.0f}%): the difference is scattered rather "
            "than a solid object, which is what render noise or dithering looks like")
    if out["outside_changed_frac"] > SUBJECT_MAX_OUTSIDE_FRAC:
        reasons.append(
            f"{out['outside_changed_frac'] * 100:.1f}% of the pixels OUTSIDE the changed "
            "bounding box changed, so more than the subject moved between the two frames "
            "(camera drift, a lighting or weather change, or an animating scene). The diff "
            "cannot be attributed to the placed object")
    if not (SUBJECT_BAND[0] <= cy <= SUBJECT_BAND[1]
            and SUBJECT_BAND[2] <= cx <= SUBJECT_BAND[3]):
        reasons.append(
            f"the changed pixels are centred at (row {cy:.2f}, col {cx:.2f}) of the frame, "
            "not near the middle: the camera is not aimed at the object the placement "
            "reported")
    if not out["centre_band_changed"]:
        reasons.append("no changed pixel falls in the centre band of the frame")
    out["ok"] = not reasons
    if reasons:
        out["reasons"] = reasons
    return out


# ------------------------------------------------------------------- framing


def normalize_deg(d: float) -> float:
    """Degrees into (-180, 180], the range atan2 returns and the camera uses."""
    d = math.fmod(float(d) + 180.0, 360.0)
    if d <= 0:
        d += 360.0
    return d - 180.0


def view_angle(yaw_deg: float, view: str) -> tuple:
    """(camera yaw, pitch) for `view`, given the object's own heading in degrees."""
    if view not in VIEW_OFFSETS:
        raise Refusal(f"unknown view '{view}' (choose from {', '.join(VIEWS)})", EXIT_ERROR)
    dx, pitch = VIEW_OFFSETS[view]
    return (normalize_deg(yaw_deg + dx), pitch)


def fit_zoom(size, view: str, zoom: float | None = None) -> tuple:
    """(zoom, source) for `view`. Mirrors the bridge's own fit so framing matches.

    `BridgeWorld.cs:840-849`: side views see the long axis and use
    `max(size) * 1.6`; end views use `size.z * 0.5 + max(size.x, size.y) * 2.5`;
    both floor at 12 m.
    """
    if zoom:
        return float(zoom), "explicit"
    if not size:
        # No bounds means no defensible fit. 60 m is the repo's historic default and
        # is wide enough for a 25-90 m vehicle; the report says the fit is unverified.
        return 60.0, "fallback"
    sx, sy, sz = size
    if view in ("front", "back"):
        z = sz * 0.5 + max(sx, sy) * 2.5
    else:
        z = max(sx, sy, sz) * 1.6
    return max(12.0, float(z)), "bounds"


# -------------------------------------------------------------------- world


def object_rows(prefab: str, limit: int = 4000) -> list:
    """`/object/list` for one prefab, normalised to plain floats."""
    env = _post_ok("/object/list", {"prefab": prefab, "limit": limit})
    rows = []
    for o in (env.get("data") or {}).get("objects") or []:
        p = o.get("position") or {}
        rows.append({"entity": o.get("entity"), "version": o.get("version"),
                     "prefab": o.get("prefab"),
                     "x": float(p.get("x", 0.0)), "y": float(p.get("y", 0.0)),
                     "z": float(p.get("z", 0.0))})
    return rows


def prefab_bounds(prefab: str) -> dict:
    """Object geometry of the prefab: {'size':(x,y,z), 'lift':y, 'source':...}.

    Read once per run from `/prefab/ecs` (ObjectGeometryData). This is prefab data,
    not instance data, so it is safe to use for framing the instance we placed.
    """
    out = {"size": None, "lift": 0.0, "source": "unavailable"}
    env = post("/prefab/ecs", {"prefab": prefab, "components": ["ObjectGeometryData"]})
    data = env.get("data") or {}
    comp = ((data.get("components") or {}).get("ObjectGeometryData")) or {}
    bounds = comp.get("m_Bounds") or {}
    mn, mx = bounds.get("min") or {}, bounds.get("max") or {}
    try:
        size = (float(mx["x"]) - float(mn["x"]),
                float(mx["y"]) - float(mn["y"]),
                float(mx["z"]) - float(mn["z"]))
        lift = (float(mn["y"]) + float(mx["y"])) * 0.5
        if all(math.isfinite(v) and -1.0 < v < 4000.0 for v in size) and max(size) > 0.05:
            out.update(size=size, lift=float(lift), source="prefab/ecs")
    except Exception:
        pass
    return out


# ------------------------------------------------------------------ capture


def _wait_for_file(path: str, timeout: float = 30.0) -> float:
    """Poll for a screenshot the game writes at end of frame. Returns seconds waited."""
    t0 = time.time()
    while time.time() - t0 < timeout:
        if os.path.exists(path) and os.path.getsize(path) > 0:
            # Let the writer finish: size can be non-zero mid-write.
            s = os.path.getsize(path)
            time.sleep(0.15)
            if os.path.getsize(path) == s:
                return time.time() - t0
        time.sleep(0.1)
    raise TimeoutError(f"screenshot never appeared: {path}")


def capture(path: str, super_size: int = 1, timeout: float = 30.0) -> dict:
    """Take one screenshot into `path` and prove it is this run's frame.

    Freshness is not a detail. `/screenshot` starts a capture that lands at the end
    of the frame, and the old code accepted "the file exists" -- which was already
    true if a previous run had written that path. So: record what was there, delete
    it, require the new file's mtime to be at/after the request, decode it (a
    half-written PNG fails the CRC), and compare its real size to the reply.
    """
    pre = {"existed": os.path.exists(path)}
    if pre["existed"]:
        try:
            pre.update(png_info(path))
        except Exception as e:                             # not a decodable PNG: still stale
            pre["undecodable"] = f"{type(e).__name__}: {e}"
        os.remove(path)
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    t0 = time.time()
    env = _post_ok("/screenshot", {"path": os.path.abspath(path).replace("\\", "/"),
                                   "superSize": super_size}, timeout=timeout)
    try:
        waited = _wait_for_file(path, timeout)
    except TimeoutError as e:
        raise Transport(f"{e}. A file that was already at that path "
                        f"({'existed' if pre['existed'] else 'absent'}) is NOT accepted as this "
                        "run's frame; check that the game is in a city and not paused mid-load")
    if os.path.getmtime(path) < t0 - 2.0:
        raise Transport("the screenshot's mtime predates the request: refusing a stale frame")
    try:
        info = png_info(path)
    except Exception as e:
        raise Transport(f"the screenshot did not decode ({type(e).__name__}: {e}); "
                        "a truncated PNG is not a frame")
    data = env.get("data") or {}
    if data.get("width") and (info["width"], info["height"]) != (int(data["width"]),
                                                                int(data["height"])):
        raise Transport(f"screenshot is {info['width']}x{info['height']} but the bridge "
                        f"reported {data.get('width')}x{data.get('height')}")
    return {"path": path, "waited": round(waited, 2), "pre_existing": pre, **info,
            "mtime": os.path.getmtime(path)}


# --------------------------------------------------------------------- camera


def _set_camera(pivot: dict, angle: tuple, zoom: float) -> dict:
    """Aim the camera explicitly and verify the bridge applied those numbers.

    No `focusPrefab`: that route centres on whichever instance the query happens to
    return first (`BridgeWorld.cs:827`), which after a botched run is a parked copy
    at a different yaw. An absolute pivot + absolute angle has one meaning.
    """
    env = _post_ok("/camera", {"pivot": {"x": pivot["x"], "y": pivot["y"], "z": pivot["z"]},
                               "angle": {"x": angle[0], "y": angle[1]},
                               "zoom": zoom})
    d = env.get("data") or {}
    got = d.get("angle") or {}
    if got:
        off = normalize_deg(float(got.get("x", 0.0)) - angle[0])
        if abs(off) > 0.01:
            raise Transport(f"/camera applied yaw {got.get('x')} but {angle[0]} was asked for "
                            f"(off by {off:.3f} deg): framing would not be the view requested")
    if d.get("zoom") is not None and abs(float(d["zoom"]) - zoom) > 0.01:
        raise Transport(f"/camera applied zoom {d['zoom']} but {zoom} was asked for")
    return {"requested": {"pivot": pivot, "angle": list(angle), "zoom": zoom},
            "applied": {"pivot": d.get("pivot"), "angle": got or None, "zoom": d.get("zoom")}}


def _same_camera(a: dict, b: dict, tol_deg: float = 0.01) -> bool:
    try:
        if abs(normalize_deg(float(a["angle"][0]) - float(b["angle"][0]))) > tol_deg:
            return False
        if abs(float(a["angle"][1]) - float(b["angle"][1])) > tol_deg:
            return False
        if abs(float(a["zoom"]) - float(b["zoom"])) > 0.01:
            return False
        return (abs(a["pivot"]["x"] - b["pivot"]["x"]) < 0.01
                and abs(a["pivot"]["z"] - b["pivot"]["z"]) < 0.01)
    except Exception:
        return False


# ----------------------------------------------------------------------- shot


def _default_out(prefab: str, view: str) -> str:
    return os.path.join(DEFAULT_OUT, f"{prefab}-{view}.png")


def shot(prefab: str, out: str = None, view: str = "right", boot: bool = False,
         baseline: str = None, max_diff: float = 0.5, place: bool = True,
         super_size: int = 1, name_note: str = None,
         allow_occluded: bool = False, views=None, at=None, yaw: float = None,
         zoom: float = None, entity: int = None, version: int = None,
         timeout: float = 30.0, camera_angle: tuple[float, float] = None) -> dict:
    """Place `prefab` once, frame it from known geometry, shoot, verify, clean up.

    Returns a report dict. `verdict` is the thing to read:

      pass          every gate passed; pixels are attributable to this run's entity
      framed-occluded  the frame and the subject are proven, but the overlay gate was
                    skipped (`--allow-occluded` or DETECT_OVERLAY off), so an occluding
                    panel was not ruled out. Never a pass
      framed-only   a frame was produced but the subject gate could not run
                    (`--no-place`), so it is not visual acceptance
      failed        a gate failed; `steps`/`subject`/`overlay` say which
      refused       the run declined to touch the world; `error` says why

    `ok` keeps its old meaning -- "a usable frame came out" -- and is true for
    `pass` and `framed-only`; it is also true for `framed-occluded`, because a
    frame really did come out. `ok` is therefore NOT a verification claim: a caller
    that gates on evidence reads `verdict == "pass"` or, better, the exit code,
    because `ok` and `exit_code == 0` disagree exactly where the difference matters.
    """
    overlay_checked = False
    views = list(views) if views else ([view] if view else ["right"])
    for v in views:
        if v not in VIEW_OFFSETS:
            raise Refusal(f"unknown view '{v}' (choose from {', '.join(VIEWS)})", EXIT_ERROR)
    if camera_angle is not None:
        # testcity.shot specifies an absolute camera angle. Only the subject
        # uses it; the overlay probe still needs a genuinely different yaw.
        views = ["custom"]
    out = os.path.abspath(out or _default_out(prefab, views[0]))
    stem = os.path.splitext(out)[0]
    rep = {
        "schema": SCHEMA, "ok": False, "verdict": "failed", "exit_code": EXIT_ERROR,
        "prefab": prefab, "views": views, "out": out, "out_updated": False,
        "opens": {"bridge": BRIDGE}, "steps": {}, "seconds": {}, "warnings": [],
        "review_required": True,
        "review_note": ("the gates prove the placed entity is rendered where it was placed; "
                        "livery, silhouette and articulation need a human"),
    }
    state: dict = {"identity": None}

    def step(label, fn):
        t = time.time()
        try:
            r = fn()
            rep["steps"][label] = {"ok": True, **(r or {})}
            return r
        except (Refusal, Transport) as e:
            rep["steps"][label] = {"ok": False, "error": str(e)}
            raise
        except Exception as e:
            rep["steps"][label] = {"ok": False, "error": f"{type(e).__name__}: {e}"}
            raise
        finally:
            rep["seconds"][label] = round(time.time() - t, 2)

    try:
        # --- boot + gate ----------------------------------------------------
        if boot:
            import testcity

            def _boot():
                st = testcity.status()
                rep["steps"].setdefault("status_before", {"ok": True, "phase": st.get("phase")})
                if st.get("process") and st.get("phase") == "in-city":
                    # NOT a shortcut past the city check: require_test_city below
                    # runs either way, which is the bug this used to have.
                    return {"phase": "already-in-city"}
                return testcity.boot(wait=True) or {"phase": testcity.status().get("phase")}
            step("boot", _boot)

        if not alive():
            raise Transport(f"bridge not answering at {BRIDGE}; is the game in a city?")
        city = require_test_city()          # no override, and it runs with --boot too
        rep["city"] = {k: city.get(k) for k in ("asset", "phase", "is_test_city")}
        rep["city"]["pinned"] = TEST_CITY_GUID
        # The parsed identity and the load that produced it, so a report can be
        # checked without re-deriving either from the asset string.
        rep["city"]["asset_kind"], rep["city"]["asset_guid"] = city.get("asset_kind"), city.get("asset_guid")
        rep["city"]["load"] = city.get("last_load")
        rep["steps"]["gate"] = {"ok": True, "phase": city.get("phase")}
        # The fingerprint of the world this run is about to write into. Re-read before
        # every removal, because removing an entity id in a *different* world deletes
        # whatever holds that id there -- and the per-run cleanup is the only thing
        # here that deletes.
        rep["world_fingerprint"] = fingerprint(city)
        state["fingerprint"] = rep["world_fingerprint"]

        rows = object_rows(prefab)
        rep["world"] = {"instances_before": len(rows)}
        if len(rows) >= 4000:
            rep["warnings"].append("object/list hit its limit: instance counts are a floor")

        # --- identity: what are we framing? --------------------------------
        if place:
            pos = at or OPEN_LAND
            yaw_deg = DEFAULT_YAW if yaw is None else float(yaw)
            near = [r for r in rows
                    if math.hypot(r["x"] - pos[0], r["z"] - pos[1]) <= CLEAR_RADIUS]
            if near:
                raise Refusal(
                    f"refusing: {len(near)} instance(s) of {prefab} are already within "
                    f"{CLEAR_RADIUS:.0f} m of the target ({pos[0]:.1f}, {pos[1]:.1f}); the "
                    "nearest is "
                    f"{min(math.hypot(r['x'] - pos[0], r['z'] - pos[1]) for r in near):.1f} m "
                    f"away (entity {near[0]['entity']}). Two objects there share pixels, so a "
                    "subject diff would measure the pair. Choose another --at/--yaw, or remove "
                    "that instance by its exact entity+version. This tool will not remove it: "
                    "it did not create it")
            others = sorted(math.hypot(r["x"] - pos[0], r["z"] - pos[1]) for r in rows)
            rep["identity_plan"] = {
                "requested": {"x": pos[0], "z": pos[1], "yaw": yaw_deg},
                "nearest_other_m": round(others[0], 1) if others else None,
            }
            if others and others[0] < NEIGHBOUR_WARN_M:
                rep["warnings"].append(
                    f"another {prefab} stands {others[0]:.0f} m from the target and may be in "
                    "frame; the subject diff still attributes the change, but read the "
                    "picture with that neighbour in mind")

            def _place():
                env = _post_ok("/object/place", {
                    "prefab": prefab, "yaw": yaw_deg, "snapToTerrain": True,
                    "position": {"x": pos[0], "y": 0.0, "z": pos[1]}}, timeout=timeout)
                d = env.get("data") or {}
                idx, ver = d.get("entity"), d.get("version")
                if not d.get("spawned"):
                    raise Transport(f"/object/place reported spawned={d.get('spawned')!r}; "
                                    "nothing was created, so there is nothing to frame")
                if idx is None or ver is None:
                    # Without an identity there is no safe cleanup and no attribution,
                    # and the next run's removal-by-prefab is exactly the disaster this
                    # tool exists to avoid. Record that the world may now hold an orphan
                    # we cannot name, so the report cannot read as "nothing was left".
                    state["unidentified_spawn"] = {
                        "spawned": d.get("spawned"), "prefab": prefab,
                        "position": d.get("position"),
                        "note": "the bridge reported a spawn but returned no entity/version"}
                    raise Refusal(
                        "/object/place spawned an object but returned no entity/version, so this "
                        "run cannot attribute the pixels or clean up after itself; refusing")
                p = d.get("position") or {}
                state["identity"] = {"entity": int(idx), "version": int(ver),
                                     "prefab": prefab,
                                     "reported": {"x": float(p.get("x", 0.0)),
                                                  "y": float(p.get("y", 0.0)),
                                                  "z": float(p.get("z", 0.0))},
                                     "yaw": float(d.get("yaw", yaw_deg)),
                                     "heading_source": "requested"}
                return {"spawned": d.get("spawned"), "entity": int(idx), "version": int(ver),
                        "position": state["identity"]["reported"]}
            step("place", _place)

            # What did that call actually create? Diff the world listing rather than
            # trust `spawned`: a place call can spawn more than one instance (the real
            # bridge appends a trailing carriage on some prefabs), and the ones beyond
            # the first are exactly the accumulation this tool exists to stop. Cleanup
            # must name every one of them, because removing only the first leaves the
            # rest standing forever -- which is how a world ends up with 83 copies.
            def _created():
                before = {r["entity"] for r in rows}
                now = object_rows(prefab)
                created = [{"entity": r["entity"], "version": r["version"]}
                           for r in now if r["entity"] not in before]
                state["created"] = created
                rep["world"]["instances_after_place"] = len(now)
                rep["world"]["created"] = created
                spawned = rep["steps"]["place"].get("spawned")
                if len(created) > 1:
                    raise Refusal(
                        f"/object/place created {len(created)} instances of {prefab} "
                        f"(entities {', '.join(str(c['entity']) for c in created)}) where this "
                        "tool needs exactly one: it would frame a pair, and every copy but the "
                        "first would be left in the city. All of them are removed by exact "
                        "entity+version before this run returns. Re-run against a prefab that "
                        "spawns a single object, or place it by hand")
                if not created:
                    raise Transport(
                        f"/object/place reported spawned={spawned!r} but no new {prefab} appears "
                        "in /object/list; the reply and the world disagree")
                if state["identity"]["entity"] != created[0]["entity"]:
                    raise Transport(
                        f"the placement reply names entity {state['identity']['entity']} but the "
                        f"world gained entity {created[0]['entity']}; framing the reply's id "
                        "would target an object this run did not place")
                return {"created": created}
            step("created", _created)

            # Read the new instance back out of the world rather than trusting the
            # place reply: this is the only check that the entity we hold an id for is
            # the entity standing at the requested spot.
            def _readback():
                now = object_rows(prefab)
                mine = [r for r in now if r["entity"] == state["identity"]["entity"]
                        and r["version"] == state["identity"]["version"]]
                if len(mine) != 1:
                    raise Transport(
                        f"the placed entity {state['identity']['entity']}:"
                        f"{state['identity']['version']} is {len(mine)} of {len(now)} rows in "
                        "/object/list; cannot confirm the object this run placed")
                row = mine[0]
                rep_r = state["identity"]["reported"]
                dx, dz = row["x"] - rep_r["x"], row["z"] - rep_r["z"]
                if math.hypot(dx, dz) > 0.05 or abs(row["y"] - rep_r["y"]) > 2.0:
                    raise Transport(
                        f"read-back position ({row['x']:.2f}, {row['y']:.2f}, {row['z']:.2f}) "
                        f"disagrees with the placement reply ({rep_r['x']:.2f}, "
                        f"{rep_r['y']:.2f}, {rep_r['z']:.2f}); the entity is not where it was "
                        "reported, so the framing would target the wrong place")
                state["identity"]["readback"] = {k: row[k] for k in ("x", "y", "z")}
                return {"count": len(now), "position": {"x": row["x"], "y": row["y"],
                                                        "z": row["z"]}}
            step("readback", _readback)

            # Cross-check the heading convention when -- and only when -- there is
            # exactly one instance, so /camera's focusPrefab is unambiguous. This is
            # how "the yaw we asked for is the yaw the world applied" gets verified
            # without ever depending on which instance a query returns.
            def _heading():
                now = object_rows(prefab)
                if len(now) != 1:
                    rep["identity_plan"]["heading_crosscheck"] = {
                        "skipped": f"{len(now)} instances of {prefab} in the world, so "
                                   "focusPrefab is ambiguous by construction"}
                    return {"skipped": True, "instances": len(now)}
                env = _post_ok("/camera", {"focusPrefab": prefab, "clearTool": True})
                d = env.get("data") or {}
                got = d.get("objectYaw")
                if got is None:
                    rep["identity_plan"]["heading_crosscheck"] = {"skipped": "no objectYaw"}
                    return {"skipped": True}
                off = normalize_deg(float(got) - state["identity"]["yaw"])
                rep["identity_plan"]["heading_crosscheck"] = {"objectYaw": float(got),
                                                              "off_deg": round(off, 4)}
                if abs(off) > 0.01:
                    raise Transport(
                        f"the world's own heading for the placed instance is {float(got):.3f} deg "
                        f"but {state['identity']['yaw']:.3f} was requested (off by {off:.3f}); "
                        "the view offsets would be applied to the wrong heading, which is the "
                        "wrong-instance framing bug this tool is supposed to prevent")
                return {"objectYaw": float(got)}
            step("heading", _heading)
        else:
            if entity is None or version is None:
                raise Refusal(
                    "--no-place needs an explicit identity (--entity ID:VERSION): without one "
                    "there is no way to say which object the picture is of, and guessing the "
                    "first instance of a prefab is the bug this tool exists to prevent")
            mine = [r for r in rows if r["entity"] == entity and r["version"] == version]
            if len(mine) != 1:
                raise Refusal(
                    f"--entity {entity}:{version} is {len(mine)} of {len(rows)} instances of "
                    f"{prefab} in /object/list; refusing to frame an identity that is not "
                    "uniquely present")
            row = mine[0]
            if yaw is None:
                if len(rows) == 1:
                    env = _post_ok("/camera", {"focusPrefab": prefab, "clearTool": True})
                    got = (env.get("data") or {}).get("objectYaw")
                    if got is None:
                        raise Refusal("could not read the instance's heading; pass --yaw")
                    yaw_deg, source = float(got), "focused-unique"
                else:
                    raise Refusal(
                        f"the heading of {entity}:{version} is unknown ({len(rows)} instances of "
                        f"{prefab} exist, so focusPrefab cannot disambiguate it); pass --yaw to "
                        "state the heading the frame should be taken from")
            else:
                yaw_deg, source = float(yaw), "explicit"
            state["identity"] = {"entity": entity, "version": version, "prefab": prefab,
                                 "reported": {"x": row["x"], "y": row["y"], "z": row["z"]},
                                 "yaw": yaw_deg, "heading_source": source}
            rep["identity_plan"] = {"explicit": f"{entity}:{version}"}

        ident = state["identity"]
        rep["identity"] = {k: ident[k] for k in ("entity", "version", "reported", "yaw",
                                                 "heading_source")}

        bounds = prefab_bounds(prefab)
        size = bounds["size"]
        if size is None:
            rep["warnings"].append(
                "no ObjectGeometryData for this prefab, so the zoom is the 60 m fallback and the "
                "vertical pivot lift is zero; framing is not verified against prefab bounds")
        pivot = {"x": ident["reported"]["x"],
                 "y": ident["reported"]["y"] + bounds["lift"],
                 "z": ident["reported"]["z"]}

        # --- the frames -----------------------------------------------------
        shots: list = []

        def _shoot_one(v, role):
            angle = camera_angle if v == "custom" else view_angle(ident["yaw"], v)
            z, zsrc = fit_zoom(size, v, zoom)
            cam = _set_camera(pivot, angle, z)
            path = f"{stem}.{role}.png" if role != "subject" else f"{stem}.{v}.png"
            cap = capture(path, super_size, timeout=timeout)
            rec = {"role": role, "view": v, "angle": list(angle), "pivot": pivot,
                   "zoom": z, "zoom_source": zsrc, "camera": cam, **cap}
            shots.append(rec)
            return rec

        try:
            for i, v in enumerate(views):
                rec = _shoot_one(v, "subject")
                rec["role"] = "subject" if i == 0 else f"subject-{v}"
                rep["steps"][f"shoot:{v}"] = {"ok": True, "path": rec["path"],
                                              "bytes": rec["bytes"], "waited": rec["waited"]}

            # Overlay probe: a second angle. The requested views already give one when
            # two were asked for; otherwise take the opposite flank.
            probe = None
            if DETECT_OVERLAY and not allow_occluded:
                distinct = [s for s in shots if s["angle"][0] != shots[0]["angle"][0]]
                if distinct:
                    probe = distinct[0]
                else:
                    # `top` maps to itself; pick any view whose yaw really differs, so
                    # the probe frame is never a duplicate of the subject frame.
                    cands = [PROBE_VIEW.get(views[0])] + list(VIEWS)
                    pv = next((c for c in cands if c and
                               view_angle(ident["yaw"], c)[0]
                               != shots[0]["angle"][0]), None)
                    if pv is None:                         # pragma: no cover - table guard
                        raise Transport("no second view differs from the subject view")
                    probe = _shoot_one(pv, "probe")
                rep["steps"]["overlay"] = static_overlay(shots[0]["path"], probe["path"])
                o = rep["steps"]["overlay"]
                if o.get("error") and o.get("overlay") is None:
                    raise Transport(f"the overlay check could not run: {o['error']}")
                if o.get("camera_moved") is False:
                    raise Transport(
                        "the overlay probe frame is identical to the subject frame, so the two "
                        "'different views' were not different; nothing about the view was "
                        "verified")
                o["ok"] = not o["overlay"]
                overlay_checked = bool(o["ok"])
                if o["overlay"]:
                    raise Refusal(
                        "a STATIC rectangle covers the centre of the frame: "
                        f"{o['frac'] * 100:.1f}% of pixels at centre {o['centre']} are identical "
                        "across a camera move, which a rendered world never is. A modal "
                        "(milestone/victory) or another centred overlay is up. The placement "
                        "succeeded and the PNG is real, so this is NOT a placement failure -- "
                        "close the panel in-game and re-shoot", EXIT_VISUAL)
            else:
                # The overlay check did NOT run. Skipping a gate cannot leave the run
                # looking like it passed it: the verdict below drops to
                # `framed-occluded`, and this step is `ok: false` so that a caller
                # reading steps one at a time sees a check that did not happen rather
                # than one that happened and was clean. `ok` is False here on purpose
                # -- it is a *gate* result, not a transport result.
                why = ("--allow-occluded was passed" if allow_occluded
                       else "live_shot.DETECT_OVERLAY is off")
                rep["steps"]["overlay"] = {
                    "ok": False, "skipped": True, "reason": why,
                    "error": ("the overlay check did not run (" + why + "), so a centred "
                              "modal cannot be ruled out: this run is `framed-occluded`, "
                              "never `pass`")}
                rep["warnings"].append(
                    "the overlay check did not run (" + why + "). The frame is real and the "
                    "subject is proven present, but a modal covering it cannot be ruled out, "
                    "so this run is NOT a pass: read the picture, or close the panel and "
                    "re-shoot without the flag")

            # --- subject gate: remove, re-shoot the same camera, diff ---------
            if not place:
                rep["steps"]["subject"] = {"ok": True, "measured": False,
                                           "reason": "--no-place: this tool will not delete an "
                                                     "object it did not create, so there is no "
                                                     "subject-absent control frame"}
                rep["warnings"].append(
                    "--no-place produced a frame with no subject-absent control; it is not "
                    "visual acceptance and cannot be attributed to one instance")
            else:
                first = shots[0]
                drift = world_drift(state.get("fingerprint"))
                if drift:
                    # The frame is real, but the id in `ident` may now name an object
                    # in a world this run never placed it in. Do not remove by it.
                    rep["cleanup"] = {"ok": False, "skipped": True, "on_exit": False,
                                      "drift": drift,
                                      "reason": "the loaded world changed during this run"}
                    # Said here as well as in the exit path, because this branch is the
                    # one that raises: the exit path sees `skipped` and leaves it alone
                    # (a skip is decided once), so without this line the report of the
                    # run that *did* notice would carry no warning at all.
                    rep["warnings"].append(
                        "CLEANUP SKIPPED: " + "; ".join(drift) + ". The entity this run "
                        "placed was left in place on purpose: removing an id in a world "
                        "this run never placed into would delete whatever holds it there. "
                        "Inspect /object/list in the world you meant to shoot")
                    raise Refusal(
                        "the loaded world changed during this run, so the entity id this\n"
                        "run placed may now belong to a different world; refusing to remove\n"
                        "  " + "; ".join(drift))
                remove_created(ident, step, rep, state.get("created"))
                cam2 = _set_camera(pivot, tuple(first["angle"]), first["zoom"])
                if not _same_camera(first["camera"]["requested"], cam2["requested"]):
                    raise Transport("the camera could not be restored for the control frame")
                ctrl_path = f"{stem}.control.png"
                ctrl = capture(ctrl_path, super_size, timeout=timeout)
                ctrl.update({"role": "control", "view": first["view"],
                             "angle": first["angle"], "pivot": pivot, "zoom": first["zoom"],
                             "camera": cam2})
                shots.append(ctrl)
                sub = subject_delta(first["path"], ctrl["path"])
                sub["measured"] = True
                sub["subject"] = first["path"]
                sub["control"] = ctrl["path"]
                rep["steps"]["subject"] = sub
                if not sub.get("ok"):
                    raise Refusal("the subject gate failed: " +
                                  "; ".join(sub.get("reasons") or [sub.get("error") or "?"]),
                                  EXIT_VISUAL)

            # A pass needs every gate to have run and passed. A skipped overlay gate
            # is not a passed one, so it cannot share the verdict string that means
            # "review the picture": a caller that gates on `verdict == "pass"` would
            # be accepting a frame nobody checked for an occluding panel.
            if place and overlay_checked:
                rep["verdict"] = "pass"
                rep["exit_code"] = EXIT_PASS
            elif place:
                rep["verdict"] = "framed-occluded"
                rep["exit_code"] = EXIT_UNVERIFIED
            else:
                # --no-place is a *declared* limitation, not a skipped gate on a run
                # that claimed to verify: it keeps the pass exit code and says
                # `framed-only`, and claims.subject_proven_present is false.
                rep["verdict"] = "framed-only"
                rep["exit_code"] = EXIT_PASS
            rep["ok"] = True

            # --- baseline diff ---------------------------------------------
            if baseline:
                if not os.path.exists(baseline):
                    raise Transport(f"no baseline at {baseline}")
                t = time.time()
                try:
                    import numpy as np
                    from PIL import Image
                    a = _rgb(baseline)
                    b = _rgb(shots[0]["path"])
                    if a.shape != b.shape:
                        raise ValueError(f"size mismatch {a.shape} vs {b.shape}")
                    d = np.abs(a - b)
                    vis = np.clip(d * 4, 0, 255).astype("uint8")
                    diff_path = os.path.join(os.path.dirname(out), "diff_" + os.path.basename(out))
                    os.makedirs(os.path.dirname(diff_path), exist_ok=True)
                    Image.fromarray(vis).save(diff_path)
                    mean = float(d.mean())
                    rep["steps"]["diff"] = {
                        "ok": mean <= max_diff, "mean": round(mean, 3),
                        "changed_pct": round(float((d.max(axis=2) > 8).mean() * 100), 2),
                        "diff_image": diff_path, "max_diff": max_diff}
                    if mean > max_diff:
                        raise Refusal(f"the frame differs from {baseline} by mean {mean:.3f} "
                                      f"> {max_diff}", EXIT_VISUAL)
                finally:
                    rep["seconds"]["diff"] = round(time.time() - t, 2)

        finally:
            shots_snapshot = list(shots)
            rep["artifacts"] = shots_snapshot

    except Refusal as e:
        rep["ok"] = False
        # Two different noes. "refused" means the tool declined to touch the world
        # (wrong city, ambiguous identity, would-be accumulation). A gate that failed
        # on pixels the run *did* produce is a visual failure: the frame exists and is
        # wrong, and a caller retries it differently. Collapsing them hides which.
        rep["verdict"] = "visual-fail" if e.exit_code == EXIT_VISUAL else "refused"
        rep["exit_code"] = e.exit_code
        rep["error"] = e.message
    except Transport as e:
        rep["ok"] = False
        rep["verdict"] = "failed"
        rep["exit_code"] = EXIT_TRANSPORT
        rep["error"] = str(e)
    except Exception as e:                              # noqa: BLE001 - report, never crash
        rep["ok"] = False
        rep["verdict"] = "failed"
        rep["exit_code"] = EXIT_ERROR
        rep["error"] = f"{type(e).__name__}: {e}"
    finally:
        # Cleanup on EVERY exit path, with the exact identity, never by prefab.
        # If the in-run removal already succeeded this is a no-op; if it failed (or
        # never ran because an earlier step raised) this is the retry, and a failure
        # here makes the run's report say an object was left behind.
        ident = state.get("identity")
        done = rep.get("cleanup") or {}
        # A removal that already happened (`ok`, `absent`) is not retried, and neither is
        # one the run deliberately skipped. Skipping is re-decided here rather than
        # trusted from the try block, because the failure that matters -- a mode switch
        # or a reload between the frame and this line -- can happen on a path that never
        # reached that block (an exception raised before the subject step).
        drift = world_drift(state.get("fingerprint")) if (ident and place) else []
        # A skipped cleanup stays skipped: if the world were to flip *back* to looking
        # like the one this run placed into, that is not evidence that the entity this
        # run holds is still the object it placed -- the id may have been reused, and
        # "it looks like the same world again" is exactly what a reload of the same
        # save looks like. So the decision is made once, in the direction of not
        # writing, and the finally does not get to overrule it.
        if ident and place and not (done.get("absent") or done.get("ok")
                                    or done.get("skipped")):
            if drift:
                rep["cleanup"] = {"ok": False, "skipped": True, "on_exit": True,
                                  "drift": drift,
                                  "note": ("the world changed during this run, so the entity "
                                           "id this run placed was NOT removed: it may now "
                                           "name a different object in a different world")}
                rep["warnings"].append(
                    "CLEANUP SKIPPED: " + "; ".join(drift) + ". The entity this run placed "
                    "(if that world is still open) was left in place on purpose: removing an "
                    "id in a world this run never placed into would delete whatever holds it "
                    "there. Inspect /object/list in the world you meant to shoot")
            else:
                targets = state.get("created") or [{"entity": ident["entity"],
                                                    "version": ident["version"]}]
                try:
                    gone, gone_n, errors = [], 0, []
                    for t in targets:
                        env = post("/object/remove", {"entity": t["entity"],
                                                      "version": t["version"]})
                        data = env.get("data") or {}
                        gone_n += int(data.get("removed") or 0)
                        gone.append({**t, "reply": data.get("removed")})
                        if not data.get("removed"):
                            errors.append(env.get("error") or f"{t['entity']} removed=0")
                    rep["cleanup"] = {"ok": not errors, "on_exit": True,
                                      "entities": gone, "removed": gone_n}
                    if errors:
                        rep["cleanup"]["error"] = "; ".join(errors)
                except Exception as e:                       # noqa: BLE001
                    rep["cleanup"] = {"ok": False, "on_exit": True, "entities": targets,
                                      "error": f"{type(e).__name__}: {e}"}
                if rep["cleanup"].get("error"):
                    still = ", ".join(f"{t['entity']}:{t['version']}" for t in targets)
                    rep["warnings"].append(
                        f"CLEANUP FAILED: {still} may still be in the city "
                        f"({rep['cleanup']['error']}). The next run will refuse to place at "
                        "the same spot rather than shoot the pair; remove those exact "
                        "entity+version pairs with /object/remove")
        if state.get("unidentified_spawn"):
            rep["orphan_spawn"] = state["unidentified_spawn"]
            rep["warnings"].append(
                "ORPHAN: " + state["unidentified_spawn"]["note"] +
                f" ({state['unidentified_spawn']['spawned']} instance(s) of "
                f"{state['unidentified_spawn']['prefab']}). It cannot be removed by identity, "
                "and /object/remove by prefab would delete every copy -- inspect "
                "/object/list and remove the specific entity by hand")
        rep["total_seconds"] = round(sum(rep["seconds"].values()), 2)

    # What this run does and does not prove, stated as claims rather than left for the
    # reader to infer from a pile of step results. A parent gating on this report
    # should read `claims`, not `ok`: `ok` answers "did a frame come out".
    sub = rep["steps"].get("subject") or {}
    ov = rep["steps"].get("overlay") or {}
    ident = rep.get("identity") or {}
    rep["claims"] = {
        "captured": bool(rep.get("artifacts")),
        "overlay_checked": bool(ov.get("ok") and not ov.get("skipped")),
        "camera_is_the_requested_view": bool(ov.get("ok") and not ov.get("skipped")),
        "overlay_skipped_reason": (ov.get("reason") if ov.get("skipped") else None),
        "subject_proven_present": bool(sub.get("ok") and sub.get("measured")),
        "subject_identity": (f"{ident['entity']}:{ident['version']}" if ident else None),
        "subject_position": ident.get("reported"),
        "subject_yaw": ident.get("yaw"),
        "heading_verified": ("crosschecked" if (rep.get("identity_plan") or {})
                             .get("heading_crosscheck", {}).get("objectYaw") is not None
                             else "requested-only"),
        "cleaned_up": bool((rep.get("cleanup") or {}).get("absent")
                           or (rep.get("cleanup") or {}).get("ok")),
        "visual_acceptance": False,
        "note": ("A pass means the entity this run placed was rendered where it was "
                 "placed, from the heading it was placed at, with no static overlay and "
                 "no accumulated copy left behind. It does not mean the livery, silhouette "
                 "or articulation are right: that needs a human looking at "
                 "`artifacts`, and review_required stays true."),
    }
    if sub.get("measured"):
        rep["claims"]["subject_measurements"] = {
            k: sub.get(k) for k in ("changed_frac", "centroid", "bbox", "bbox_frac",
                                    "fill", "outside_changed_frac", "centre_band_changed")
            if sub.get(k) is not None}

    # Publish the first subject frame under the requested name only when the run
    # produced accepted evidence: `--out` is what a caller shows a human, so it must
    # not be overwritten by a frame that failed its gates.
    subject = next((a for a in rep.get("artifacts") or []
                    if a.get("role") == "subject"), None)
    if subject and rep.get("verdict") == "pass":
        if os.path.abspath(subject["path"]) != os.path.abspath(out):
            os.makedirs(os.path.dirname(out), exist_ok=True)
            shutil.copyfile(subject["path"], out)
        rep["out_updated"] = True
        rep["out_info"] = png_info(out)
    else:
        rep["out_updated"] = False
        if os.path.exists(out):
            try:
                rep["stale_out"] = {"path": out, **png_info(out),
                                    "note": "NOT written by this run; the subject frame is at "
                                            "artifacts[0].path"}
            except Exception:
                rep["stale_out"] = {"path": out}
    return rep


def remove_created(ident: dict, step, rep: dict | None = None,
                    created: list | None = None) -> None:
    """Remove every entity this run created, by exact id, and confirm they are gone.

    `/object/remove` also accepts a prefab name, which removes every instance of that
    prefab -- that is how an abandoned tool run turns into "the world is empty".
    Only ids this run was handed by `/object/list` are ever passed.

    `created` is the full list the world gained, not just the one the placement reply
    named. One place call can append more than one instance, and removing only the
    first leaves the rest standing: the run reports a clean cleanup, and the leftovers
    are what a later run's `focusPrefab` aims at. That is the mechanism behind the
    83-copy world this tool was written to fix, so it is enumerated, not assumed.
    """
    targets = created or [{"entity": ident["entity"], "version": ident["version"]}]

    def _do():
        rows = object_rows(ident["prefab"])
        removed, failed = [], []
        for t in targets:
            mine = [r for r in rows if r["entity"] == t["entity"]
                    and r["version"] == t["version"]]
            if not mine:
                removed.append({**t, "removed": None, "note": "already absent"})
                continue
            env = _post_ok("/object/remove", {"entity": t["entity"],
                                             "version": t["version"]})
            removed.append({**t, "removed": (env.get("data") or {}).get("removed")})
        rows = object_rows(ident["prefab"])
        for t in targets:
            if any(r["entity"] == t["entity"] and r["version"] == t["version"]
                   for r in rows):
                failed.append(t)
        if failed:
            raise Transport(
                "entit" + ("ies" if len(failed) > 1 else "y") + " "
                + ", ".join(f"{f['entity']}:{f['version']}" for f in failed)
                + " still in /object/list after /object/remove; they will be in the next "
                "run's frame and this run's control frame is not clean")
        return {"removed": removed, "absent": True, "instances_after": len(rows),
                "targets": len(targets)}
    step("cleanup", _do)
    if rep is not None:
        rep["cleanup"] = rep["steps"]["cleanup"]


# ------------------------------------------------------------------------ cli


class _Parser(argparse.ArgumentParser):
    """argparse, but a usage error exits 1 so it cannot be read as 'visual fail' (2)."""

    def error(self, message):                              # pragma: no cover - trivial
        self.print_usage(sys.stderr)
        raise SystemExit(f"usage error: {message}")


def _parse_at(text: str) -> tuple:
    parts = [p for p in text.replace(" ", "").split(",") if p]
    if len(parts) != 2:
        raise argparse.ArgumentTypeError("--at takes two numbers: X,Z (world metres)")
    return (float(parts[0]), float(parts[1]))


def _parse_entity(text: str) -> tuple:
    parts = text.replace(" ", "").split(":")
    if len(parts) != 2:
        raise argparse.ArgumentTypeError("--entity takes ID:VERSION (both integers)")
    return int(parts[0]), int(parts[1])


def main(argv=None) -> int:
    ap = _Parser(description=__doc__.split("\n")[0])
    ap.add_argument("prefab")
    ap.add_argument("--view", default=None, choices=VIEWS,
                    help="single view (shorthand for --views)")
    ap.add_argument("--views", default="right,left",
                    help="comma separated views to capture, first one is the subject "
                         "(default: right,left)")
    ap.add_argument("--out", default=None)
    ap.add_argument("--boot", action="store_true", help="boot the test city first if needed")
    ap.add_argument("--at", type=_parse_at, default=None,
                    help=f"world X,Z to place at (default: open land {OPEN_LAND})")
    ap.add_argument("--yaw", type=float, default=None,
                    help=f"world heading in degrees (default {DEFAULT_YAW})")
    ap.add_argument("--zoom", type=float, default=None,
                    help="override the fitted camera distance, in metres")
    ap.add_argument("--no-place", action="store_true",
                    help="frame an existing instance; requires --entity")
    ap.add_argument("--entity", type=_parse_entity, default=None)
    ap.add_argument("--diff", default=None, help="baseline PNG to compare against")
    ap.add_argument("--max-diff", type=float, default=0.5)
    ap.add_argument("--super-size", type=int, default=1)
    ap.add_argument("--allow-occluded", action="store_true",
                    help="skip the overlay probe instead of failing on a centred UI panel; "
                         "the run then reports framed-occluded and exits 5, never pass")
    ap.add_argument("--timeout", type=float, default=30.0,
                    help="seconds to wait for each screenshot (default 30)")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--report", default=None,
                    help="write the report JSON here (default: <out>.json; '' to disable)")
    a = ap.parse_args(argv)

    views = ([a.view] if a.view else
             [v.strip() for v in a.views.split(",") if v.strip()])
    entity, version = a.entity if a.entity else (None, None)
    rep = shot(a.prefab, a.out, views[0], a.boot, a.diff, a.max_diff,
               not a.no_place, a.super_size, views=views, at=a.at, yaw=a.yaw,
               zoom=a.zoom, entity=entity, version=version,
               allow_occluded=a.allow_occluded, timeout=a.timeout)

    report_path = a.report if a.report is not None else (rep["out"] + ".json")
    if report_path:
        try:
            os.makedirs(os.path.dirname(os.path.abspath(report_path)), exist_ok=True)
            with open(report_path, "w", encoding="utf-8") as fh:
                json.dump(rep, fh, indent=2)
            rep["report_path"] = report_path
        except OSError as e:                               # pragma: no cover - disk full etc.
            print(f"warning: could not write {report_path}: {e}", file=sys.stderr)

    if a.json:
        print(json.dumps(rep, indent=2))
    else:
        print(f"{rep['verdict'].upper():12s} {a.prefab}  {','.join(views)}  "
              f"exit={rep['exit_code']}")
        for label, s in rep["steps"].items():
            cost = rep["seconds"].get(label)
            tail = f"  {cost:6.2f}s" if cost is not None else ""
            detail = " ".join(f"{k}={v}" for k, v in s.items()
                              if k not in ("ok", "path", "requested", "applied", "camera",
                                           "pre_existing", "reasons", "subject", "control")
                              and v is not None and not isinstance(v, (dict, list)))
            print(f"  {label:14s} {'ok' if s.get('ok') else 'FAIL':4s} {detail}{tail}")
            if not s.get("ok"):
                print(f"                 {s.get('error')}")
        for art in rep.get("artifacts") or []:
            print(f"  {art['role']:14s} {art['path']}  {art['width']}x{art['height']}  "
                  f"{art['bytes']}B  sha={art['sha256_12']}")
        if rep.get("identity"):
            i = rep["identity"]
            print(f"  identity       entity {i['entity']}:{i['version']}  yaw={i['yaw']:.1f}  "
                  f"pos=({i['reported']['x']:.2f}, {i['reported']['y']:.2f}, "
                  f"{i['reported']['z']:.2f})")
        if rep.get("cleanup"):
            c = rep["cleanup"]
            print(f"  cleanup        entity {c.get('entity')}:{c.get('version')}  "
                  f"removed={c.get('reply')}")
        for w in rep.get("warnings") or []:
            print(f"  warning        {w}")
        if rep.get("error"):
            print(f"  error          {rep['error']}")
        if rep.get("report_path"):
            print(f"  report         {rep['report_path']}")
    return int(rep.get("exit_code", EXIT_ERROR))


if __name__ == "__main__":
    raise SystemExit(main())
