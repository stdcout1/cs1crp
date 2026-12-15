"""Pin the consist acceptance judgement against the evidence it must reject.

The bug this file exists for: `ConsistSystem` used to report `moved` when a
train's world position differed by 0.5 m between two samples.  On the first live
run that reported a **stationary vanilla `NA_TrainPassengerEngine01`** as a
success, because the check never asked which prefab moved, whether it had a
consist, or whether it was parked.  Every test below is one way that false
positive could come back.

Nothing here touches the game or the clock:
`consist_verdict.evaluate` is a pure function over the mod's JSON reply.
"""

import copy
import json
import sys
from pathlib import Path

import pytest

from consist_verdict import (
    ENGINE,
    SCHEMA,
    evaluate,
    expected_consist,
    max_distance_m,
    parse_entity,
)


def _report(**over):
    """A minimal *passing* reply, so each test can break exactly one thing."""
    expected = expected_consist()
    # `LayoutElement[0]` is the controller itself; members 1..n are the carriages.
    members = [{"index": 1234, "version": 3, "prefab": expected[0], "controller": 1234}]
    members += [
        {"index": 1000 + i, "version": 1, "prefab": name, "controller": 1234}
        for i, name in enumerate(expected[1:], start=1)
    ]
    for i, member in enumerate(members):
        member.update(controllerVersion=3, onTrack=True, parked=False,
                      position=dict(x=140.0, y=12.0, z=218.0 - 24 * i))
    report = {
        "schema": SCHEMA,
        "final": True,
        "stage": 99,
        "simFrame": 4400,
        "elapsedSimFrames": 600,
        "updates": 1400,
        "requestedPrefab": ENGINE,
        "trainMaxSpeed": 24.0,
        "trainAcceleration": 1.0,
        "service": {
            "mode": "controlled",
            "controlled": True,
            "dispatched": False,
            "owner": "77:3",
            "ownerPrefab": "TrainStationTerminus01",
            "hasCurrentRoute": False,
            "ownerIsSelf": False,
            "ownerIsDepot": False,
        },
        "track": {
            "trainTrackNodes": 12,
            "anchor": "88:1",
            "target": "94:1",
            "runDistance": 120.0,
        },
        "consist": {
            "controller": {"index": 1234, "version": 3, "prefab": ENGINE},
            "layoutLength": len(expected),
            "members": members,
        },
        # Four samples, three simulated seconds apart.
        "samples": [
            {
                "frame": 906,
                "index": 1234,
                "version": 3,
                "exists": True,
                "parked": False,
                "hasTarget": True,
                "frontLane": "Entity(501:1)",
                "position": {"x": 140.0, "y": 12.0, "z": 200.0},
                "speed": 0.0,
                "odometer": 0.0,
                "layoutLength": len(expected),
                "prefab": ENGINE,
            },
            {
                "frame": 1086,
                "index": 1234,
                "version": 3,
                "exists": True,
                "parked": False,
                "hasTarget": True,
                "frontLane": "Entity(501:1)",
                "position": {"x": 140.0, "y": 12.0, "z": 209.0},
                "speed": 3.0,
                "odometer": 9.0,
                "layoutLength": len(expected),
                "prefab": ENGINE,
            },
            {
                "frame": 1266,
                "index": 1234,
                "version": 3,
                "exists": True,
                "parked": False,
                "hasTarget": True,
                "frontLane": "Entity(502:1)",
                "position": {"x": 140.0, "y": 12.0, "z": 218.0},
                "speed": 6.0,
                "odometer": 18.0,
                "layoutLength": len(expected),
                "prefab": ENGINE,
            },
        ],
        "deltaMetres": 18.0,
        "deltaSimFrames": 540,
        "notes": "",
    }
    report["samples"].insert(0, dict(report["samples"][0], frame=726))
    for s in report["samples"]:
        s.update(target="94:1", pathLength=20)
    report.update(over)
    return report


def _failing(report):
    """Ids of the checks that failed."""
    return [c["id"] for c in evaluate(report)["checks"] if not c["ok"]]


