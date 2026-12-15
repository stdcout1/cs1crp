#!/usr/bin/env python3
"""Decide whether a `testcity.py consist` run proved a *moving ported consist*.

Why this is a separate module
-----------------------------
The in-game mod can only report what it can see: entities, prefabs, positions,
buffers.  Whether that evidence *adds up to the claim* is a judgement, and a
judgement buried in a C# `if (moved) return true` is how the last version of this
check passed on a parked vanilla train.  So the judgement lives here, as a pure
function over the mod's JSON reply, with no game, no filesystem and no clock.

The claim being checked
-----------------------
One **GOMP36PH** locomotive hauling **six GOMP36PHCoach** and **one GOMP36PHCab**
ran along the test-city rail under its own power.  Specifically:

  * the controller is the ported prefab, not a vanilla stand-in;
  * its `LayoutElement` buffer is exactly the eight members, in the order the
    prefab's `VehicleCarriageElement` produces them, and every member points
    back at that controller, with no reused `(index, version)` anywhere;
  * the *same* entity — same index **and** same version, so a despawn/respawn
    cannot masquerade as continuity — was observed four times at intervals
    of at least 180 real simulation ticks;
  * it was not parked, not lost, and not merely placed;
  * it was aiming at a real track node and standing on a real track lane, so
    "moved" cannot mean "slid through the air";
  * the displacement is consistent with a train accelerating from rest in that
    many ticks, rather than with a teleport.

Schema 3 is controlled movement only. A station serves as the fixture's
non-cyclic home, not a depot dispatch or a public route. The engine must lead,
all eight distinct members must occupy track at the end and be spaced apart,
and every controller sample must reference the original track target. Earlier
schemas cannot attest to member positions, ownership versions or path identity.
"""

from __future__ import annotations

import json
import math
import re
from pathlib import Path

# The prefab the port is about.  `requestedPrefab` in the reply must equal this.
ENGINE = "GOMP36PH"

# The schema this module understands.  Bumped when a field it reads changes
# meaning, so a stale deployed mod fails the gate instead of mis-answering.
SCHEMA = 3

# Simulation frames per second of game time.  Not a render rate: `SimulationSystem`
# advances `frameIndex` against a 60 Hz timer (`SimulationSystem.cs:238`,
# `m_Timer * 60f`) and may run several ticks per rendered frame or none at all.
SIM_FRAMES_PER_SECOND = 60.0

# A consist that moved less than this between the first and last sample has not
# demonstrated that it runs. Combined with odometry, this rejects a vehicle
# settling onto a lane or a bogie jittering.
MIN_DISPLACEMENT_M = 5.0

# Slack on the physics bound.  The bound below is derived from the prefab's own
# top speed and acceleration, so this only absorbs curvature, the acceleration
# curve's smoothing (`VehicleUtils.CalculateSpeedRange` uses an inverse smoothstep,
# not a constant a), and the fact that the first sample is taken while the train
# may already be rolling.
PHYSICS_SLACK = 2.0

# Match the complete sampling plan in ConsistSystem.cs. A timeout or a lost
# controller can also produce a final report; neither is a completed run.
SAMPLE_COUNT = 4
MIN_SAMPLE_TICKS = 180
MODES = ("controlled",)

_ENTITY_RE = re.compile(r"(\d+)\s*[:/]\s*(\d+)")


def expected_consist(state_path: "str | Path | None" = None) -> list[str]:
    """The eight prefabs the consist must be, controller first.

    Derived from `ports/GOMP36PH.state.json` rather than hard-coded, so the
    claim "one engine, six coaches, one cab" is checked against the same file
    the reimport replays.  `m_Carriages` lists coaches before the cab and
    `TransportVehicleSelectData.CreateVehicle` walks that buffer in order after
    placing the controller, so the order below is the order the engine builds.
    """
    if state_path is None:
        state_path = Path(__file__).resolve().parent.parent / "ports" / "GOMP36PH.state.json"
    state = json.loads(Path(state_path).read_text(encoding="utf-8"))
    engine = state["enginePrefab"]
    out = [engine["name"]]
    for carriage in engine["m_Carriages"]:
        out.extend([carriage["m_Carriage"]] * int(carriage["m_MinCount"]))
    return out