# ---- the claim itself ------------------------------------------------------

def test_expected_consist_is_one_engine_six_coaches_one_cab():
    """The brief's consist, read from the reimport replay file, not retyped."""
    assert expected_consist() == [ENGINE] + ["GOMP36PHCoach"] * 6 + ["GOMP36PHCab"]


def test_passing_report_passes():
    verdict = evaluate(_report())
    assert verdict["ok"], verdict["reasons"]
    assert verdict["measured"]["deltaMetres"] == pytest.approx(18.0)
    assert verdict["measured"]["simFrames"] == 540


def test_every_check_is_named_and_belongs_to_one_rule():
    """A failure has to say *which* part of the claim broke."""
    ids = [c["id"] for c in evaluate(_report())["checks"]]
    assert len(ids) == len(set(ids))
    assert {"engine.requested", "consist.length", "consist.order", "consist.owned",
            "consist.unique", "track.rail", "track.anchored", "samples.count",
            "samples.sameEntity", "samples.exists", "samples.isTheController",
            "samples.ticks", "state.notParked", "state.aimed", "state.onRails",
            "service.declared", "service.owner", "motion.measured",
            "motion.displacement", "motion.notTeleport"} <= set(ids)


# ---- rejections: the false positives the old check allowed ------------------

def test_rejects_stationary_train():
    """The original bug: exists, sampled three times, never moved."""
    r = _report()
    for s in r["samples"][1:]:
        s["position"] = dict(r["samples"][0]["position"])
    assert "motion.displacement" in _failing(r)


def test_rejects_vanilla_train():
    """A vanilla stand-in has a different prefab, so it is not this port."""
    r = _report()
    r["consist"]["controller"]["prefab"] = "NA_TrainPassengerEngine01"
    assert "engine.requested" in _failing(r)


def test_rejects_missing_coaches():
    r = _report()
    r["consist"]["members"] = r["consist"]["members"][:4]
    r["consist"]["layoutLength"] = 4
    failed = _failing(r)
    assert "consist.length" in failed and "consist.order" in failed


def test_rejects_wrong_order():
    """Six coaches and one cab in the wrong order is a different consist."""
    r = _report()
    r["consist"]["members"] = [r["consist"]["members"][0]] + list(
        reversed(r["consist"]["members"][1:]))
    assert "consist.order" in _failing(r)


def test_rejects_carriage_owned_by_another_train():
    r = _report()
    r["consist"]["members"][2]["controller"] = 999
    assert "consist.owned" in _failing(r)


def test_rejects_duplicate_member_identity():
    """The same entity counted twice is two members of one train, not a consist."""
    r = _report()
    r["consist"]["members"][3]["index"] = r["consist"]["members"][2]["index"]
    assert "consist.unique" in _failing(r)


def test_rejects_layout_without_its_controller():
    """`LayoutElement[0]` of a multiple-unit train is the controller itself."""
    r = _report()
    r["consist"]["members"][0]["index"] = 4242
    assert "consist.unique" in _failing(r)


def test_rejects_parked_train():
    """A parked train sits in a depot; it has not run."""
    r = _report()
    r["samples"][0]["parked"] = True
    assert "state.notParked" in _failing(r)


def test_rejects_placed_object():
    r = _report()
    r["service"] = {"mode": "placed"}
    assert "service.declared" in _failing(r)


def test_rejects_unknown_service_mode():
    r = _report()
    r["service"] = {"mode": "teleported"}
    assert "service.declared" in _failing(r)


def test_rejects_controlled_mode_owned_by_a_depot():
    """The declaration is checkable, so it is not taken on trust."""
    r = _report()
    r["service"]["ownerIsDepot"] = True
    r["service"]["ownerIsSelf"] = False
    assert "service.owner" in _failing(r)


def test_rejects_dispatched_mode_without_a_depot():
    r = _report()
    r["service"] = {"mode": "dispatched", "owner": "1234:3",
                    "ownerIsSelf": True, "ownerIsDepot": False}
    assert "service.owner" in _failing(r)


def test_rejects_lost_entity():
    r = _report()
    r["samples"][1]["exists"] = False
    assert "samples.exists" in _failing(r)


def test_rejects_entity_replaced_between_samples():
    """Same index, new version: despawned and respawned, not continuous."""
    r = _report()
    r["samples"][-1]["version"] = 4
    assert "samples.sameEntity" in _failing(r)


def test_rejects_samples_of_a_different_entity():
    """Continuity of *some* entity is not evidence about the consist."""
    r = _report()
    for sample in r["samples"]:
        sample["index"] = 777
    assert "samples.isTheController" in _failing(r)


def test_rejects_samples_with_no_tick_interval():
    """Two samples at the same frame can claim any displacement they like."""
    r = _report()
    for s in r["samples"]:
        s["frame"] = 906
    failed = _failing(r)
    assert "samples.ticks" in failed


def test_rejects_teleport():
    """Moved far further than a train accelerating from rest can cover."""
    r = _report()
    r["samples"][0]["position"] = {"x": 0.0, "y": 12.0, "z": 0.0}
    r["samples"][-1]["position"] = {"x": 3000.0, "y": 12.0, "z": 0.0}
    failed = _failing(r)
    assert "motion.notTeleport" in failed


def test_rejects_snap_to_the_far_side_of_the_loop():
    """A snap over a long window must not pass just because it is slow on average.

    The previous check was `distance / seconds <= maxSpeed`, which accepts any
    displacement under 24 m/s of *average* speed — 144 m over a 6 s window.
    """
    r = _report()
    r["samples"][0]["position"] = {"x": 0.0, "y": 0.0, "z": 0.0}
    r["samples"][-1]["position"] = {"x": 0.0, "y": 0.0, "z": 100.0}
    failed = _failing(r)
    assert "motion.notTeleport" in failed
    # ... and the same displacement *is* plausible over a long enough window,
    # which is what keeps this check from rejecting a real run.
    slow = copy.deepcopy(r)
    slow["samples"][0]["frame"] = 0
    slow["samples"][-1]["frame"] = 60 * 60
    assert "motion.notTeleport" not in _failing(slow)


def test_rejects_unfinished_run():
    r = _report(final=False, stage=42)
    assert _failing(r) == ["run.final"]


def test_rejects_legacy_report_schema():
    """The pre-fix reply: `moved` true, a route, no per-sample lane evidence."""
    legacy = {"final": True, "stage": 99, "moved": True, "deltaMetres": 42.0,
              "samplePrefab": "NA_TrainPassengerEngine01",
              "route": {"waypoints": 13, "waypointsConnected": 13}}
    failed = _failing(legacy)
    assert "schema.current" in failed


def test_rejects_current_schema_without_a_version_tag():
    r = _report()
    del r["schema"]
    assert "schema.current" in _failing(r)


def test_rejects_single_sample():
    r = _report()
    r["samples"] = r["samples"][:1]
    assert "samples.count" in _failing(r)


def test_rejects_missing_position():
    r = _report()
    del r["samples"][-1]["position"]
    assert "motion.measured" in _failing(r)


def _captured(run):
    path = Path(__file__).parent / "fixtures" / f"go-motion-{run}.json"
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.mark.parametrize("run,controller,distance", [(4, (272998, 7), 40.600), (5, (272563, 3), 42.243)])
def test_real_test_city_runs(run, controller, distance):
    reply = _captured(run)
    result = evaluate(reply)
    assert result["ok"], result["reasons"]
    measured = result["measured"]
    assert measured["entity"]["t0"] == measured["entity"]["t1"] == controller
    assert measured["deltaMetres"] == pytest.approx(distance, abs=0.002)
    assert measured["simFrames"] == 540 and measured["seconds"] == 9
    assert len(measured["gapsMetres"]) == 7