def parse_entity(value) -> "tuple[int, int] | None":
    """`"1234:3"` / `"Entity(1234:3)"` -> (1234, 3).  `None` if unusable.

    Version is part of the identity on purpose: an entity index is reused, so
    index equality alone would accept a despawn/respawn as the same train.
    """
    if value is None:
        return None
    if isinstance(value, dict):
        index, version = value.get("index"), value.get("version")
        if type(index) is int and type(version) is int and index > 0 and version > 0:
            return (index, version)
        return None
    if isinstance(value, str):
        if value.strip().lower() in ("none", "null", ""):
            return None
    text = str(value).strip()
    if text.startswith("Entity(") and text.endswith(")"):
        text = text[7:-1]
    m = _ENTITY_RE.fullmatch(text)
    if not m or min(int(m[1]), int(m[2])) <= 0:
        return None
    return (int(m.group(1)), int(m.group(2)))


def max_distance_m(speed_mps: float, acceleration_mps2: float, seconds: float) -> float:
    """Furthest a train can travel in `seconds`, starting at rest.

    Two regimes, because a train does not reach top speed instantly: while
    accelerating it covers `0.5 * a * t^2`, and once at top speed it covers
    `v * t`.  Taking the minimum of those two bounds keeps the check honest for
    both a short window (acceleration-limited) and a long one (speed-limited).

    Why this exists: the previous version checked only `distance / seconds
    <= maxSpeed`, which accepts any displacement up to 24 m/s of average speed.
    Over a 6 s window that is 144 m — a teleport that lands on the far side of
    the loop would pass.  This bound is ~18 m for the same window.
    """
    accel = max(0.0, acceleration_mps2)
    speed = max(0.0, speed_mps)
    if seconds <= 0 or speed <= 0.0:
        # No top speed means no motion: a prefab that cannot move cannot have covered
        # ground, and "unknown speed" must not silently borrow the acceleration bound.
        return 0.0
    by_speed = speed * seconds
    if accel <= 1e-9:
        return by_speed
    accel_time = speed / accel
    if seconds <= accel_time:
        return 0.5 * accel * seconds * seconds
    return by_speed - 0.5 * speed * accel_time


def _check(checks: list[dict], cid: str, ok: bool, detail: str) -> bool:
    checks.append({"id": cid, "ok": bool(ok), "detail": detail})
    return ok


def _result(checks: list[dict], measured: dict) -> dict:
    reasons = [f"{c['id']}: {c['detail']}" for c in checks if not c["ok"]]
    return {"ok": not reasons, "checks": checks, "reasons": reasons, "measured": measured}