@pytest.mark.parametrize("mutation,rule", [
    (lambda r: r["samples"].pop(1), "samples.count"),
    (lambda r: r["samples"][1].update(frame=r["samples"][0]["frame"] + 1), "samples.ticks"),
    (lambda r: r["samples"][1].update(target="Entity(1:1)"), "state.aimed"),
    (lambda r: r["samples"][1].update(pathLength=0), "state.aimed"),
    (lambda r: r["samples"][1].update(prefab="NA_TrainPassengerEngine01"), "samples.layout"),
    (lambda r: r["samples"][1].update(odometer=0), "motion.power"),
    (lambda r: r["samples"][1]["position"].update(x=999), "motion.intervals"),
    (lambda r: r["samples"][-1]["position"].update(y=510), "samples.finalPose"),
    (lambda r: r["consist"]["members"][1].update(controllerVersion=2), "consist.owned"),
    (lambda r: r["consist"]["members"][1].update(onTrack=False), "consist.track"),
    (lambda r: r["consist"]["members"][1].update(position=r["consist"]["members"][0]["position"]),
     "consist.spacing"),
    (lambda r: r["service"].update(hasCurrentRoute=True), "service.owner"),
])
def test_mutations_of_a_real_response(mutation, rule):
    reply = _captured(5)
    mutation(reply)
    assert rule in _failing(reply)


# ---- rail, anchoring and aim ---------------------------------------------

def test_rejects_a_city_with_no_rail():
    r = _report()
    r["track"]["trainTrackNodes"] = 0
    r["track"]["anchor"] = "none"
    r["track"]["target"] = "none"
    failed = _failing(r)
    assert "track.rail" in failed and "track.anchored" in failed


def test_rejects_anchor_and_target_being_the_same_node():
    """Aim at where you are is not a run."""
    r = _report()
    r["track"]["target"] = r["track"]["anchor"]
    assert "track.anchored" in _failing(r)


def test_rejects_a_train_without_a_target():
    """An unaimed train does not stand still; the AI sends it back to a depot."""
    r = _report()
    r["samples"][1]["hasTarget"] = False
    assert "state.aimed" in _failing(r)


def test_rejects_a_train_that_was_never_on_a_lane():
    """A transform that moved while on no lane is a slide, not a run."""
    r = _report()
    for s in r["samples"]:
        s["frontLane"] = "none"
    assert "state.onRails" in _failing(r)


# ---- the physics bound itself --------------------------------------------

@pytest.mark.parametrize("speed,accel,seconds,expected", [
    (24.0, 1.0, 0.0, 0.0),        # no time, no distance
    (24.0, 1.0, 3.0, 4.5),        # acceleration-limited
    (24.0, 1.0, 24.0, 288.0),     # still acceleration-limited (t_reach = 24 s)
    (24.0, 1.0, 48.0, 864.0),     # speed-limited: 24*48 - 0.5*24*24
    (0.0, 1.0, 6.0, 0.0),         # an immobile prefab can never have moved
    (24.0, 0.0, 10.0, 240.0),     # no acceleration data: fall back to speed
])
def test_max_distance_is_acceleration_limited_then_speed_limited(speed, accel, seconds, expected):
    assert max_distance_m(speed, accel, seconds) == pytest.approx(expected)


def test_physics_bound_rejects_a_fast_snap_but_allows_a_long_run():
    """The bound must not be so tight that a real 24 m/s train over 60 s fails."""
    assert max_distance_m(24.0, 1.0, 6.0) < 20.0
    assert max_distance_m(24.0, 1.0, 60.0) > 1000.0


# ---- entity identity -------------------------------------------------------

@pytest.mark.parametrize("value,expected", [
    ("1234:3", (1234, 3)),
    ("Entity(1234:3)", (1234, 3)),
    ("1234/3", (1234, 3)),
    ({"index": 7, "version": 2}, (7, 2)),
    ({"index": 7}, None),
    (None, None),
    ("none", None),
    ("", None),
])
def test_parse_entity(value, expected):
    assert parse_entity(value) == expected


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