def evaluate(
    report: dict,
    *,
    expected: "list[str] | None" = None,
    min_displacement_m: float = MIN_DISPLACEMENT_M,
    physics_slack: float = PHYSICS_SLACK,
) -> dict:
    """Return `{"ok": bool, "checks": [...], "reasons": [...], "measured": {...}}`.

    Pure: no I/O beyond `expected_consist()`'s default state file, no clock.
    """
    checks: list[dict] = []
    measured: dict = {}

    if expected is None:
        expected = expected_consist()

    # ---- 1. did the run finish at all -------------------------------------
    if not _check(checks, "run.final", report.get("final") is True and report.get("stage") == 99,
                  "run reached stage 99" if report.get("final")
                  else f"run did not finish (stage={report.get('stage')})"):
        return _result(checks, measured)

    # A reply from an older mod answers a different question: schema 1 described a
    # `route` and carried no per-sample lane/target evidence, so it cannot tell a
    # train that ran from a transform that slid.  Reject it by version rather than
    # by guessing which fields are missing.
    got_schema = report.get("schema")
    if not _check(checks, "schema.current", got_schema == SCHEMA,
                  f"reply schema {got_schema!r} == {SCHEMA}"
                  if got_schema == SCHEMA else
                  f"reply schema is {got_schema!r}, this checker speaks {SCHEMA} "
                  f"(the deployed mod is stale — rebuild and redeploy it)"):
        return _result(checks, measured)

    # ---- 2. the controller is the ported prefab, not a vanilla stand-in ----
    consist = report.get("consist") or {}
    controller = consist.get("controller") or {}
    controller_prefab = controller.get("prefab")
    requested = report.get("requestedPrefab")
    _check(checks, "engine.requested", controller_prefab == requested == expected[0],
           f"controller prefab {controller_prefab!r} == requested {requested!r}" if controller_prefab == requested
           else f"controller is {controller_prefab!r}, not the requested {requested!r} (vanilla stand-in)")

    # ---- 3. the layout is exactly the requested consist --------------------
    members = consist.get("members") or []
    names = [m.get("prefab") for m in members]
    layout_len = consist.get("layoutLength", len(members))
    measured["layout"] = names
    _check(checks, "consist.length", layout_len == len(expected),
           f"layout has {layout_len} entries, expected {len(expected)} ({expected[0]}+{len(expected) - 1})")
    _check(checks, "consist.order", names == expected,
           "layout is " + "+".join(str(n) for n in names) if names != expected
           else "layout matches prefab VehicleCarriageElement order")

    # Every member must point back at the controller; a stray carriage owned by
    # another train would otherwise be counted as part of this consist.
    ctrl_id = parse_entity(controller)
    owned = [m for m in members if ctrl_id and
             (m.get("controller"), m.get("controllerVersion")) == ctrl_id]
    _check(checks, "consist.owned", len(owned) == len(members),
           f"{len(owned)}/{len(members)} members reference the controller")

    # No reused identity.  The controller of a multiple-unit train is itself
    # `LayoutElement[0]`, so a duplicate means either a member was counted twice
    # or the report is describing a different train's cars.
    ids = [parse_entity(m) for m in members]
    ids = [i for i in ids if i is not None]
    _check(checks, "consist.unique", bool(ids) and len(ids) == len(set(ids)) == len(members) and ids[0] == ctrl_id,
           f"{len(set(ids))} distinct member entities of {len(ids)}"
           + ("" if ctrl_id in ids else " (controller absent from its own layout)"))

    def xyz(item):
        p = item.get("position")
        if not isinstance(p, dict) or not all(type(p.get(k)) in (float, int) and math.isfinite(p[k])
                                               for k in "xyz"):
            return None
        return tuple(p[k] for k in "xyz")

    # Attach offsets are ~9.4 m for the engine, ~12.2 m for each car. A few
    # metres of curve slack is normal; a pile of overlapping vehicles is not.
    positions = [xyz(m) for m in members]
    gaps = [math.dist(p, q) for p, q in zip(positions, positions[1:]) if p and q]
    measured["gapsMetres"] = [round(x, 2) for x in gaps]
    _check(checks, "consist.spacing", len(gaps) == len(expected) - 1
           and all(17.0 <= d <= 28.0 for d in gaps)
           and all(math.dist(p, q) >= 17.0 for i, p in enumerate(positions) for q in positions[:i]),
           f"adjacent centres (m): {measured['gapsMetres']}")
    _check(checks, "consist.track", all(m.get("onTrack") is True and m.get("parked") is False
                                      for m in members), "all members must be on track and unparked")

    # ---- 4. there was rail, and the run used it ---------------------------
    track = report.get("track") or {}
    nodes = track.get("trainTrackNodes") or 0
    anchor = parse_entity(track.get("anchor"))
    target = parse_entity(track.get("target"))
    run_distance = track.get("runDistance") or 0.0
    measured["track"] = {"nodes": nodes, "anchor": anchor, "target": target,
                         "runDistance": run_distance}
    _check(checks, "track.rail", nodes >= 2,
           f"{nodes} TrainTrack node(s) exist" if nodes >= 2
           else f"{nodes} TrainTrack node(s) — there is no rail to run on (run `testcity.py rail`)")
    _check(checks, "track.anchored", anchor is not None and target is not None
           and anchor != target and float(run_distance) > 0.0,
           f"anchored on {anchor}, aimed at {target}, {float(run_distance):.1f} m apart"
           if anchor is not None and target is not None and anchor != target and float(run_distance) > 0.0
           else f"anchor={anchor} target={target} distance={run_distance} — the run had no rail to aim at")

    # ---- 5. the complete series from the same entity -----------------------
    samples = report.get("samples") or []
    if not _check(checks, "samples.count", len(samples) == SAMPLE_COUNT,
                  f"{len(samples)} sample(s), expected {SAMPLE_COUNT}"):
        return _result(checks, measured)

    a, b = samples[0], samples[-1]
    ea, eb = parse_entity(a), parse_entity(b)
    measured["entity"] = {"t0": ea, "t1": eb}
    _check(checks, "samples.sameEntity", ea is not None and all(parse_entity(s) == ea for s in samples),
           f"sample identities: {[parse_entity(s) for s in samples]}" if ea == eb
           else f"entity changed {ea} -> {eb} (lost or respawned)")
    # Existence across EVERY sample, not just the ends: a train that vanished in the
    # middle and came back is not continuous, and checking the endpoints would miss it.
    missing = [i for i, s in enumerate(samples) if s.get("exists") is not True]
    _check(checks, "samples.layout", all(s.get("prefab") == expected[0]
           and s.get("layoutLength") == len(expected) for s in samples),
           "engine and layout length must match at every sample")
    _check(checks, "samples.exists", not missing,
           "entity present at every sample" if not missing
           else f"entity missing at sample(s) {missing}")
    _check(checks, "samples.isTheController", ea is not None and ctrl_id is not None and ea == ctrl_id,
           f"sampled entity is the controller {ctrl_id}" if ea == ctrl_id
           else f"sampled {ea}, but the consist controller is {ctrl_id}")

    # The samples must be separated by real simulation ticks.  Without this a
    # reply whose two samples share a frame can claim any displacement it likes:
    # the interval is zero, so no speed can be implausible.
    fa, fb = a.get("frame"), b.get("frame")
    ticks = fb - fa if isinstance(fa, int) and isinstance(fb, int) else None
    measured["simFrames"] = ticks
    frames = [s.get("frame") for s in samples]
    _check(checks, "samples.ticks", all(type(f) is int and f >= 0 for f in frames)
           and all(y - x >= MIN_SAMPLE_TICKS for x, y in zip(frames, frames[1:])),
           f"simulation frames {frames}, minimum interval {MIN_SAMPLE_TICKS}")

    # ---- 6. it was aimed, on rails, under power, not parked or placed -----
    parked = any(s.get("parked") is not False for s in samples)
    _check(checks, "state.notParked", not parked,
           "not parked at any sample" if not parked
           else "ParkedTrain present (a parked train is not a run)")

    # A train with no target does not sit still — `TransportTrainAISystem.Tick`
    # returns it to a depot or deletes it — so no-target samples mean the run
    # observed something other than the aimed train.
    aimed = [s for s in samples if s.get("hasTarget") is True
             and parse_entity(s.get("target")) == target and (s.get("pathLength") or 0) > 0]
    _check(checks, "state.aimed", len(aimed) == len(samples),
           "every sample had a target" if len(aimed) == len(samples)
           else f"{len(aimed)}/{len(samples)} samples had a target (an unaimed train un-spawns)")

    # The lane is the honest test of "on the rails": a train whose TrainCurrentLane
    # front is null is not occupying track, whatever its transform says.
    lanes = [parse_entity(s.get("frontLane")) for s in samples]
    on_rails = [i for i in lanes if i is not None]
    _check(checks, "state.onRails", len(on_rails) == len(samples),
           f"{len(on_rails)}/{len(samples)} samples stood on a track lane"
           if on_rails else "no sample had a track lane; the train was not on the rails")

    # ---- 7. the declared claim matches who owns the train ----------------
    service = report.get("service") or {}
    mode = service.get("mode")
    measured["serviceMode"] = mode
    declared = _check(checks, "service.declared", mode in MODES,
                      f"service mode {mode!r}" if mode in MODES
                      else f"service mode {mode!r} is not one of {MODES} — a placed object is not a run")
    owner = parse_entity(service.get("owner"))
    _check(checks, "service.owner", declared and owner is not None and owner not in ids
           and service.get("ownerIsSelf") is False and service.get("ownerIsDepot") is False
           and service.get("ownerPrefab") == "TrainStationTerminus01"
           and service.get("controlled") is True and service.get("dispatched") is False
           and service.get("hasCurrentRoute") is False,
           f"controlled fixture with a station home, no dispatch or route: {service}")

    # ---- 8. it moved, and the movement is a train's, not a teleport's ----
    if any(xyz(s) is None for s in samples):
        _check(checks, "motion.measured", False, "missing or invalid sample position")
        return _result(checks, measured)
    # The final layout must be the one we sampled, not an independently
    # plausible train elsewhere on the loop. The mod reports one tick later.
    _check(checks, "samples.finalPose", bool(positions) and positions[0] is not None
           and math.dist(positions[0], xyz(b)) < 1.0, "final controller pose vs last sample (<1 m)")
    pa, pb = a["position"], b["position"]
    try:
        dx = float(pb["x"]) - float(pa["x"])
        dy = float(pb["y"]) - float(pa["y"])
        dz = float(pb["z"]) - float(pa["z"])
    except (KeyError, TypeError, ValueError):
        _check(checks, "motion.measured", False, "no position pair in the samples")
        return _result(checks, measured)

    dist = (dx * dx + dy * dy + dz * dz) ** 0.5
    measured["deltaMetres"] = round(dist, 3)
    _check(checks, "motion.measured", True, f"displacement {dist:.2f} m")

    moved = dist >= min_displacement_m
    _check(checks, "motion.displacement", moved,
           f"displacement {dist:.2f} m >= {min_displacement_m:.1f} m" if moved
           else f"displacement {dist:.2f} m < {min_displacement_m:.1f} m (stationary)")

    speed = float(report.get("trainMaxSpeed") or 0.0)
    accel = float(report.get("trainAcceleration") or 0.0)
    odos = [s.get("odometer") for s in samples]
    speeds = [s.get("speed") for s in samples]
    powered = (all(type(v) in (float, int) and math.isfinite(v) and v >= 0 for v in odos + speeds)
               and all(x <= y for x, y in zip(odos, odos[1:]))
               and odos[-1] - odos[0] >= min_displacement_m
               and 0 < max(speeds) <= speed * 1.05)
    _check(checks, "motion.power", powered, f"speed readings {speeds}, odometer {odos}")
    if powered and all(type(f) is int for f in frames):
        # Checking only endpoints lets an intermediate teleport out and back pass.
        steps = [math.dist(xyz(s), xyz(t)) for s, t in zip(samples, samples[1:])]
        _check(checks, "motion.intervals", all(
            max(step, odos[i+1] - odos[i]) <=
            speed * (frames[i+1] - frames[i]) / SIM_FRAMES_PER_SECOND * 1.05
            for i, step in enumerate(steps)), f"step distances (m): {steps}")
    if not isinstance(ticks, int) or ticks <= 0 or not (0 < speed < math.inf and 0 < accel < math.inf):
        _check(checks, "motion.notTeleport", False,
               f"cannot bound the motion (ticks={ticks}, top speed={speed} m/s)")
    else:
        seconds = ticks / SIM_FRAMES_PER_SECOND
        cap = max_distance_m(speed, accel, seconds)
        cap *= physics_slack
        measured["seconds"] = round(seconds, 3)
        measured["physicsCapMetres"] = round(cap, 2)
        implied = dist / seconds
        measured["impliedSpeed"] = round(implied, 3)
        _check(checks, "motion.notTeleport", dist <= cap,
               f"{dist:.1f} m in {seconds:.2f} s is within the {cap:.1f} m a train from "
               f"rest at {accel:g} m/s² can cover" if dist <= cap
               else f"{dist:.1f} m in {seconds:.2f} s exceeds the {cap:.1f} m a train from "
                    f"rest at {accel:g} m/s² can cover (implied {implied:.1f} m/s) — teleport")

    return _result(checks, measured)


def describe(verdict: dict) -> str:
    """One-line-per-check rendering for a terminal or a log."""
    lines = []
    for c in verdict["checks"]:
        lines.append(("  ok   " if c["ok"] else "  FAIL ") + f"{c['id']}: {c['detail']}")
    if verdict["measured"]:
        lines.append("  measured: " + json.dumps(verdict["measured"], sort_keys=True, default=str))
    lines.append("  VERDICT: " + ("PASS" if verdict["ok"] else "FAIL"))
    return "\n".join(lines)
