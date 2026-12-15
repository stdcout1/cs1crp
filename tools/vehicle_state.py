#!/usr/bin/env python3
"""Declarative state for a NEW ported vehicle: preflight, apply, then verify.

Why this exists
---------------
Five lanes are importing new vehicles at once (four buses and the TTC T1), and
each one needs the same three small things after the official import:

  1. a written-down statement of what the deployed prefab is supposed to be,
  2. a way to apply the parts the importer does not carry over (bone roles,
     stats, the consist), and
  3. a way to read the RESULT back from somewhere other than the write request.

`tools/asset_reimport.py` already does (2) and (3) for `GOMP36PH`, but its state
file was *recorded* from a live prefab and its replay is hard-wired to that
asset's shape (`enginePrefab`, `meshes`, one carriage list, GO-specific mesh
naming). This module is the shared baseline for NEW assets, where there is no
"before" to record: the state is authored by the lane that owns the model, from
the CS1 source (`out/recon/<Package>/manifest.json`) and the archetype notes in
`docs/PORT-ARCHETYPES.md`.

The contract (`ports/<Name>.state.json`, NEW assets only)
--------------------------------------------------------
    {
      "asset":  "TTCT1",                     # folder ProjectFiles/TTCT1, prefab name
      "preset": "ExistingPrefab",            # the only preset this tool applies
      "template": "MetroRusichx5",           # vanilla prefab the import cloned
      "prefabType": "MultipleUnitTrainFrontPrefab",
      "fields": {                            # exact field or component path -> value
        "m_MaxSpeed": 72,
        "m_Acceleration": 1,
        "m_Braking": 2,
        "m_EnergyType": "Electricity",
        "m_TrackType": "Subway",
        "m_AddReversedEndCarriage": false,
        "PublicTransport.m_TransportType": "Subway",
        "PublicTransport.m_PassengerCapacity": 84
      },
      "boneRoles": {                         # EXACT exported bone name -> BoneType
        "TTCT1_RootBone": "None",
        "TTCT1_BogieFront": "TrainBogie",
        "TTCT1_BogieRear": "TrainBogie",
        "TTCT1_WalkwayRear": "VehicleConnection"
      },
      "carriages": [                          # optional; train fronts only
        {"m_Carriage": "TTCT1Coach", "m_MinCount": 2, "m_MaxCount": 2,
         "m_Direction": "Random"}
      ],
      "source": {...}, "notes": "..."        # optional metadata, never written
    }

`fields` keys are the SAME path grammar `/prefab/set` speaks: a bare name is a
field on the prefab class, `<ComponentType>.<field>` is a field on one of its
components (`BridgeWorld.cs:194` `Root`). Array selectors (`[0]`, `[name=X]`)
are deliberately refused: arrays are expressed as `carriages` only, because an
array write is the one thing that can silently leave inherited entries behind.

Deliberately no entity indexes. A carriage is named by its prefab NAME; the
bridge resolves the entity (`Convert`: string -> `PrefabBase` via
`RequirePrefab`). An index recorded from one session is meaningless in the next.

What `verify` reads, and why it can fail
----------------------------------------
`apply` posts `/prefab/set` and gets `{"ok": true}` back -- which is a statement
about the in-memory object, not about the file, the rig, or the consist the
engine derived. So `verify` never trusts that reply. It re-reads, from scratch:

  * the `.Prefab` TEXT the engine SAVED (parsed with `tools/prefabcheck.py`'s
    readers, a different implementation from the writer), and
  * the FBX on disk (triangle count, vertex count, bounds, bone names), and
  * optionally the ECS buffer, which the engine derives in
    `MultipleUnitTrainFrontPrefab.LateInitialize` and which `/prefab/set`
    cannot write at all.

The ECS buffer is the strongest evidence in the whole file: `apply` does not
create it, so a matching buffer cannot be an echo of the request. Its exact
expected length is `len(carriages) + (1 if m_AddReversedEndCarriage else 0)` --
that trailing `Reversed` element is `MultipleUnitTrainFrontPrefab.cs:53-56`
appending a copy of the engine itself, which is what made GOMP36PH ride at both
ends of its own train.

Fail-closed rules (all of these are errors, never warnings)
----------------------------------------------------------
  * wrong class: the deployed `$type` is not `prefabType`. `/prefab/set` cannot
    change a class, so the answer is a re-import against the right template.
  * missing asset: no deployed prefab for the name -> the import never ran.
  * untyped bones: a bone in the deployed rig has role `None` while the state
    says otherwise, or the state does not name it at all.
  * wrong track / transport / stats: compared to the declared value.
  * mismatched or reversed coach: count, member name (resolved through the
    `.Prefab.cid` sidecar), min/max, and direction all have to agree.
  * a template that carries MORE carriage entries than the state declares:
    `/prefab/set` can only append (`BridgeWorld.cs:288-310`), so shrinking would
    silently keep an inherited entry. The tool refuses instead of pretending.
  * a template whose `m_Carriages` is null: `[0]` cannot append to a null array
    (`SelectWriteIndex` dereferences the list first). Refused.

Guards that are not about the prefab
------------------------------------
  * `apply` will not write unless the loaded city is the pinned test city.
    `tools/live_shot.py:101` `require_test_city` is the same guard the screenshot
    path uses, and an UNKNOWN city (no `Starting game from` in SceneFlow.log)
    refuses too: "probably fine" is how the operator's cities get loaded.
  * no import, no stop/start, no `/object/*`, no file deletion: this module is a
    prefab writer and cannot remove anything. `tests/test_vehicle_state.py`
    pins that by reading this file's own source.
  * refuses assets with a RECORDED old-contract state (`enginePrefab`), i.e. the
    GO family: `tools/asset_reimport.py` owns those and must keep working.

Usage
-----
    python tools/vehicle_state.py preflight --name TTCT1          # folder + state only
    python tools/vehicle_state.py plan      --name TTCT1          # what would be set
    python tools/vehicle_state.py apply     --name TTCT1 --dry-run
    python tools/vehicle_state.py apply     --name TTCT1
    python tools/vehicle_state.py verify    --name TTCT1          # on-disk read-back
    python tools/vehicle_state.py verify    --name TTCT1 --live    # + ECS buffer
    python tools/vehicle_state.py run       --name TTCT1           # all of the above

Exit codes: 0 pass, 1 a check failed, 2 refused by a guard or bad arguments.
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, HERE)

import fbxbin            # noqa: E402  the offline FBX reader
import prefabcheck as pc  # noqa: E402  the deployed-.Prefab readers

PORTS = os.path.join(REPO, "ports")
PROJECTFILES = os.path.join(REPO, "ProjectFiles")
BRIDGE = os.environ.get("CS2_BRIDGE_BASE", "http://127.0.0.1:8787")
STATE_SUFFIX = ".state.json"

# Assets whose state file was RECORDED from a live prefab by
# tools/asset_reimport.py. Replaying this module's contract against them would
# wipe the recording, so they are refused by name as well as by shape.
RECORDED_ASSETS = ("GOMP36PH", "GOMP36PHCab", "GOMP36PHCoach", "GOMP36PHBikeCoach")

# Enum tables, transcribed from the installed Game.dll sources in the devkit
# corpus (Game.Prefabs/BoneType.cs, Game.Prefabs/TransportType.cs,
# Game.Net/TrackTypes.cs, Game.Vehicles/EnergyTypes.cs,
# Game.Vehicles/SizeClass.cs, Game.Prefabs/VehicleCarriageDirection.cs,
# Game.Prefabs/PublicTransportPurpose.cs). Numbers are positional, so they are
# listed in declaration order and pinned by tests against the corpus when it is
# present on the machine.
BONE_TYPES = [
    "None", "LookAtDirection", "WindTurbineRotation", "WindSpeedRotation",
    "RollingTire", "SteeringTire", "PoweredRotation", "TrafficBarrierDirection",
    "SuspensionMovement", "SteeringRotation", "SuspensionRotation",
    "FixedRotation", "FixedTire", "DebugMovement", "VehicleConnection",
    "TrainBogie", "RollingRotation", "PropellerRotation", "LookAtRotation",
    "LookAtAim", "PropellerAngle", "PantographRotation", "SteeringSuspension",
    "LengthwiseLookAtRotation", "WorkingRotation", "OperatingRotation",
    "TimeRotation", "LookAtMovementX", "LookAtMovementY", "LookAtMovementZ",
    "LookAtRotationSide", "RotationXFromMovementY", "ScaledMovement",
    "LookAtAimForward", "ScaledRotation", "PlaybackLayer0", "PlaybackLayer1",
    "PlaybackLayer2", "PlaybackLayer3", "PlaybackLayer4", "PlaybackLayer5",
    "PlaybackLayer6", "PlaybackLayer7", "LengthwiseWorkingRotation",
]

ENUMS = {
    # name -> {member name: value}
    "BoneType": {n: i for i, n in enumerate(BONE_TYPES)},
    "TransportType": {"None": -1, "Bus": 0, "Train": 1, "Taxi": 2, "Tram": 3,
                      "Ship": 4, "Post": 5, "Helicopter": 6, "Airplane": 7,
                      "Subway": 8, "Rocket": 9, "Work": 10, "Ferry": 11,
                      "Bicycle": 12, "Car": 13},
    "TrackTypes": {"None": 0, "Train": 1, "Tram": 2, "Subway": 4},
    "EnergyTypes": {"None": 0, "Fuel": 1, "Electricity": 2,
                    "FuelAndElectricity": 3},
    "SizeClass": {"Small": 0, "Medium": 1, "Large": 2, "Undefined": 3},
    "VehicleCarriageDirection": {"Default": 0, "Reversed": 1, "Random": 2},
    "PublicTransportPurpose": {"TransportLine": 1, "Evacuation": 2,
                               "PrisonerTransport": 4, "Other": 8},
}

# Which enum a leaf field name holds. Used only to compare a declared enum NAME
# against the integer the serializer wrote.
ENUM_OF_FIELD = {
    "m_TrackType": "TrackTypes",
    "m_EnergyType": "EnergyTypes",
    "m_TransportType": "TransportType",
    "m_SizeClass": "SizeClass",
    "m_PurposeMask": "PublicTransportPurpose",
    "m_Purposes": "PublicTransportPurpose",
    "m_Direction": "VehicleCarriageDirection",
}

# Vehicle prefab classes this tool knows how to verify, and the family each one
# belongs to. The family decides which fields may be declared: a CarPrefab has
# no m_TrackType, and writing one would fail at the bridge with a reflection
# error that names nothing useful.
TRAIN_FAMILY = "train"
CAR_FAMILY = "car"
# A train prefab that has NO `VehicleCarriageElement` buffer of its own. Only the
# classes that add the buffer in GetPrefabComponents may be asked for one, and
# exactly two do: MultipleUnitTrainFrontPrefab.cs:35 and TrainEnginePrefab.cs:24.
# Both CAR classes add `TrainCarriageData` instead
# (MultipleUnitTrainCarPrefab.cs:13, TrainCarPrefab.cs:13).
TRAIN_CAR_TYPES = ("MultipleUnitTrainCarPrefab", "TrainCarPrefab")

PREFAB_FAMILIES = {
    "MultipleUnitTrainFrontPrefab": TRAIN_FAMILY,
    "MultipleUnitTrainCarPrefab": TRAIN_FAMILY,
    "TrainCarPrefab": TRAIN_FAMILY,
    "TrainEnginePrefab": TRAIN_FAMILY,
    "CarPrefab": CAR_FAMILY,
    "CarBasePrefab": CAR_FAMILY,
}

# Component path roots a state may address. `/prefab/set` resolves ANY component
# type by name (`BridgeWorld.cs:194` Root), so this list is not a limitation of
# the bridge -- it is the set this tool has read-back rules for. A root outside it
# is an error rather than an unverified write.
COMPONENT_PATHS = ("PublicTransport", "PublicTransportVehicleData",
                   "VehicleSideEffects", "ProceduralAnimationProperties",
                   "LodProperties", "ObjectGeometryData")

KNOWN_TOP_KEYS = {"asset", "preset", "template", "prefabType", "fields",
                  "boneRoles", "carriages", "source", "notes"}
CARRIAGE_KEYS = {"m_Carriage", "m_MinCount", "m_MaxCount", "m_Direction"}

# Range sanity, not physics: CS1 velocities are m/s and CS2 reads km/h, and the
# whole wave sits between 72 and 320 km/h. A value outside these bounds is a unit
# mistake (m/s written as km/h, or the other way round), not a fast bus.
MAX_SPEED_KMH = (10.0, 400.0)

# Below this, a speed is more likely CS1's m/s passed through unconverted than a
# deliberately slow vehicle: every vehicle in this wave reads CS1 m_maxSpeed 20.0
# (= 72 km/h) and the slowest thing on a CS1 road is a pedestrian. It is a WARNING
# because the range above is the only hard fact; a warning here still shows up in
# the report the parent reads before importing.
SPEED_MS_SLIP_KMH = 30.0
ACCEL_RANGE = (0.01, 100.0)
BRAKE_RANGE = (0.01, 100.0)

ABSENT = object()

# The subcommands. Kept as a module constant because the doc names them and a
# test compares the two: a command that is documented and not implemented (or the
# reverse) is the kind of drift a reader finds out about the hard way.
COMMANDS = ("preflight", "plan", "apply", "verify", "run", "template")


# ---------------------------------------------------------------------------
# small report, same shape as prefabcheck.Report so a reader of one can read
# the other
# ---------------------------------------------------------------------------

class Report:
    def __init__(self, subject: str):
        self.subject = subject
        self.findings = []
        self.facts = {}

    def add(self, level, code, message, **extra):
        self.findings.append({"level": level, "code": code, "message": message,
                              **extra})

    def error(self, code, message, **extra):
        self.add("ERROR", code, message, **extra)

    def warn(self, code, message, **extra):
        self.add("WARN", code, message, **extra)

    def info(self, code, message, **extra):
        self.add("INFO", code, message, **extra)

    @property
    def errors(self):
        return [f for f in self.findings if f["level"] == "ERROR"]

    @property
    def warnings(self):
        return [f for f in self.findings if f["level"] == "WARN"]

    @property
    def info_findings(self):
        """INFO-level notes: the things that are *expected* to be true.

        A note is not a pass. It exists so a caller can assert that a check
        looked and found the benign shape (a bus with no consist) rather than
        silently skipping it.
        """
        return [f for f in self.findings if f["level"] == "INFO"]

    @property
    def ok(self):
        return not self.errors

    def as_dict(self):
        return {"subject": self.subject, "ok": self.ok,
                "errors": len(self.errors), "warnings": len(self.warnings),
                "findings": self.findings, "facts": self.facts}


# ---------------------------------------------------------------------------
# paths and state
# ---------------------------------------------------------------------------

def check_name(name: str) -> str | None:
    """A name is a file stem, a folder name and a prefab name: keep it plain.

    `--name ../../x` would otherwise write `ports/../../x.verify.json`, which is
    outside the tree this tool is allowed to touch.
    """
    if not re.fullmatch(r"[A-Za-z0-9_]+", name or ""):
        return (f"asset name {name!r} must be plain ASCII letters/digits/underscore: it "
                f"is used as a file stem, a ProjectFiles folder name and a prefab name")
    return None


def state_path(name: str, ports: str = PORTS) -> str:
    return os.path.join(ports, name + STATE_SUFFIX)


def load_state(name: str, ports: str = PORTS) -> dict:
    path = state_path(name, ports)
    if not os.path.isfile(path):
        raise SystemExit(f"no state file {path}. Author ports/{name}"
                         f"{STATE_SUFFIX} first (contract in this module's docstring).")
    try:
        with open(path, encoding="utf-8") as fh:
            state = json.load(fh)
    except ValueError as exc:
        raise SystemExit(f"{path} is not JSON: {exc}")
    if not isinstance(state, dict):
        raise SystemExit(f"{path} must be a JSON object")
    return state


def asset_folder(name: str, projectfiles: str = PROJECTFILES) -> str:
    return os.path.join(projectfiles, name)


# ---------------------------------------------------------------------------
# reading the deployed text: component-scoped field reads
# ---------------------------------------------------------------------------

def _brace_block(text: str, open_at: int):
    """The balanced `{...}` starting at open_at, string-aware. None if unbalanced."""
    depth = 0
    i = open_at
    in_str = False
    esc = False
    while i < len(text):
        ch = text[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
        elif ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[open_at:i + 1]
        i += 1
    return None


def component_block(text: str, type_name: str):
    """The serialized block of component `type_name` in a `.Prefab`, or None.

    Components are written as `{"$id":..,"$type":"1|Game.Prefabs.X, Game",
    "name":"X","active":true,...}`, so the object opens at the last `{` before
    its `"name"` -- nothing nested is emitted before that point. If the layout
    ever changes, this returns None or a too-large block and the field read comes
    back ABSENT, which FAILS the check. It cannot make a wrong prefab pass.
    """
    for m in re.finditer(r'"name"\s*:\s*"%s"' % re.escape(type_name), text):
        start = text.rfind("{", 0, m.start())
        if start < 0:
            continue
        block = _brace_block(text, start)
        if block and re.search(r'"\$type"', block[:300]):
            return block
    return None


def component_names(text: str):
    """Every component type name declared on this prefab, in file order."""
    return [m.group(1) for m in re.finditer(
        r'"\$type"\s*:\s*"?\d+\|Game\.Prefabs\.(\w+),', text)]


def _components_span(text: str):
    """(start, end) of the `components` array in a `.Prefab`, or None.

    Everything inside it belongs to some ComponentBase; the prefab's OWN fields
    (m_MaxSpeed, m_Carriages, ...) are serialized after it. A bare path in the
    state addresses the prefab, so a field that only exists inside this span is
    a path the bridge will refuse (`FindField` walks the prefab hierarchy).
    """
    m = re.search(r'"components"\s*:\s*\{', text)
    if not m:
        return None
    block = _brace_block(text, m.end() - 1)
    return (m.end() - 1, m.end() - 1 + len(block)) if block else None


def owns_field(text: str, name: str) -> bool:
    """True when `name` is a field on the PREFAB (not inside a component block)."""
    span = _components_span(text)
    for m in re.finditer(r'"%s"\s*:' % re.escape(name), text):
        if span is None or not (span[0] <= m.start() < span[1]):
            return True
    return False


def read_field(text: str, path: str, declared):
    """Read the deployed value of `path` as the type the state declares.

    Returns ABSENT when the path (or its component) is not in the file.
    `declared` picks the reader: bool for bools, dict for float2 vectors, a name
    from ENUM_OF_FIELD for enums, a number otherwise. Reading a bool with the
    number reader is how "false" and "absent" become the same answer, which is
    the trap `prefabcheck._bool_field` exists to avoid.
    """
    leaf = path.split(".")[-1]
    if "." in path:
        root = path.split(".", 1)[0]
        block = component_block(text, root)
        if block is None:
            return ABSENT
        text = block
    elif not owns_field(text, path):
        # A bare path addresses the PREFAB. `m_TransportType` exists in this file,
        # but inside PublicTransport -- and `/prefab/set` resolves a bare name
        # against the prefab hierarchy only (`FindField`), where it does not exist.
        return ABSENT

    if isinstance(declared, bool):
        v = pc._bool_field(text, leaf)
        return ABSENT if v is None else v
    if isinstance(declared, dict):
        v = pc._vec2(text, leaf)
        return ABSENT if v is None else v
    if isinstance(declared, str):
        table = ENUM_OF_FIELD.get(leaf)
        # `_enum_value`, not a member lookup: a [Flags] value may be declared as
        # `"TransportLine, Other"`, and a membership test against single names
        # would make the read-back of a value the plan just wrote come back ABSENT
        # -- a correct write reported as a missing field.
        if table is None or _enum_value(table, declared) is None:
            return ABSENT
        v = pc._field(text, leaf)
        # An enum is serialized as its numeric value; report it as an int so a
        # facts entry can never look like a float that happens to be 1.0.
        return ABSENT if v is None else int(v)
    if isinstance(declared, (int, float)):
        v = pc._all_fields(text, leaf)
        if not v:
            return ABSENT
        return v[0] if len(v) == 1 else tuple(v)
    return ABSENT


# Which enums a declaration may JOIN with commas -- a POLICY, not a mirror of the
# bridge. `Enum.Parse` accepts a comma list on any enum, [Flags] or not (probed
# against .NET: `Enum.Parse(typeof(DayOfWeek), "Monday,Tuesday")` does not throw),
# so refusing "Bus, Car" on TransportType is this tool's decision: a joined
# non-flags value parses to a number that is no member at all
# (`(TransportType)3`), which would reach the engine as a garbage vehicle class.
FLAG_ENUMS = {"PublicTransportPurpose"}


def _enum_value(table: str, name: str):
    """A declared enum value as the integer the engine would parse, or None.

    The accepted form is a BARE member name, exactly as spelled in the enum --
    also a POLICY. `Enum.Parse(t, s, true)` (`BridgeWorld.cs:351`) takes a bare
    name and nothing else in the shape we send: probed against .NET,
    `Enum.Parse(typeof(DayOfWeek), "Friday")` succeeds while BOTH
    `"DayOfWeek.Friday"` and `"System.DayOfWeek.Friday"` throw
    `Requested value ... was not found`. So a dotted declaration is refused here
    rather than stripped or sent: it is not a value the bridge would take.

    Comma-joined members are accepted for a [Flags] enum only (`FLAG_ENUMS`),
    where the members are OR-ed -- `m_Purposes` is [Flags]
    (`PublicTransportPurpose.cs:5`).
    """
    text = str(name).strip()
    if not text:
        return None
    parts = [p.strip() for p in text.split(",")]
    if any(not p for p in parts):
        return None
    if len(parts) > 1 and table not in FLAG_ENUMS:
        return None
    total = 0
    for part in parts:
        if "." in part:
            return None                  # not something Enum.Parse would take
        if part not in ENUMS[table]:
            return None
        total |= ENUMS[table][part]
    return total


def declared_number(path: str, value):
    """Normalise a declared scalar to a comparable number (enum name -> int)."""
    leaf = path.split(".")[-1]
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        table = ENUM_OF_FIELD.get(leaf)
        if table:
            v = _enum_value(table, value)
            return ABSENT if v is None else v
        return ABSENT
    return value


def _num_close(a, b, tol=1e-4) -> bool:
    try:
        return abs(float(a) - float(b)) <= tol * max(1.0, abs(float(b)))
    except (TypeError, ValueError):
        return False


def bounds_mismatch(got, want, tol=2e-3):
    """Which axes of a deployed `m_Bounds` disagree with the FBX AABB, in metres.

    Compares each axis as a whole INTERVAL, never endpoint by endpoint. The
    endpoint-wise `|x|` comparison this replaces had two defects, both visible in
    the real D4505 import:

      * an asymmetric mesh mirrored across x -- prefab `-1.705539 .. 1.70208287`
        against FBX `-1.702082977 .. 1.705538940` -- became `1.705539 ..
        1.70208287` against `1.702082977 .. 1.705538940`: a minimum larger than
        its own maximum, reported as a size error on BOTH corners of a correct
        import;
      * weirder boxes pass it: `|a| == |b|` whenever `a == -b`, so a prefab whose
        two x values are the FBX pair swapped round is accepted.

    The mirror is applied to the ONLINE INTERVAL (`-xMax .. -xMin`), which is what
    a mirrored export actually does, and only on **x**: a y or z flip is not a
    handedness choice, it is a mesh upside down or a vehicle facing the wrong way,
    and those must keep failing.

    Returns (bad_axis_labels, mirrored_axes); both empty means the box matches.
    """
    bad, mirrored = [], []
    for ax, axis in enumerate("xyz"):
        g_lo, g_hi = got[ax], got[3 + ax]
        w_lo, w_hi = want[ax], want[3 + ax]
        if _num_close(g_lo, w_lo, tol) and _num_close(g_hi, w_hi, tol):
            continue
        if ax == 0 and _num_close(g_lo, -w_hi, tol) and _num_close(g_hi, -w_lo, tol):
            mirrored.append(axis)
            continue
        bad.append(axis)
    return bad, mirrored


# ---------------------------------------------------------------------------
# offline facts: the folder's FBX files
# ---------------------------------------------------------------------------

def read_fbx_facts(path: str) -> dict:
    """triangles, vertices, bounds and bone names for one FBX. The only seam."""
    f = fbxbin.FbxFile.load(path)
    tris = verts = 0
    for g in f.geometries():
        v = g.first("Vertices")
        verts += len(v.props[0]) // 3 if v else 0
        p = g.first("PolygonVertexIndex")
        run = 0
        for i in (p.props[0] if p else []):
            run += 1
            if i < 0:
                tris += run - 2
                run = 0
    lo, hi = f.mesh_bounds()
    return {"tris": tris, "verts": verts, "bounds": (lo, hi), "bones": f.bones(),
            "path": path}


def lod_fbx_files(folder: str, asset: str):
    """[(label, path)] for LOD0 then every LODn, in level order."""
    out = []
    main = os.path.join(folder, asset + ".fbx")
    if os.path.isfile(main):
        out.append(("LOD0", main))
    for p in sorted(glob.glob(os.path.join(folder, asset + "_LOD*.fbx"))):
        m = re.search(r"_LOD(\d+)\.fbx$", p, re.I)
        if m:
            out.append((f"LOD{m.group(1)}", p))
    out.sort(key=lambda t: int(t[0][3:]))
    return out


def mesh_prefab_names(asset: str, lods):
    """The mesh prefab name per LOD, as the importer names them.

    `<Name> Mesh` for LOD0, `<Name>_LOD1 Mesh` above it -- measured on
    ImportedData/GOMP36PH, and the same names asset_reimport.py:604 looks for.
    """
    return {label: (f"{asset} Mesh" if label == "LOD0" else f"{asset}_{label} Mesh")
            for label, _ in lods}


# ---------------------------------------------------------------------------
# 1. preflight: the state on its own (no game, no import)
# ---------------------------------------------------------------------------

def check_schema(state: dict, name: str) -> Report:
    """Everything decidable from the state file alone."""
    rep = Report(name)
    unknown = set(state) - KNOWN_TOP_KEYS
    if unknown:
        rep.error("state.unknown_key",
                  f"unknown key(s) {sorted(unknown)}; the contract's keys are "
                  f"{sorted(KNOWN_TOP_KEYS)}. A misspelt `boneRoles` would "
                  f"otherwise apply nothing and look like a pass.")

    if state.get("asset") != name:
        rep.error("state.asset", f"asset is {state.get('asset')!r} but the file is "
                                 f"ports/{name}{STATE_SUFFIX}; they must be the same name")
    if state.get("preset") != "ExistingPrefab":
        rep.error("state.preset",
                  f"preset is {state.get('preset')!r}; this tool only applies "
                  f"ExistingPrefab. Cloning/duplicating a prefab is an import "
                  f"decision (AssetImportPanel), not a field write.")
    if not state.get("template"):
        rep.error("state.template", "template is missing; it names the vanilla "
                                    "prefab the import cloned, and verify needs it "
                                    "to explain a wrong class")
    elif state.get("template") == name:
        rep.error("state.template", "template equals asset: a prefab cannot be its "
                                    "own template")

    ptype = state.get("prefabType")
    family = PREFAB_FAMILIES.get(ptype or "")
    if family is None:
        rep.error("state.prefabType",
                  f"prefabType {ptype!r} is not one of {sorted(PREFAB_FAMILIES)}. "
                  f"/prefab/set cannot change a prefab's class, so this value is "
                  f"the import's job -- declare what the import produced.")

    fields = state.get("fields")
    if not isinstance(fields, dict) or not fields:
        rep.error("state.fields", "fields must be a non-empty object")
        fields = {}
    for path, value in fields.items():
        if not isinstance(path, str) or not path:
            rep.error("state.fields", f"field path {path!r} is not a string")
            continue
        if "[" in path or "]" in path:
            rep.error("state.fields.selector",
                      f"{path}: array selectors are refused. Declare consists with "
                      f"`carriages` and everything else as a scalar or float2; a "
                      f"raw `[n]` write is exactly how an inherited entry survives.")
        if path == "m_Carriages" or path.startswith("m_Carriages["):
            rep.error("state.fields.carriages",
                      "m_Carriages is declared in `fields`; use the `carriages` key "
                      "instead. The array is resized by this tool, and only there.")
        if isinstance(value, list):
            rep.error("state.fields.list",
                      f"{path}: list values are refused; no /prefab/set path can "
                      f"express a nested array safely")
        if isinstance(value, dict) and set(value) - {"x", "y"}:
            rep.error("state.fields.vector",
                      f"{path}: only float2 vectors (x, y) are supported, got keys "
                      f"{sorted(value)}")
        if "." in path and path.split(".", 1)[0] not in COMPONENT_PATHS:
            rep.error("state.fields.component",
                      f"{path}: this tool only addresses components it can read "
                      f"back: {sorted(COMPONENT_PATHS)}. Declaring another root "
                      f"would write a value nothing here verifies.")
        leaf = path.split(".")[-1]
        if leaf in ENUM_OF_FIELD and isinstance(value, str):
            table = ENUM_OF_FIELD[leaf]
            if _enum_value(table, value) is None:
                rep.error("state.fields.enum",
                          f"{path}: {value!r} is not a {table} member "
                          f"({sorted(ENUMS[table])}); a [Flags] value may join "
                          f"members with commas")
        if isinstance(value, bool):
            continue
        if isinstance(value, (int, float)):
            if leaf == "m_MaxSpeed" and not (MAX_SPEED_KMH[0] <= value <= MAX_SPEED_KMH[1]):
                rep.error("state.fields.speed",
                          f"{path}={value}: outside {MAX_SPEED_KMH} km/h. CS1 stores "
                          f"m/s and CS2 reads km/h (x3.6); this is the unit slip.")
            elif leaf == "m_MaxSpeed" and value < SPEED_MS_SLIP_KMH:
                rep.warn("state.fields.speed_unit",
                         f"{path}={value}: {value} km/h is below anything that drives "
                         f"on a CS1 road (the wave reads 20.0 m/s = 72 km/h). CS1 "
                         f"stores m/s and CS2 reads km/h; multiply by 3.6 before "
                         f"declaring it.")
            elif leaf == "m_Acceleration" and not (ACCEL_RANGE[0] <= value <= ACCEL_RANGE[1]):
                rep.error("state.fields.accel", f"{path}={value}: outside {ACCEL_RANGE}")
            elif leaf == "m_Braking" and not (BRAKE_RANGE[0] <= value <= BRAKE_RANGE[1]):
                rep.error("state.fields.brake", f"{path}={value}: outside {BRAKE_RANGE}")
            elif leaf == "m_PassengerCapacity" and not (value >= 1):
                rep.error("state.fields.capacity", f"{path}={value}: a passenger "
                                                   f"vehicle cannot seat zero")

    if family == TRAIN_FAMILY and "m_TrackType" not in fields:
        rep.warn("state.fields.track",
                 "no m_TrackType declared: the template's value is inherited. Say "
                 "which track the asset belongs on -- Train and Subway are both "
                 "legal values of the same field, so an inherited one is not "
                 "visible in the deployed file's shape.")
    if family == TRAIN_FAMILY and fields.get("m_TrackType") == "None":
        rep.error("state.fields.track", "m_TrackType None: a train on no track")
    if family == CAR_FAMILY and any(p.split(".")[-1] == "m_TrackType" for p in fields):
        rep.error("state.fields.track_class",
                  "a CarPrefab has no m_TrackType; the write would fail at the "
                  "bridge. A bus is a road vehicle -- pick the Bus template.")
    # m_Purposes is the field that decides whether a vehicle ever leaves the
    # depot: PublicTransport.cs:33 gates the transport-line dispatch on
    # `(m_Purposes & PublicTransportPurpose.TransportLine) != 0`, and the value
    # reaches ECS as `PublicTransportVehicleData.m_PurposeMask` (PublicTransport
    # .cs:62). The blueprint default is TransportLine (PublicTransport.cs:21), so
    # a bus imported over Bus03 inherits Evacuation and reports a healthy
    # m_TransportType while never being dispatched as a line. Undeclared is
    # therefore a WARNING for every passenger vehicle, not a silent inheritance.
    if "PublicTransportVehicleData.m_PurposeMask" in fields:
        # Derivable, not settable. `VehicleInitializeSystem` rebuilds this
        # component from `PublicTransport.m_Purposes` at registration
        # (PublicTransport.cs:62), so a write here is at best a value that
        # disappears on the next load -- and at worst it makes the report agree
        # with a mask the engine will never use.
        rep.error("state.fields.purpose_mask",
                  "PublicTransportVehicleData.m_PurposeMask is derived, not "
                  "declared: write PublicTransport.m_Purposes instead, and the "
                  "live check will compare the derived mask with it "
                  "(PublicTransport.cs:62).")
    purposes = fields.get("PublicTransport.m_Purposes")
    if purposes is None:
        rep.warn("state.fields.purposes",
                 "no PublicTransport.m_Purposes declared: the template's value is "
                 "inherited. An Evacuation or PrisonerTransport mask dispatches no "
                 "transport line at all (PublicTransport.cs:33), and the deployed "
                 "m_TransportType looks perfectly healthy while it happens.")
    elif isinstance(purposes, str) and _enum_value(
            "PublicTransportPurpose", purposes) is None:
        rep.error("state.fields.purposes",
                  f"PublicTransport.m_Purposes {purposes!r} is not a "
                  f"PublicTransportPurpose member; a transport line is "
                  f"'TransportLine' (= 1, PublicTransport.cs:33). Members may be "
                  f"joined with commas only because the enum is [Flags] "
                  f"(PublicTransportPurpose.cs:5), where 'TransportLine, Other' "
                  f"is the meaningful mask 9. Members must be BARE names: which "
                  f"is our policy, since Enum.Parse (BridgeWorld.cs:351) takes a "
                  f"bare 'Other' and throws on a dotted one.")
    elif isinstance(purposes, str) and not (
            _enum_value("PublicTransportPurpose", purposes)
            & ENUMS["PublicTransportPurpose"]["TransportLine"]):
        rep.warn("state.fields.purposes_dispatch",
                 f"PublicTransport.m_Purposes {purposes!r} has no TransportLine bit, "
                 f"so the engine never dispatches this prefab as a line vehicle "
                 f"(PublicTransport.cs:33). Correct for an evacuation or prisoner "
                 f"asset; wrong for a bus or a train.")
    tt = fields.get("PublicTransport.m_TransportType")
    if isinstance(tt, str):
        allowed = ({"Train", "Subway"} if family == TRAIN_FAMILY
                   else {"Bus"} if family == CAR_FAMILY else set())
        if allowed and tt not in allowed:
            rep.error("state.fields.transport_type",
                      f"PublicTransport.m_TransportType {tt!r} on a {ptype}. "
                      f"{sorted(allowed)} are the only values this family can "
                      f"dispatch as; a Train-typed bus never leaves the depot.")

    # ---- boneRoles --------------------------------------------------------
    roles = state.get("boneRoles")
    if roles is None:
        roles = {}
    if not isinstance(roles, dict):
        rep.error("state.boneRoles", "boneRoles must be an object of bone -> BoneType")
        roles = {}
    for bone, role in roles.items():
        if role not in ENUMS["BoneType"]:
            rep.error("state.boneRoles.enum",
                      f"{bone}: {role!r} is not a BoneType member. The full list is "
                      f"in Game.Prefabs/BoneType.cs; a typo here writes nothing.")
        if not isinstance(bone, str) or not bone:
            rep.error("state.boneRoles.name", f"bone name {bone!r} is not a string")

    # ---- carriages --------------------------------------------------------
    cars = state.get("carriages")
    if cars is not None:
        if not isinstance(cars, list):
            rep.error("state.carriages", "carriages must be a list")
            cars = []
        if family != TRAIN_FAMILY or ptype != "MultipleUnitTrainFrontPrefab":
            rep.error("state.carriages.class",
                      f"carriages declared on a {ptype}. Only a "
                      f"MultipleUnitTrainFrontPrefab carries a consist; a coach or "
                      f"a bus is a member, not a train.")
        for i, c in enumerate(cars):
            if not isinstance(c, dict):
                rep.error("state.carriages", f"carriages[{i}] is not an object")
                continue
            extra = set(c) - CARRIAGE_KEYS
            if extra:
                rep.error("state.carriages.extra_key",
                          f"carriages[{i}] has {sorted(extra)}. Allowed keys are "
                          f"{sorted(CARRIAGE_KEYS)}; an entity index recorded from "
                          f"one session is meaningless in the next, so a carriage "
                          f"is named, never indexed.")
            if not c.get("m_Carriage"):
                rep.error("state.carriages.member", f"carriages[{i}] has no m_Carriage name")
            if c.get("m_Direction") not in ENUMS["VehicleCarriageDirection"]:
                rep.error("state.carriages.direction",
                          f"carriages[{i}].m_Direction {c.get('m_Direction')!r} is not "
                          f"one of {sorted(ENUMS['VehicleCarriageDirection'])}")
            mn, mx = c.get("m_MinCount"), c.get("m_MaxCount")
            if not isinstance(mn, int) or not isinstance(mx, int):
                rep.error("state.carriages.count",
                          f"carriages[{i}] counts must be integers, got {mn!r}/{mx!r}")
            elif not (1 <= mn <= mx):
                rep.error("state.carriages.count",
                          f"carriages[{i}] has {mn}..{mx}; counts start at 1 and the "
                          f"minimum cannot exceed the maximum")
        if cars and ptype == "MultipleUnitTrainFrontPrefab" and \
                "m_AddReversedEndCarriage" not in fields:
            rep.error("state.carriages.reversed_tail",
                      "m_AddReversedEndCarriage is not declared. The template's "
                      "default is TRUE (MultipleUnitTrainFrontPrefab.cs:16), which "
                      "appends a reversed copy of the ENGINE as a tail carriage "
                      "(MultipleUnitTrainFrontPrefab.cs:53-56) -- that is how GOMP36PH "
                      "ended up at both ends of its own train. Declare it "
                      "explicitly: false for a "
                      "loco-hauled/multi-unit front that should not repeat, true if "
                      "you mean the engine at both ends.")
    return rep


def check_folder(state: dict, name: str, projectfiles: str = PROJECTFILES,
                 reader=read_fbx_facts) -> Report:
    """The state against the folder: name shape, FBX present, bones named right."""
    rep = Report(name)
    folder = asset_folder(name, projectfiles)
    rep.facts["assetFolder"] = folder
    # The name is checked BEFORE the folder: a name the importer would skip is the
    # more specific finding, and `ProjectFiles/<bad name>` may well not exist, which
    # would otherwise hide it behind "folder.missing".
    if not (name.isascii() and re.fullmatch(r"[A-Za-z0-9_]+", name)):
        rep.error("folder.name",
                  f"asset name {name!r} must be plain ASCII alphanumeric: the "
                  f"importer splits the name on '_' (AssetUtils.ParseName) and skips "
                  f"the folder with 0 root prefabs, no error")
    elif "_" in name:
        rep.error("folder.name.underscore", f"{name!r} contains '_'")
    if not os.path.isdir(folder):
        rep.error("folder.missing", f"{folder} does not exist")
        return rep

    lods = lod_fbx_files(folder, name)
    rep.facts["lodFbx"] = [(label, os.path.basename(p)) for label, p in lods]
    if not lods:
        rep.error("folder.fbx", f"no {name}.fbx in {folder}")
        return rep

    rig = {"bones": [], "lods": {}}
    for label, path in lods:
        try:
            facts = reader(path)
        except Exception as exc:                              # noqa: BLE001 - report
            rep.error("folder.fbx_unreadable", f"{os.path.basename(path)}: {exc}")
            continue
        rig["lods"][label] = facts
        rep.facts.setdefault("tris", {})[label] = facts["tris"]
        if label == "LOD0":
            rig["bones"] = list(facts["bones"])
    rigless = False
    if not rig["bones"] and "LOD0" in rig["lods"]:
        # A rig-less vehicle is legal (a plain prop-like car); roles must be empty.
        # Nothing below can say anything useful about bones that are not there, so
        # this stops here rather than also reporting every declared role as unknown.
        if state.get("boneRoles"):
            rep.error("folder.rig_missing",
                      f"{os.path.basename(lods[0][1])} exports no bones (no LimbNode "
                      f"models), but boneRoles declares "
                      f"{sorted(state['boneRoles'])}. A role cannot be applied to a "
                      f"bone that is not there.")
            rigless = True

    # LOD rigs must carry the same bones as LOD0, or a role applies to only part
    # of the chain and the vehicle deforms at one distance and not another.
    base = set(rig["bones"])
    for label, facts in rig["lods"].items():
        if label == "LOD0":
            continue
        diff = set(facts["bones"]) ^ base
        if diff:
            rep.error("folder.rig_drift",
                      f"{label} exports bones {sorted(diff)} that LOD0 does not "
                      f"({sorted(base)}). The importer writes one "
                      f"ProceduralAnimationProperties per mesh, so a role applied by "
                      f"name lands on LOD0 and silently not on this one.")

    if rigless:
        return rep
    declared = state.get("boneRoles") or {}
    missing = sorted(base - set(declared))
    if missing:
        rep.error("bones.untyped",
                  f"{missing} are exported by the FBX but have no role in the state. "
                  f"An unnamed bone is imported as BoneType.None and the engine then "
                  f"invents bogie offsets from the bounding box "
                  f"(VehicleInitializeSystem.cs:229-233). Name every bone, including "
                  f"the root, whose role is legitimately \"None\".")
    extra = sorted(set(declared) - base)
    if extra:
        rep.error("bones.unknown",
                  f"the state names {extra}, which the FBX does not export. The "
                  f"exact exported name is required -- the importer matches on it.")
    if not declared and base:
        rep.error("bones.empty", "boneRoles is empty for a rig with "
                                 f"{len(base)} bone(s): {sorted(base)}")
    return rep


def preflight(state: dict, name: str, projectfiles: str = PROJECTFILES,
              reader=read_fbx_facts) -> Report:
    """check_schema + check_folder, merged into one report."""
    a = check_schema(state, name)
    b = check_folder(state, name, projectfiles, reader)
    a.findings.extend(b.findings)
    a.facts.update(b.facts)
    return a


def check_not_recorded(name: str, ports: str = PORTS) -> Report:
    """Refuse an asset whose state belongs to tools/asset_reimport.py."""
    rep = Report(name)
    if name in RECORDED_ASSETS:
        rep.error("scope.recorded_asset",
                  f"{name} is recorded live by tools/asset_reimport.py "
                  f"(ports/{name}{STATE_SUFFIX} has the `enginePrefab` contract). "
                  f"That tool owns the GO family; this one is for NEW assets.")
        return rep
    path = state_path(name, ports)
    if os.path.isfile(path):
        try:
            with open(path, encoding="utf-8") as fh:
                old = json.load(fh)
        except (OSError, ValueError):
            old = {}
        if isinstance(old, dict) and "enginePrefab" in old:
            rep.error("scope.recorded_state",
                      f"{path} is a RECORDED state (it has `enginePrefab`). Replaying "
                      f"this module's contract would overwrite the recording; "
                      f"tools/asset_reimport.py is the owner of that shape.")
    return rep


# ---------------------------------------------------------------------------
# 2. plan: what to write, against the prefab that is actually deployed
# ---------------------------------------------------------------------------

def deployed_paths(name: str, imported: str):
    """(asset prefab path, {mesh prefab name: path}) under ImportedData."""
    asset = pc.find_prefab(name, imported)
    meshes = {label: path for label, path in pc.find_mesh_prefabs(name, imported)}
    return asset, meshes


def duplicate_lods(name: str, imported: str):
    """LOD labels that have more than one mesh `.Prefab` in the seed folder.

    `deployed_paths` builds `{label: path}`, so a second `LOD1 Mesh` file would
    silently replace the first in the dict and the geometry check would compare
    the FBX against a mesh that may not be the registered one -- the same stale
    re-import hazard as the asset prefab, one level down.
    """
    seen = {}
    for label, path in pc.find_mesh_prefabs(name, imported):
        seen.setdefault(label, []).append(path)
    return {label: paths for label, paths in seen.items() if len(paths) > 1}


def asset_candidates(name: str, imported: str):
    """Every non-mesh `.Prefab` in this asset's folder(s), sorted.

    `prefabcheck.find_prefab` sorts by size and returns the first, which is the
    right answer after exactly one import. It hides a STALE one: a re-import
    writes a new 32-hex filename beside the old, the game loads whichever the
    database last registered, and a size-ordered pick can certify the other
    file. So the caller lists them and refuses when there is more than one
    rather than guessing which is deployed.
    """
    out = []
    for d in pc._prefab_dirs(name, imported):
        for p in glob.glob(os.path.join(d, "*.Prefab")):
            base = os.path.basename(p)
            if " Mesh_" in base:
                continue
            if base.rsplit("_", 1)[0].lower() == name.lower():
                out.append(p)
        if out:
            break          # the first folder that holds any is the one
    return sorted(out)


def _read_text(path: str) -> str:
    with open(path, encoding="utf-8-sig", errors="replace") as fh:
        return fh.read()


def plan(name: str, state: dict, imported: str, lods=None,
         projectfiles: str = PROJECTFILES) -> dict:
    """The exact /prefab/set operations, or the reasons there are none.

    Returns {"ok", "errors", "notes", "asset": {"path", "ops"},
             "meshes": {mesh: {"path","ops"}}, "before": {...}}.
    `before` is the pre-write text digest of every file, reported as a fact so a
    reader can see that verify re-read a file this plan did not produce.
    """
    out = {"ok": False, "errors": [], "notes": [], "asset": None, "meshes": {},
           "before": {}}
    # The schema is re-checked here, not only in the CLI, because `plan` is also
    # called directly and its output is fed to `/prefab/set`. A declared enum the
    # bridge cannot parse (`Enum.Parse`, BridgeWorld.cs:351) would otherwise be
    # SENT and rejected in the game -- `apply_plan` runs no validation of its own.
    schema = check_schema(state, name)
    if not schema.ok:
        out["errors"].extend(f["message"] for f in schema.errors)
        return out
    asset_text_path, mesh_paths = deployed_paths(name, imported)
    if not asset_text_path:
        out["errors"].append(
            f"no deployed prefab under {imported} for {name}. The import has not "
            f"run (or ran against a different name); /prefab/set would fail at "
            f"RequirePrefab.")
        return out
    dupe_lods = duplicate_lods(name, imported)
    if dupe_lods:
        out["errors"].append(
            f"more than one mesh prefab for {sorted(dupe_lods)}: "
            f"{ {k: [os.path.basename(p) for p in v] for k, v in dupe_lods.items()} }. "
            f"Writing one of them leaves the rig check on whichever the reader "
            f"picked. Delete the stale import first.")
        return out
    cands = asset_candidates(name, imported)
    if len(cands) > 1:
        out["errors"].append(
            f"{len(cands)} prefab files in {os.path.dirname(asset_text_path)} are "
            f"named {name} ({[os.path.basename(c) for c in cands]}). Only one is "
            f"loaded, the file name cannot say which, and writing the other one "
            f"would edit a prefab the game never registered. Delete the stale "
            f"import (or re-import into a clean seed folder) first.")
        return out
    text = _read_text(asset_text_path)
    # The PREFAB name is the asset name; the FILE is `<Name>_<32hex>.Prefab`
    # (measured in ImportedData/GOMP36PH). /prefab/set takes the prefab name, so
    # passing the file name would address nothing.
    out["asset"] = {"path": asset_text_path, "prefab": name, "ops": []}
    out["before"][os.path.basename(asset_text_path)] = _digest(text)
    out["facts"] = {"assetPrefab": os.path.basename(asset_text_path),
                    "prefabType": pc._top_type(text)}

    # ---- the class cannot be changed here -------------------------------
    got_type = (pc._top_type(text) or "").split(",")[0].strip().split(".")[-1]
    want_type = state.get("prefabType")
    out["facts"]["deployedClass"] = got_type
    if got_type != want_type:
        out["errors"].append(
            f"the deployed prefab is a {got_type} but the state declares "
            f"{want_type}. /prefab/set can only set FIELDS on the object that "
            f"exists (it cannot change a class -- see TODO.md), so the fix is an "
            f"import against the right template. Declared template: "
            f"{state.get('template')!r}.")
        return out

    # ---- every declared path must exist on THIS prefab -------------------
    components = set(component_names(text))
    own_and_comp = text
    for path in (state.get("fields") or {}):
        root = path.split(".", 1)[0]
        if "." in path:
            if root not in components:
                out["errors"].append(
                    f"{path}: {root} is not a component of the deployed "
                    f"{got_type} (it has {sorted(components)}). The write would fail "
                    f"at the bridge with \"has no field\".")
        elif not owns_field(own_and_comp, root):
            out["errors"].append(
                f"{path}: the deployed {got_type} has no field {root!r}. Typos are "
                f"cheap to catch here and expensive to read out of a bridge reply.")

    if out["errors"]:
        return out

    # ---- fields ----------------------------------------------------------
    for path, value in (state.get("fields") or {}).items():
        out["asset"]["ops"].append({"path": path, "value": value, "why": "declared field"})

    # ---- carriages: count, resize policy, then every field ---------------
    # The shape verdict is shared with `verify_deployed` (consist_shape): both
    # read the same file and both must reach the same answer, including for an
    # OMITTED `carriages` key over a template that carries entries.
    cars = state.get("carriages") or []
    shape = consist_shape(state, text)
    n_before = shape["fileLength"]
    out["facts"]["carriagesBefore"] = {
        "declared": n_before, "entries": len(shape["entries"]),
        "stateDeclared": shape["declared"]}
    problem = consist_problem(shape)
    if problem:
        out["errors"].append(problem[1])
        return out
    if cars:
        # A declared member has to be loadable BEFORE the write: the path is
        # `m_Carriage: "<name>"`, which the bridge resolves with RequirePrefab
        # (BridgeWorld.cs:348). A name nothing is imported under is a write that
        # fails, or a coach that is named but never spawns.
        for i, c in enumerate(cars):
            # NOT `name`: that is the ASSET name, and rebinding it here silently
            # renamed every mesh prefab the bone-role section looks for.
            coach = c.get("m_Carriage")
            members = imported_prefabs_named(coach, imported) \
                if isinstance(coach, str) else []
            if not members:
                out["errors"].append(
                    f"carriages[{i}] is declared as {coach!r} but no imported prefab "
                    f"is named {coach!r} under {imported}. m_Carriage is written as a "
                    f"prefab NAME and resolved at write time (BridgeWorld.cs:348), "
                    f"so the entry would name nothing and the coach would never "
                    f"spawn. Import the member asset first.")
            elif len(members) > 1:
                out["errors"].append(
                    f"carriages[{i}] names {coach!r}, which matches "
                    f"{len(members)} imported prefabs "
                    f"({[os.path.basename(m) for m in members]}). Which one is "
                    f"loaded cannot be told from the file name; delete the stale "
                    f"import first.")
            else:
                mtype = ((pc._top_type(_read_text(members[0])) or "")
                         .split(".")[-1])
                if mtype not in ("MultipleUnitTrainCarPrefab", "TrainCarPrefab"):
                    out["errors"].append(
                        f"carriages[{i}] names {coach!r}, which is a {mtype}. A "
                        f"consist member has to be a train carriage prefab; a "
                        f"CarPrefab would never couple.")
        if out["errors"]:
            return out
        # Every declared index is written in full, appended ones included: an
        # appended slot is CLONED from the last element (BridgeWorld.cs:304
        # `Append`), so a field left unwritten would inherit the coach it was
        # cloned from. Appended indices start exactly at Count -- `[Count]` is
        # the only append slot and `[Count+1]` throws.
        for i, c in enumerate(cars):
            for field in ("m_Carriage", "m_MinCount", "m_MaxCount", "m_Direction"):
                out["asset"]["ops"].append({
                    "path": f"m_Carriages[{i}].{field}", "value": c[field],
                    "why": "declared carriage" + (" (appended)" if i >= n_before else "")})
        if len(cars) > n_before:
            out["notes"].append(
                f"appending {len(cars) - n_before} carriage entr"
                f"{'y' if len(cars) - n_before == 1 else 'ies'} to a list of "
                f"{n_before}; each appended slot ([{n_before}]..[{len(cars) - 1}]) is "
                f"cloned from the last element and then every field is overwritten")

    # ---- bone roles, one write per LOD mesh -----------------------------
    roles = state.get("boneRoles") or {}
    if roles:
        if lods is None:
            lods = lod_fbx_files(asset_folder(name, projectfiles), name)
        names = mesh_prefab_names(name, lods)
        for label, mesh_name in names.items():
            path = mesh_paths.get(label)
            if not path:
                out["errors"].append(
                    f"no deployed `<{mesh_name}>` mesh prefab; {label} did not import. "
                    f"A role write needs the mesh prefab that owns the "
                    f"ProceduralAnimationProperties.")
                continue
            mtext = _read_text(path)
            if component_block(mtext, "ProceduralAnimationProperties") is None:
                out["errors"].append(
                    f"{mesh_name} has no ProceduralAnimationProperties component; "
                    f"there is nothing to type.")
                continue
            present = {b["name"] for b in pc._bones(mtext)}
            unknown = sorted(set(roles) - present)
            if unknown:
                out["errors"].append(
                    f"{mesh_name} carries bones {sorted(present)} but the state names "
                    f"{unknown}. The importer keys BoneInfo on the exported name.")
                continue
            out["meshes"][mesh_name] = {"path": path, "ops": [
                {"path": f"ProceduralAnimationProperties.m_Bones[name={bone}].m_Type",
                 "value": role, "why": f"bone role ({label})"}
                for bone, role in roles.items()]}
            out["before"][os.path.basename(path)] = _digest(mtext)

    if not out["asset"]["ops"] and not out["meshes"]:
        out["errors"].append("nothing to write: no fields, no carriages, no bone roles")
        return out
    out["ok"] = not out["errors"]
    return out


def _digest(text: str) -> dict:
    import hashlib
    return {"bytes": len(text.encode("utf-8")),
            "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]}


def _declared_array_length(text: str, key: str):
    m = re.search(r'"%s"\s*:\s*\{' % re.escape(key), text)
    if not m:
        return None
    rl = re.search(r'"\$rlength"\s*:\s*(\d+)', text[m.end():m.end() + 200])
    return int(rl.group(1)) if rl else None


def consist_shape(state: dict, text: str) -> dict:
    """What the file carries, against what the state declares -- read ONCE.

    `plan` and `verify_deployed` both need this verdict and must not derive it
    independently. They did, and disagreed twice: `carriages: []` was falsy to
    `plan` (it wrote nothing) while `verify` failed on the entries still in the
    file, and then an OMITTED `carriages` key had the same defect from the other
    side -- `plan` wrote fields and passed while `verify` reported
    `carriages_undeclared`. Both were plans that could not be carried out being
    green until the read-back. One reading, two consumers.

    Returns {"declared": int|None, "fileLength": int|None, "entries": [...]}.
    `declared` is None only when the key is ABSENT; `carriages: []` is a
    declaration of length 0, because an empty list is a statement about the
    consist and an absent one is a statement about the author.
    """
    declared = state.get("carriages")
    n_file = _declared_array_length(text, "m_Carriages")
    return {"declared": None if declared is None else len(declared),
            "fileLength": n_file,
            "entries": pc._carriages(text) if n_file is not None else []}


def consist_problem(shape: dict):
    """(kind, message) when the file cannot be made to match the state, else None.

    `kind` is a suffix both callers prefix with their own namespace
    (`verify.carriage_count`, and a plain `plan` error). Only the three SHAPE
    problems live here: a declared member that will not spawn is a different
    question with different evidence (`plan` can only look the prefab up by
    name, `verify` follows the CID the file actually holds).
    """
    n_decl, n_file = shape["declared"], shape["fileLength"]
    if not n_decl:                       # absent key or `carriages: []`
        if n_file:
            return ("carriages_undeclared",
                    f"the deployed prefab still carries {n_file} m_Carriages "
                    f"entr{'y' if n_file == 1 else 'ies'} but the state declares an "
                    f"empty consist -- an absent key means the same thing as "
                    f"`carriages: []`. /prefab/set can append ([Count]) but never "
                    f"shrink (BridgeWorld.cs:288), so there is no way to write "
                    f"this: import against a template with no carriage list, or "
                    f"declare the {n_file}.")
        return None
    if n_file is None:
        return ("carriages_missing_array",
                f"the deployed prefab has no m_Carriages array but the state "
                f"declares {n_decl} carriage "
                f"entr{'y' if n_decl == 1 else 'ies'}. /prefab/set can only index "
                f"into a list that exists (`SelectWriteIndex` dereferences the "
                f"field before it can append, BridgeWorld.cs:288), so this cannot "
                f"be grown from the state side. Re-import against a template that "
                f"carries a carriage list, or add the array in the devkit.")
    if n_file > n_decl:
        return ("carriage_count",
                f"the template carries {n_file} m_Carriages "
                f"entr{'y' if n_file == 1 else 'ies'} but the state declares "
                f"{n_decl}. /prefab/set can append ([Count]) but never shrink a list "
                f"(BridgeWorld.cs:288), so an inherited entry would survive a "
                f"write that claims to declare the whole consist. Refusing rather "
                f"than leaving a stray coach: import against a template with a "
                f"shorter list, or declare all {n_file}.")
    return None


def imported_prefabs_named(prefab_name: str, imported: str):
    """Every imported `.Prefab` whose file is `<prefab_name>_<32hex>`.

    Scanned over the whole ImportedData tree rather than the `<seed>/` folder an
    asset name would point at, because an import writes both `<seed>/*.Prefab`
    and `<seed>/<Name>/*.Prefab` and a consist member may sit under either.
    `verify` resolves a member the other way -- from the CID the file holds, via
    its `.cid` sidecar -- so this name lookup is deliberately the weaker,
    independent evidence; it answers "could the bridge resolve this name at
    write time", which is exactly what `m_Carriage: "<name>"` asks for.
    """
    out = []
    for p in glob.glob(os.path.join(imported, "**", "*.Prefab"), recursive=True):
        base = os.path.basename(p)
        if " Mesh_" in base:
            continue
        if base.rsplit("_", 1)[0].lower() == prefab_name.lower():
            out.append(p)
    return sorted(out)


# ---------------------------------------------------------------------------
# 3. apply: the only writer, behind the city guard
# ---------------------------------------------------------------------------

def city_guard(status_fn=None) -> dict:
    """Refuse to write unless the loaded save is the pinned test city.

    Fail-closed on UNKNOWN: `live_shot.loaded_city()` returns is_test_city None
    when SceneFlow.log has no `Starting game from` line yet, and a lane that
    treats that as "fine" is one autosave away from writing into an operator's
    city. Same guard as the screenshot path, so there is one definition of
    "which city am I allowed to touch".
    """
    import live_shot
    import testcity

    pinned = testcity.PINNED_GUIDS["SaveGameMetadata"]
    if live_shot.TEST_CITY_GUID != pinned:
        raise SystemExit(
            f"refusing: live_shot.TEST_CITY_GUID ({live_shot.TEST_CITY_GUID}) and "
            f"testcity.PINNED_GUIDS['SaveGameMetadata'] ({pinned}) disagree. Which "
            f"save is the test city has to have one answer.")
    if status_fn is None:
        # Use the complete phase, purpose, owner and load-identity checks.
        return live_shot.require_test_city()
    info = status_fn()
    if info.get("is_test_city") is not True:
        raise SystemExit(
            "refusing to write: the loaded city is not the pinned test city, or it "
            "cannot be identified yet.\n"
            f"  loaded: {info.get('asset')!r}  (phase {info.get('phase')!r})\n"
            f"  pinned: {pinned}\n"
            "Boot it with `python tools/testcity.py boot --wait`. No write is made "
            "when the identity is unknown.")
    return info


def post(route: str, payload: dict, timeout: float = 120.0) -> dict:
    import urllib.error
    import urllib.request
    req = urllib.request.Request(
        BRIDGE + route, data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        return {"ok": False, "error": f"HTTP {e.code}: {e.read().decode()[:400]}"}
    except Exception as e:                                    # noqa: BLE001
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}


def is_own_prefab(asset: str, prefab_name: str) -> bool:
    """True only for this asset's own prefabs: `<Name>`, `<Name> Mesh`, `<Name>_LODn Mesh`.

    The write target is a prefab NAME the bridge resolves globally, so a wrong
    name does not fail -- it edits whatever else in the database matches. The
    template (and every vanilla prefab) is therefore a hard "no": writing a stat
    onto the vanilla template would change every vehicle cloned from it.
    """
    if not prefab_name or prefab_name == asset:
        return prefab_name == asset
    return bool(re.fullmatch(r"%s(_LOD\d+)? Mesh" % re.escape(asset), prefab_name))


def apply_plan(p: dict, transport=post, dry_run: bool = False) -> Report:
    """Write the plan. Returns a report of what the BRIDGE said, not of success.

    A write is only staged here; whether the prefab is right is `verify`'s
    question, asked against the saved file. This split is deliberate: the
    interesting failures (`/prefab/set` accepted the path, the file kept the old
    value) are invisible from the reply.
    """
    rep = Report(p.get("facts", {}).get("assetPrefab") or "apply")
    rep.facts["dryRun"] = dry_run
    if not p.get("ok"):
        for e in p.get("errors") or ["plan did not produce any operations"]:
            rep.error("plan.refused", e)
        return rep
    for n in p.get("notes") or []:
        rep.info("plan.note", n)
    rep.facts["before"] = p.get("before")

    asset_name = p.get("asset", {}).get("prefab")
    writes = []
    # The root rebuilds TrainData from the current typed bogies. Register
    # its meshes FIRST; otherwise the fresh import still has the bbox fallback.
    for mesh, entry in reversed(list((p.get("meshes") or {}).items())):
        writes.append((mesh, entry["path"], entry["ops"]))
    if p.get("asset") and p["asset"]["ops"]:
        writes.append((asset_name, p["asset"]["path"], p["asset"]["ops"]))
    # Fail closed on a write target that is not this asset's own prefab.
    strangers = [w[0] for w in writes if not is_own_prefab(asset_name, w[0])]
    if strangers:
        rep.error("apply.foreign_target",
                  f"refusing to write {strangers}: only {asset_name!r} and its mesh "
                  f"prefabs may be written. The template and every vanilla prefab "
                  f"are shared with every asset cloned from them.")
        return rep
    rep.facts["targets"] = [w[0] for w in writes]
    if dry_run:
        rep.info("apply.dry_run",
                 f"{len(writes)} prefab(s) would be written: "
                 + ", ".join(f"{t} ({len(o)} paths)" for t, _, o in writes))
        return rep

    unsaved = []
    for prefab_name, path, ops in writes:
        payload = {"prefab": prefab_name, "save": True,
                   "set": {op["path"]: op["value"] for op in ops}}
        env = transport("/prefab/set", payload)
        if not env.get("ok"):
            rep.error("apply.bridge",
                      f"/prefab/set {prefab_name} failed: {env.get('error')}")
            for r in (env.get("data") or {}).get("results") or []:
                if not r.get("ok"):
                    rep.error("apply.path", f"{prefab_name} {r.get('path')}: {r.get('error')}")
            continue
        data = env.get("data") or {}
        results = {r.get("path"): r for r in data.get("results") or []}
        rep.facts.setdefault("results", {})[prefab_name] = {
            "saved": data.get("saved"), "paths": len(results),
            "before": {k: v.get("before") for k, v in results.items()},
            "after": {k: v.get("after") for k, v in results.items()},
        }
        if not data.get("saved"):
            unsaved.append(prefab_name)
        for op in ops:
            r = results.get(op["path"])
            if r is None:
                rep.error("apply.path_missing",
                          f"{prefab_name}: the bridge reply has no result for "
                          f"{op['path']}; the write is unaccounted for")
            elif not r.get("ok"):
                rep.error("apply.path", f"{prefab_name} {op['path']}: {r.get('error')}")
        rep.info("apply.written",
                 f"{prefab_name}: {len(results)}/{len(ops)} paths accepted, "
                 f"saved={data.get('saved')}")
    if unsaved:
        rep.error("apply.not_saved",
                  f"the bridge accepted every path on {unsaved} but reports "
                  f"saved=false, so nothing survives a reload and the file on disk "
                  f"still holds the template's values. verify would fail; a re-run "
                  f"after the save is the only way to tell a save failure from a "
                  f"write failure.")
    return rep


# ---------------------------------------------------------------------------
# 4. verify: read back from the saved file, the FBX and the ECS buffer
# ---------------------------------------------------------------------------

def verify_deployed(name: str, state: dict, imported: str, projectfiles: str = PROJECTFILES,
                    lods=None, reader=read_fbx_facts) -> Report:
    """The on-disk gate. Reads the engine's SAVED text fresh, not any plan input."""
    rep = Report(name)
    asset_path, mesh_paths = deployed_paths(name, imported)
    if not asset_path:
        rep.error("verify.missing_asset",
                  f"no deployed prefab under {imported} for {name}: the import never "
                  f"ran, or it produced a different name. Nothing to read back.")
        return rep
    cands = asset_candidates(name, imported)
    if len(cands) > 1:
        # Reading the wrong one of two same-named files is indistinguishable
        # from reading the right one: both parse, both have a class and fields.
        # This is the one ambiguity the tool must not resolve by guessing.
        rep.error("verify.ambiguous_asset",
                  f"{len(cands)} prefab files are named {name} "
                  f"({[os.path.basename(c) for c in cands]}), so 'the deployed "
                  f"prefab' is ambiguous and whichever is read back may not be the "
                  f"one the game registered. Delete the stale import first.")
        return rep
    dupe_lods = duplicate_lods(name, imported)
    if dupe_lods:
        rep.error("verify.ambiguous_lod",
                  f"more than one mesh prefab for {sorted(dupe_lods)} "
                  f"({ {k: [os.path.basename(p) for p in v] for k, v in dupe_lods.items()} }), "
                  f"so the rig and geometry checks would describe whichever one was "
                  f"found last. Delete the stale import first.")
        return rep
    text = _read_text(asset_path)
    rep.facts["assetPrefab"] = os.path.basename(asset_path)
    rep.facts["prefabType"] = pc._top_type(text)

    # ---- 1. class --------------------------------------------------------
    got = (pc._top_type(text) or "").split(".")[-1]
    want = state.get("prefabType")
    if got != want:
        rep.error("verify.class",
                  f"deployed class is {got}, declared {want}. /prefab/set cannot "
                  f"change a class, so no amount of field writing fixes this: "
                  f"re-import against the {state.get('template')!r} template.")
        return rep

    # ---- 2. fields -------------------------------------------------------
    rep.facts["fields"] = {}
    for path, declared in (state.get("fields") or {}).items():
        got_v = read_field(text, path, declared)
        want_v = declared_number(path, declared)
        rep.facts["fields"][path] = None if got_v is ABSENT else got_v
        if got_v is ABSENT:
            rep.error("verify.field_absent",
                      f"{path} is not in the saved {got} -- the write did not reach "
                      f"the file, whatever /prefab/set replied")
            continue
        if isinstance(want_v, dict):
            if not all(_num_close(got_v[i], want_v[k]) for i, k in enumerate(("x", "y"))):
                rep.error("verify.field_mismatch",
                          f"{path} is {got_v}, declared ({want_v['x']}, {want_v['y']})")
        elif isinstance(want_v, bool):
            if got_v != want_v:
                extra = ""
                if path == "m_AddReversedEndCarriage" and got_v:
                    extra = (" A true here appends a reversed copy of the engine as "
                             "the tail carriage (MultipleUnitTrainFrontPrefab.cs:53-56).")
                rep.error("verify.field_mismatch",
                          f"{path} is {got_v}, declared {want_v}.{extra}")
        elif not _num_close(got_v, want_v):
            rep.error("verify.field_mismatch", f"{path} is {got_v}, declared {want_v}")

    # ---- 2b. the prefab's OWN consistency, no state involved ------------
    # Train and Subway are two values of two different fields, and nothing in the
    # engine checks that they agree: a Subway-typed vehicle on Train track simply
    # never finds a lane. This is derived from the file alone, so it is evidence
    # the state cannot manufacture.
    if want in ("MultipleUnitTrainFrontPrefab", "MultipleUnitTrainCarPrefab",
                "TrainCarPrefab", "TrainEnginePrefab"):
        track = pc._field(text, "m_TrackType")
        tt = read_field(text, "PublicTransport.m_TransportType", "Train")
        rep.facts["consistency"] = {"m_TrackType": track,
                                    "m_TransportType": tt,
                                    "components": sorted(set(component_names(text)))}
        pairs = {1: 1, 4: 8}     # TrackTypes.Train<->
        if track is not None and tt is not ABSENT:
            want_tt = pairs.get(int(track))
            if want_tt is not None and int(tt) != want_tt:
                rep.error("verify.track_transport",
                          f"m_TrackType is {int(track)} but PublicTransport."
                          f"m_TransportType is {int(tt)} ({_transport_name(tt)}). "
                          f"TrackTypes.Train pairs with TransportType.Train and "
                          f"TrackTypes.Subway with TransportType.Subway; a mismatch "
                          f"means the vehicle dispatches onto track it cannot use.")
        if "PublicTransport" not in component_names(text):
            rep.error("verify.transport_component",
                      f"{got} has no PublicTransport component, so it carries no "
                      f"passenger line at all. The importer copies components from "
                      f"the template; the template was the wrong one.")
        cap = pc._field(text, "m_PassengerCapacity") if \
            read_field(text, "PublicTransport.m_PassengerCapacity", 1) is not ABSENT \
            else None
        if cap is not None and int(cap) <= 0:
            rep.error("verify.transport_capacity",
                      f"PublicTransport.m_PassengerCapacity is {int(cap)}: a passenger "
                      f"vehicle that seats nobody never gets a line.")

    # ---- 3. bone roles on every LOD mesh ---------------------------------
    if lods is None:
        lods = lod_fbx_files(asset_folder(name, projectfiles), name)
    mesh_names = mesh_prefab_names(name, lods)
    roles = state.get("boneRoles") or {}
    rep.facts["bones"] = {}
    for label, mesh_name in mesh_names.items():
        path = mesh_paths.get(label)
        if not path:
            rep.error("verify.mesh_missing",
                      f"{label}: no deployed `<{mesh_name}>` mesh prefab. The importer "
                      f"only sees files present at import time, so an LOD authored "
                      f"later is dead weight on disk.")
            continue
        mtext = _read_text(path)
        live = {b["name"]: b["type"] for b in pc._bones(mtext)}
        rep.facts["bones"][label] = live
        for bone, role in roles.items():
            want_i = ENUMS["BoneType"].get(role, -1)
            if bone not in live:
                rep.error("verify.bone_missing",
                          f"{label}/{mesh_name}: {bone} is not in the deployed rig "
                          f"({sorted(live)}); the FBX was re-exported or this is a "
                          f"different mesh prefab")
            elif live[bone] != want_i:
                got_name = BONE_TYPES[live[bone]] if 0 <= live[bone] < len(BONE_TYPES) else live[bone]
                rep.error("verify.bone_role",
                          f"{label}/{mesh_name}: {bone} is {got_name}, declared {role}. "
                          f"The import resets roles to None and a role write that "
                          f"missed one bone leaves exactly this.")
        for bone in live:
            if bone not in roles:
                rep.error("verify.bone_extra",
                          f"{label}/{mesh_name}: the deployed rig has {bone}, which the "
                          f"state does not type. An untyped bone makes the engine "
                          f"invent bogie offsets from the bounding box.")

    # ---- 4. the LOD chain ------------------------------------------------
    # m_LodMeshes lives on LodProperties, which the LOD0 MESH prefab carries --
    # the asset prefab has no such component, so reading it there finds nothing.
    lod0 = mesh_paths.get("LOD0")
    n_lod = _declared_array_length(_read_text(lod0), "m_LodMeshes") if lod0 else None
    rep.facts["lodEntries"] = n_lod
    # m_LodMeshes lists the LODs ABOVE LOD0 -- the LOD0 prefab is the one you are
    # reading, it does not reference itself. Measured on GOMP36PH: 3 FBX files
    # (LOD0/LOD1/LOD2) and `"$rlength": 2`. Comparing against the count of FBX
    # files instead fails a correct import, which is a checker bug that looks like
    # an asset bug.
    expect = max(len(lods) - 1, 0)
    if lod0 and n_lod is not None and n_lod != expect:
        rep.error("verify.lod_count",
                  f"LodProperties.m_LodMeshes has {n_lod} entr"
                  f"{'y' if n_lod == 1 else 'ies'} but {expect} LOD level(s) above "
                  f"LOD0 exist ({[l for l, _ in lods]}). Re-import the folder; the "
                  f"importer only registers the files present at import time.")

    # ---- 5. geometry: FBX triangles vs the prefab's own counts -----------
    if lods:
        for label, fbx_path in lods:
            path = mesh_paths.get(label)
            if not path:
                continue
            try:
                facts = reader(fbx_path)
            except Exception as exc:                          # noqa: BLE001
                rep.warn("verify.fbx_unreadable", f"{os.path.basename(fbx_path)}: {exc}")
                continue
            mtext = _read_text(path)
            want_idx = 3 * facts["tris"]
            got_idx = pc._field(mtext, "m_IndexCount")
            got_vert = pc._field(mtext, "m_VertexCount")
            rep.facts.setdefault("geometry", {})[label] = {
                "fbxTris": facts["tris"], "fbxVerts": facts["verts"],
                "m_IndexCount": got_idx, "m_VertexCount": got_vert}
            if got_idx is None:
                rep.error("verify.geometry", f"{label}: the deployed mesh prefab has "
                                             f"no m_IndexCount")
            elif int(got_idx) != want_idx:
                rep.error("verify.geometry",
                          f"{label}: m_IndexCount is {int(got_idx)}, but "
                          f"{os.path.basename(fbx_path)} has {facts['tris']} triangles "
                          f"(3 x tris = {want_idx}). The deployed mesh is not this "
                          f"FBX -- a stale import, or an LOD that never re-imported.")
            # The importer SPLITS vertices (position/normal/uv seams), so the
            # prefab's count is never below the FBX's. Fewer means a different mesh.
            elif got_vert is not None and got_vert + 0.5 < facts["verts"]:
                rep.error("verify.geometry",
                          f"{label}: m_VertexCount {int(got_vert)} is below the FBX's "
                          f"{facts['verts']} vertices. Splits only ever add, so fewer "
                          f"means the mesh is not this file.")
            # bounds: the FBX is authored in centimetres, the prefab stores metres
            if '"m_Bounds"' in mtext:
                mn, mx = _bounds_zx(mtext)
                lo, hi = facts["bounds"]
                want = (lo[0] / 100.0, lo[1] / 100.0, lo[2] / 100.0,
                        hi[0] / 100.0, hi[1] / 100.0, hi[2] / 100.0)
                if mn and mx:
                    gotb = (mn["x"], mn["y"], mn["z"], mx["x"], mx["y"], mx["z"])
                    rep.facts["geometry"][label]["bounds"] = {"prefab": gotb,
                                                             "fbx_m": want}
                    # Interval-wise, not endpoint-wise: see bounds_mismatch.
                    # Every axis of BOTH corners is compared, because a
                    # half-sized mesh keeps its minimum at zero and would pass a
                    # min-only check.
                    bad, mirrored = bounds_mismatch(gotb, want)
                    if mirrored:
                        # Recorded, not hidden: an x-mirrored import is a
                        # handedness fact about the asset, and the flag is what a
                        # parent needs when a livery comes out backwards.
                        rep.facts["geometry"][label]["bounds"]["xMirrored"] = True
                    if bad:
                        rep.error("verify.bounds",
                                  f"{label}: prefab m_Bounds {gotb} does not match the "
                                  f"FBX AABB in metres {want} on {bad}. A factor of "
                                  f"100 here is the centimetre/metre slip; an equal "
                                  f"shape is the mesh having been replaced.")

    # ---- 6. the asset prefab is bound to the mesh we just checked --------
    if lod0:
        refs = _array_refs(text, "m_Meshes")
        if not refs:
            rep.error("verify.mesh_binding",
                      f"{got} has no m_Meshes entry, so no geometry is bound to it")
        else:
            resolved = pc.resolve_cid(refs[0], imported)
            rep.facts["boundMesh"] = os.path.basename(resolved) if resolved else None
            if resolved is None:
                rep.error("verify.mesh_binding",
                          f"m_Meshes[0].m_Mesh CID:{refs[0]} resolves to no `.Prefab.cid` "
                          f"under {imported}")
            elif os.path.normcase(os.path.abspath(resolved)) != \
                    os.path.normcase(os.path.abspath(lod0)):
                rep.error("verify.mesh_binding",
                          f"{got} is bound to {os.path.basename(resolved)}, not to "
                          f"the LOD0 mesh prefab that was verified "
                          f"({os.path.basename(lod0)}). The rig and the geometry "
                          f"checks above would then describe a different mesh.")

    # ---- 7. the consist ------------------------------------------------
    # The SHAPE verdict is `consist_shape`/`consist_problem`, shared with
    # `plan`: a plan and a read-back that derive this independently have twice
    # disagreed (a write that cannot be carried out reported as green). Only
    # what needs the CID the FILE actually holds is done here.
    cars = state.get("carriages") or []
    shape = consist_shape(state, text)
    got_cars = shape["entries"]
    n_declared = shape["fileLength"]
    rep.facts["carriages"] = {"declaredLength": n_declared,
                              "entries": len(got_cars),
                              "stateDeclared": shape["declared"]}
    problem = consist_problem(shape)
    if problem:
        rep.error("verify." + problem[0], problem[1])
    if cars:
        for i, want_c in enumerate(cars):
            if i >= len(got_cars):
                rep.error("verify.carriage_missing", f"carriages[{i}] is not present")
                continue
            got_c = got_cars[i]
            member = pc.resolve_cid(got_c["cid"], imported)
            got_name = None
            if member:
                mt = _read_text(member)
                got_name = os.path.basename(member).rsplit("_", 1)[0]
                mtype = (pc._top_type(mt) or "").split(".")[-1]
                if mtype not in ("MultipleUnitTrainCarPrefab", "TrainCarPrefab"):
                    rep.error("verify.carriage_class",
                              f"carriages[{i}] is {got_name}, a {mtype}. A consist "
                              f"member has to be a train carriage prefab; a CarPrefab "
                              f"would never couple.")
                else:
                    _member_stats(rep, mt, got_name, text, i)
            else:
                # The state DECLARES this coach, so a member that was never
                # imported is not a caveat -- it is a consist that will not
                # spawn. `prefabcheck` reports the same shape as a warning
                # because it inspects a prefab with nothing to compare against;
                # here there is a declaration, so absence is a failure.
                rep.error("verify.carriage_unresolved",
                          f"carriages[{i}] is declared as {want_c.get('m_Carriage')} "
                          f"but its CID:{got_c['cid']} has no `.Prefab.cid` sidecar "
                          f"under {imported}, so that prefab is not imported and the "
                          f"coach will not spawn. Import the member asset first.")
            rep.facts.setdefault("carriageEntries", []).append(
                {"index": i, "prefab": got_name, "cid": got_c["cid"],
                 "min": got_c["min"], "max": got_c["max"],
                 "direction": got_c["direction"]})
            if got_name is not None and got_name != want_c.get("m_Carriage"):
                rep.error("verify.carriage_member",
                          f"carriages[{i}] is {got_name}, declared "
                          f"{want_c.get('m_Carriage')}. A consist pointing at the "
                          f"wrong coach is invisible in a still render.")
            if got_c["min"] != want_c.get("m_MinCount") or got_c["max"] != want_c.get("m_MaxCount"):
                rep.error("verify.carriage_count",
                          f"carriages[{i}] counts are {got_c['min']}..{got_c['max']}, "
                          f"declared {want_c.get('m_MinCount')}..{want_c.get('m_MaxCount')}")
            want_d = ENUMS["VehicleCarriageDirection"].get(want_c.get("m_Direction"), -1)
            if got_c["direction"] != want_d:
                rep.error("verify.carriage_direction",
                          f"carriages[{i}] direction is "
                          f"{_direction_name(got_c['direction'])}, declared "
                          f"{want_c.get('m_Direction')}. Reversed is the one that "
                          f"faces the coach backwards in the consist.")
    return rep


def _transport_name(v) -> str:
    for k, n in ENUMS["TransportType"].items():
        if n == v:
            return k
    return str(v)


def _direction_name(v: int) -> str:
    for k, n in ENUMS["VehicleCarriageDirection"].items():
        if n == v:
            return k
    return str(v)


def _bounds_zx(text: str):
    """(min{x,y,z}, max{x,y,z}) from the first `m_Bounds` in a mesh prefab."""
    m = re.search(r'"m_Bounds"\s*:\s*\{', text)
    if not m:
        return None, None
    block = _brace_block(text, m.end() - 1)
    if not block:
        return None, None
    out = []
    for key in ("min", "max"):
        mm = re.search(r'"%s"\s*:\s*\{' % key, block)
        if not mm:
            out.append(None)
            continue
        sub = _brace_block(block, mm.end() - 1)
        vals = {}
        for axis in ("x", "y", "z"):
            a = re.search(r'"%s"\s*:\s*(-?[\d.]+(?:[eE][-+]?\d+)?)' % axis, sub or "")
            vals[axis] = float(a.group(1)) if a else 0.0
        out.append(vals)
    return out[0], out[1]


def _array_refs(text: str, key: str):
    """CIDs referenced by the first `<key>` array in the text, in order."""
    m = re.search(r'"%s"\s*:\s*\{' % re.escape(key), text)
    if not m:
        return []
    block = _brace_block(text, m.end() - 1)
    if not block:
        return []
    return re.findall(r'\$fstrref\s*:\s*"CID:([0-9a-fA-F]{32})"', block)


def _member_stats(rep: Report, member_text: str, member_name: str, engine_text: str,
                  index: int):
    """A carriage slower than its engine silently caps the whole train."""
    eng = {k: pc._field(engine_text, k) for k in
           ("m_MaxSpeed", "m_EnergyType", "m_Acceleration", "m_Braking")}
    got = {k: pc._field(member_text, k) for k in eng}
    rep.facts.setdefault("memberStats", {})[member_name] = got
    # A member that lacks the field entirely cannot be compared, and comparing
    # only the fields that happen to exist on both sides is a check that agrees
    # with itself. Say which ones could not be read instead of dropping them.
    absent = sorted(k for k in eng if eng[k] is not None and got[k] is None)
    if absent:
        rep.warn("verify.member_stats_absent",
                 f"carriages[{index}] {member_name} has no {absent} at all, so it "
                 f"cannot be compared with the engine. An imported carriage always "
                 f"serializes m_MaxSpeed/m_EnergyType; absence means this prefab is "
                 f"not the one the import wrote.")
    diffs = [(k, eng[k], got[k]) for k in eng
             if eng[k] is not None and got[k] is not None and abs(eng[k] - got[k]) > 1e-6]
    if not diffs:
        return
    slower = [d for d in diffs if d[0] == "m_MaxSpeed" and d[2] < d[1]]
    detail = ", ".join(f"{k} {e:g} -> {g:g}" for k, e, g in diffs)
    if slower:
        rep.error("verify.member_stats",
                  f"carriages[{index}] {member_name} disagrees with the engine: "
                  f"{detail}. TrainNavigationSystem.cs:408 (UpdateTrainLimits) takes "
                  f"the MINIMUM m_MaxSpeed/m_Acceleration/m_Braking across the "
                  f"layout, so a slower carriage caps the whole train with no error "
                  f"anywhere.")
    else:
        rep.warn("verify.member_stats",
                 f"carriages[{index}] {member_name} disagrees with the engine: {detail}. "
                 f"Not a speed cap (the member is not slower), but m_EnergyType is "
                 f"checked before refuelling (TransportTrainAISystem.cs:923).")


def _entity_of(transport, prefab_name: str, cache=None):
    """The prefab entity index of `prefab_name`, or None if it cannot be read.

    `/prefab/ecs` with no `components`/`buffers` returns the entity and the type
    list and nothing else (BridgeWorld.cs:375), which is the cheapest way to turn
    a NAME into an index. `VehicleCarriageElement.m_Prefab` is an Entity, so a
    name-only comparison would be a comparison of a request with itself; this
    resolves the two independently and lets them disagree.
    """
    if cache is not None and prefab_name in cache:
        return cache[prefab_name]
    env = transport("/prefab/ecs", {"prefab": prefab_name})
    idx = ((env.get("data") or {}).get("entity")) if env.get("ok") else None
    if cache is not None:
        cache[prefab_name] = idx
    return idx


def verify_live(name: str, state: dict, transport=post, imported=None) -> Report:
    """Engine-derived truth: the ECS buffer, which no /prefab/set can write.

    `VehicleCarriageElement` is filled by `MultipleUnitTrainFrontPrefab.
    LateInitialize` when the prefab registers, so it is not an echo of this
    tool's request. Length, counts and directions are compared to the state, and
    when the saved file is readable the two are also compared to each other --
    a live value that matches the state while the file does not is the exact
    "set succeeded, save did not" case.
    """
    rep = Report(name)
    # Ask for the derived components up front, in ONE request: the game is behind
    # the lock and a second round trip for a number we could have asked for here
    # is the wrong trade.
    env = transport("/prefab/ecs", {"prefab": name,
                                    "buffers": ["VehicleCarriageElement"],
                                    "components": ["TrainEngineData", "CarData",
                                                   "TrainData",
                                                   "PublicTransportVehicleData"]})
    if not env.get("ok"):
        rep.error("live.ecs", f"/prefab/ecs {name}: {env.get('error')}")
        return rep
    data = env.get("data") or {}
    rep.facts["entity"] = data.get("entity")
    # Components the engine derives from the prefab fields. This is the half of
    # the state that no /prefab/set call writes, so a match here is not an echo.
    _live_derived(rep, state, data, name)
    buf = ((data.get("buffers") or {}).get("VehicleCarriageElement"))
    cars = state.get("carriages") or []
    seen_targets = {}
    if buf is None:
        # A bus has no consist and therefore no buffer: only a train front gets
        # one (`MultipleUnitTrainFrontPrefab.GetPrefabComponents`). Asking a
        # CarPrefab for one and calling the absence a failure would be the tool
        # inventing a requirement the engine does not have.
        if PREFAB_FAMILIES.get(state.get("prefabType") or "") == CAR_FAMILY:
            rep.info("live.no_consist",
                     f"{name} is a road vehicle: no VehicleCarriageElement buffer is "
                     f"expected, and none was found. The carriage checks do not apply.")
            rep.facts["ecsCount"] = 0
            # NOT an early return: the derived-component checks above and the
            # TrainEngineData check below both have something to say about a bus
            # (a bus with a TrainEngineData count is itself a finding).
            return _live_no_consist(rep, state, data)
        # Only a train FRONT owns a consist buffer: `MultipleUnitTrainFrontPrefab.
        # GetPrefabComponents` adds `VehicleCarriageElement`, and a
        # `MultipleUnitTrainCarPrefab` adds `TrainCarriageData` instead
        # (MultipleUnitTrainCarPrefab.cs:13-14). Measured: NA_TrainPassengerCar01
        # and SubwayCar01 both reply `"VehicleCarriageElement": null`. A car that
        # declares no consist is therefore correct, and only a car that DOES
        # declare one has a buffer-shaped problem.
        if state.get("prefabType") in TRAIN_CAR_TYPES:
            if not cars:
                rep.info("live.no_consist",
                         f"{name} is a train car: a car has no VehicleCarriageElement "
                         f"buffer (it carries TrainCarriageData instead), and none is "
                         f"expected. The consist checks do not apply.")
                rep.facts["ecsCount"] = 0
                return _live_no_consist(rep, state, data)
        rep.error("live.no_buffer",
                  f"{name} has no VehicleCarriageElement buffer, but the state "
                  f"declares {len(cars)} carriage(s). A train front gets the buffer "
                  f"from GetPrefabComponents; its absence means the prefab is not the "
                  f"class the state claims, or the carriages belong to the front and "
                  f"were declared on the wrong prefab.")
        return rep
    rev = (state.get("fields") or {}).get("m_AddReversedEndCarriage")
    expect = len(cars) + (1 if rev is True else 0)
    rep.facts["ecsCount"] = len(buf)
    rep.facts["ecs"] = buf
    if len(buf) != expect:
        rep.error("live.count",
                  f"VehicleCarriageElement has {len(buf)} element(s), expected "
                  f"{expect} = {len(cars)} declared carriage(s) "
                  f"+ {1 if rev is True else 0} for m_AddReversedEndCarriage="
                  f"{rev}. The engine appends a reversed copy of the ENGINE when "
                  f"that field is true (MultipleUnitTrainFrontPrefab.cs:53-56).")
    for i, c in enumerate(cars):
        if i >= len(buf):
            break
        el = buf[i]
        cnt = el.get("m_Count") or {}
        if (cnt.get("x"), cnt.get("y")) != (c.get("m_MinCount"), c.get("m_MaxCount")):
            rep.error("live.count_field",
                      f"VehicleCarriageElement[{i}].m_Count is "
                      f"{cnt.get('x')}..{cnt.get('y')}, declared "
                      f"{c.get('m_MinCount')}..{c.get('m_MaxCount')}")
        if el.get("m_Direction") != c.get("m_Direction"):
            rep.error("live.direction",
                      f"VehicleCarriageElement[{i}].m_Direction is "
                      f"{el.get('m_Direction')!r}, declared {c.get('m_Direction')!r}")
        # WHICH prefab the element points at. Counts and direction can agree while
        # the element names the wrong vehicle -- that is exactly the GOMP36PH
        # defect (the engine rode as its own coach, with plausible counts). The
        # buffer stores an Entity, so the only honest check is: resolve the
        # DECLARED member to its own prefab entity by name and compare indexes.
        member = c.get("m_Carriage")
        if member:
            want_idx = _entity_of(transport, member, seen_targets)
            got_idx = (el.get("m_Prefab") or {}).get("Index")
            rep.facts.setdefault("ecsTargets", []).append(
                {"index": i, "declared": member, "declaredEntity": want_idx,
                 "bufferEntity": got_idx})
            if want_idx is None:
                rep.warn("live.member_unresolved",
                         f"carriages[{i}] is {member!r}, but /prefab/ecs cannot read "
                         f"its prefab entity, so the buffer's target index "
                         f"({got_idx}) is unchecked. Is {member} imported?")
            elif got_idx != want_idx:
                rep.error("live.member_target",
                          f"VehicleCarriageElement[{i}] points at prefab entity "
                          f"{got_idx}, but {member} is entity {want_idx}. The counts "
                          f"and direction can be right while this names a different "
                          f"vehicle -- an element copied from an inherited entry "
                          f"looks exactly like this.")
    if rev is True and buf:
        tail = buf[-1]
        cnt = tail.get("m_Count") or {}
        if tail.get("m_Direction") != "Reversed" or (cnt.get("x"), cnt.get("y")) != (1, 1):
            rep.error("live.reversed_tail",
                      f"the last element is {tail.get('m_Direction')} "
                      f"{cnt.get('x')}..{cnt.get('y')}; with m_AddReversedEndCarriage "
                      f"true the engine appends (1,1,Reversed) last")
        elif tail.get("m_Prefab", {}).get("Index") != data.get("entity"):
            # WARN, not ERROR: the buffer is the engine's, but nothing in this
            # reply says WHICH prefab sits at that index, so the honest report is
            # the two numbers and the rule, not a verdict. Vanilla passes `entity`
            # -- the front itself (`MultipleUnitTrainFrontPrefab.cs:55`).
            rep.warn("live.tail_target",
                     f"the reversed tail element points at prefab entity "
                     f"{tail.get('m_Prefab', {}).get('Index')}, this prefab is "
                     f"{data.get('entity')}. Vanilla passes the ENGINE itself "
                     f"(MultipleUnitTrainFrontPrefab.cs:55), so a different index "
                     f"means the tail carriage is a copy of some other vehicle.")
    elif (rev is False and len(buf) > len(cars)
          and buf[-1].get("m_Direction") == "Reversed"):
        # A declared car can legitimately be reversed (e.g. the T1's last
        # cab). The flag suppresses the *additional* reversed front only.
        rep.error("live.reversed_tail",
                  "m_AddReversedEndCarriage is false but the buffer has an "
                  "extra reversed tail beyond the declared carriages.")

    # The saved file and the live buffer are two independent derivations of the
    # same consist: the file is what /prefab/set wrote, the buffer is what
    # LateInitialize made from it at registration. If they disagree, the field
    # write arrived after the buffer was built (a re-import is needed, not another
    # write), and a state-matching file is then not evidence of a working train.
    if imported:
        asset_path, _ = deployed_paths(name, imported)
        if asset_path:
            ftext = _read_text(asset_path)
            f_cars = pc._carriages(ftext)
            f_rev = read_field(ftext, "m_AddReversedEndCarriage", False) is True
            f_expect = len(f_cars) + (1 if f_rev else 0)
            rep.facts["fileCount"] = f_expect
            if f_expect != len(buf):
                rep.error("live.file_vs_ecs",
                          f"the saved file implies {f_expect} carriage element(s) "
                          f"({len(f_cars)} m_Carriages + {1 if f_rev else 0} for "
                          f"m_AddReversedEndCarriage) but the live buffer has "
                          f"{len(buf)}. The buffer is built once, when the prefab "
                          f"registers (MultipleUnitTrainFrontPrefab.LateInitialize), "
                          f"so a field written afterwards does not reach it: save the "
                          f"prefab and let it re-register.")
            elif len(f_cars) == len(cars):
                for i, (f, l) in enumerate(zip(f_cars, buf)):
                    lcnt = l.get("m_Count") or {}
                    if (f["min"], f["max"]) != (lcnt.get("x"), lcnt.get("y")):
                        rep.error("live.file_vs_ecs",
                                  f"element {i}: file says {f['min']}..{f['max']}, "
                                  f"buffer says {lcnt.get('x')}..{lcnt.get('y')}")
                    if _direction_name(f["direction"]) != l.get("m_Direction"):
                        rep.error("live.file_vs_ecs",
                                  f"element {i}: file says "
                                  f"{_direction_name(f['direction'])}, buffer says "
                                  f"{l.get('m_Direction')}")

    _live_train_engine(rep, state, data)
    return rep


def _live_train_engine(rep: Report, state: dict, data: dict):
    """TrainEngineData.m_Count against the declared multiple-unit range.

    Read for every asset, not just trains: a road prefab that carries a train
    engine count was imported over a train template, and finding nothing here is
    how that stays visible.
    """
    comps = data.get("components") or {}
    te = (comps.get("TrainEngineData") or {}).get("m_Count") or {}
    mn = (state.get("fields") or {}).get("m_MinMultipleUnitCount")
    mx = (state.get("fields") or {}).get("m_MaxMultipleUnitCount")
    rep.facts["trainEngineCount"] = te
    if mn is not None and mx is not None and (te.get("x"), te.get("y")) != (mn, mx):
        rep.error("live.unit_count",
                  f"TrainEngineData.m_Count is {te.get('x')}..{te.get('y')}, declared "
                  f"{mn}..{mx}")


def _live_no_consist(rep: Report, state: dict, data: dict):
    """A road vehicle's live report: everything except the consist."""
    _live_train_engine(rep, state, data)
    return rep


def _ecs_number(leaf: str, value):
    """A value from the `/prefab/ecs` reply as the number the file would hold.

    The bridge serializes an enum as its NAME (`"m_SizeClass": "Large"`,
    `"m_PurposeMask": "TransportLine"` -- both measured in the prefabs under
    `out/asset-lab/.../before-members`), while the saved file holds the integer and
    a state may declare either. Both sides go through here so a name is never
    compared with an integer, which is the shape of bug that reports a correct
    import as a mismatch.

    Comma-joined flags are read the same way they are written (`_enum_value`), so
    a `"TransportLine, Other"` mask in the reply is 9 rather than ABSENT.
    """
    if isinstance(value, str):
        table = ENUM_OF_FIELD.get(leaf)
        if table is None:
            return ABSENT
        v = _enum_value(table, value)
        return ABSENT if v is None else v
    if isinstance(value, bool):
        return value
    try:
        return int(value)
    except (TypeError, ValueError):
        return value


# What the state may declare in KM/H but the engine derives in M/S. The division
# is `VehicleInitializeSystem.cs:381` for road vehicles and :364 for trains, so a
# factor-of-3.6 gap is the DERIVATION, not a bad write -- comparing the declared
# number with the derived one without dividing would fail every correct import.
DERIVED_MS = {"m_MaxSpeed": 3.6}


# The statistics `VehicleInitializeSystem` copies VERBATIM out of the prefab:
# :363-366 for a train (into TrainData), :380-383 for a road vehicle (into
# CarData). An enum is compared by name, everything else by number.
DERIVED_FIELDS = ("m_EnergyType", "m_Acceleration", "m_Braking")


def _live_derived(rep: Report, state: dict, data: dict, name: str):
    """Compare engine-DERIVED components with the state.

    `CarData`, `TrainData` and `PublicTransportVehicleData` are built by
    `VehicleInitializeSystem` / `PublicTransport` from the prefab's own fields at
    registration, so a value read here did not come from `/prefab/set`. That is
    the point: it is the only evidence that the state reached the ENGINE rather
    than the serialized file.

    Two rules make the report trustworthy rather than merely quiet:

      * **a declared value with no reply value is an ERROR, not a skip.** The
        component being present while the field is missing is exactly the case
        where a `continue` would turn "unchecked" into "passed". Absolutely: a
        declared field the prefab does not have is `live.derived_absent`.
      * **the component is chosen by family, not guessed.** A train front and a
        train CAR both carry TrainData; only a road vehicle carries CarData
        (`CarData.cs:8`, `TrainData.cs:9`). Asking a car for TrainData would
        fail every bus for being a bus.
    """
    comps = data.get("components") or {}
    fields = state.get("fields") or {}
    fam = PREFAB_FAMILIES.get(state.get("prefabType") or "")

    def want(leaf):
        """The declared value for `leaf`, from either a bare or a component path.

        The state contract allows `m_PassengerCapacity` and
        `PublicTransport.m_PassengerCapacity` to mean the same component field,
        and both forms are in the wild, so an ECS check that only looked for the
        bare name would silently skip the comparison.
        """
        if leaf in fields:
            return fields[leaf]
        for path, value in fields.items():
            if path.split(".")[-1] == leaf:
                return value
        return None

    # ---- the statistics component, which differs by family --------------
    # A train (front OR car) gets TrainData; a road vehicle gets CarData. Both are
    # `prefab.m_MaxSpeed / 3.6f`, so the ONE thing that differs is the container.
    stats_name = "TrainData" if fam == TRAIN_FAMILY else "CarData" if fam else None
    stats = comps.get(stats_name) if stats_name else None
    if stats_name and stats is None:
        # NOT conditional on a declaration: TrainData/CarData is added from the
        # prefab's own statistics by the archetype, so a train with no TrainData
        # (or a bus with no CarData) is not the class the state claims -- even when
        # the state declares no statistic at all. Skipping it here while reporting
        # the other family as an error is how one family passes for being silent.
        code = "live.car_data" if fam == CAR_FAMILY else "live.train_data"
        rep.error(code,
                  f"a {state.get('prefabType')} has no {stats_name} component. The "
                  f"engine adds it from the prefab's own statistics at registration "
                  f"(VehicleInitializeSystem.cs:"
                  f"{'381' if fam == CAR_FAMILY else '364'}), so its absence means "
                  f"the prefab is not the class the state claims.")
    for leaf, div in (DERIVED_MS.items() if stats is not None else ()):
        declared = want(leaf)
        if declared is None:
            continue
        got = stats.get(leaf)
        rep.facts.setdefault("derived", {})[f"{stats_name}.{leaf}"] = got
        if got is None:
            rep.error("live.derived_absent",
                      f"{stats_name}.{leaf} is not in the /prefab/ecs reply, but "
                      f"{declared} km/h is declared. The component is present and "
                      f"the field is not, so this value is UNCHECKED, not correct.")
            continue
        if not _num_close(got, float(declared) / div, tol=5e-3):
            rep.error("live.derived_speed",
                      f"{stats_name}.{leaf} is {got} m/s, declared {declared} km/h. "
                      f"The engine divides the prefab field by {div} "
                      f"(VehicleInitializeSystem.cs:381 for road, :364 for rail), so "
                      f"the expected value is {float(declared) / div:.4f} m/s"
                      f"{'; a raw 20 here means the km/h was 72' if got == float(declared) else ''}.")
    # `m_SizeClass` is a CarData field only (`CarData.cs:10`); TrainData has no
    # equivalent, so asking a train for one would invent a field the engine never
    # copies (VehicleInitializeSystem.cs:379 is inside the vehicle branch).
    for leaf in DERIVED_FIELDS + (("m_SizeClass",) if fam == CAR_FAMILY else ()):
        declared = want(leaf)
        if declared is None or stats is None:
            continue
        got = stats.get(leaf)
        rep.facts.setdefault("derived", {})[f"{stats_name}.{leaf}"] = got
        if got is None:
            rep.error("live.derived_absent",
                      f"{stats_name}.{leaf} is not in the /prefab/ecs reply, but the "
                      f"state declares {declared!r}. The component is present and the "
                      f"field is not, so this value is UNCHECKED, not correct.")
            continue
        want_v = declared_number(leaf, declared)
        got_v = _ecs_number(leaf, got)
        if want_v is ABSENT:
            continue                     # already refused by check_schema
        if got_v != want_v:
            rep.error("live.derived_field",
                      f"{stats_name}.{leaf} is {got!r}, declared {declared!r} "
                      f"({want_v!r}). The engine copies this field at registration "
                      f"(VehicleInitializeSystem.cs:363-366/:380-383), so the two can "
                      f"differ only if the write landed after it.")

    # ---- PublicTransportVehicleData: capacity and the purpose mask ------
    ptv = comps.get("PublicTransportVehicleData")
    if ptv is None:
        # Only a concern when the state claims the prefab carries passengers: a
        # cargo or service vehicle legitimately has no PublicTransport component,
        # and warning on every one of those is how a checker stops being read.
        claims_passengers = (want("m_TransportType") is not None
                             or want("m_PassengerCapacity") is not None
                             or want("m_Purposes") is not None)
        if claims_passengers:
            rep.error("live.no_public_transport",
                      f"{name}: the state declares PublicTransport fields but the "
                      f"prefab has no PublicTransportVehicleData. "
                      f"PublicTransport.cs:62 builds it from the prefab's own "
                      f"PublicTransport component, so the component itself is "
                      f"missing -- the fields were written where nothing reads them.")
        else:
            rep.info("live.no_public_transport",
                     f"{name}: no PublicTransportVehicleData and none declared. A "
                     f"non-passenger vehicle has no such component.")
        return
    rep.facts.setdefault("derived", {})["PublicTransportVehicleData"] = {
        k: ptv.get(k) for k in ("m_TransportType", "m_PassengerCapacity",
                                "m_PurposeMask", "m_MaintenanceRange")
        if k in ptv}

    def absent(leaf: str, declared):
        rep.error("live.derived_absent",
                  f"PublicTransportVehicleData.{leaf} is not in the /prefab/ecs "
                  f"reply, but the state declares {declared!r}. The component is "
                  f"present and the field is not, so this value is UNCHECKED, not "
                  f"correct.")

    cap = want("m_PassengerCapacity")
    if cap is not None:
        got_cap = ptv.get("m_PassengerCapacity")
        if got_cap is None:
            absent("m_PassengerCapacity", cap)
        elif int(got_cap) != int(cap):
            rep.error("live.capacity",
                      f"PublicTransportVehicleData.m_PassengerCapacity is {got_cap}, "
                      f"declared {cap}. A capacity under the model's seat count makes "
                      f"the vehicle a standing-room box; over it, seats that are "
                      f"never filled.")
    tt = want("m_TransportType")
    if tt is not None:
        got_tt = ptv.get("m_TransportType")
        rep.facts.setdefault("derived", {})["transportType"] = got_tt
        if got_tt is None:
            absent("m_TransportType", tt)
        else:
            want_tt = declared_number("m_TransportType", tt)
            got_n = _ecs_number("m_TransportType", got_tt)
            if want_tt is not ABSENT and got_n != want_tt:
                rep.error("live.transport_type",
                          f"PublicTransportVehicleData.m_TransportType is {got_tt!r}, "
                          f"declared {tt!r} ({want_tt}). The prefab's own field can say "
                          f"one thing and the derived component another only if the "
                          f"write landed after registration.")

    # ---- the purpose mask, which no state field writes directly ---------
    # `m_PurposeMask` is ECS-ONLY: the file carries `PublicTransport.m_Purposes`
    # and `PublicTransport.cs:62` copies it. So the check is mask-against-FIELD
    # rather than mask-against-ECS, and a mismatch is precisely "the derived data
    # predates the field write". An Evacuation mask inherited from Bus03 is the
    # defect that would otherwise read as a healthy bus, because dispatch tests
    # `(m_Purposes & TransportLine) != 0` (PublicTransport.cs:33).
    declared_purposes = want("m_Purposes")
    mask = ptv.get("m_PurposeMask")
    rep.facts.setdefault("derived", {})["purposeMask"] = mask
    if mask is None:
        if declared_purposes is not None:
            absent("m_PurposeMask", declared_purposes)
        return
    if declared_purposes is None:
        rep.warn("live.purpose_mask_undeclared",
                 f"PublicTransportVehicleData.m_PurposeMask is {mask!r} and the state "
                 f"declares no PublicTransport.m_Purposes, so the value is the "
                 f"template's. An Evacuation mask on a bus is invisible in "
                 f"m_TransportType and stops the vehicle from ever running a line "
                 f"(PublicTransport.cs:33).")
        got_mask = _ecs_number("m_PurposeMask", mask)
        if got_mask is not ABSENT and \
                not (got_mask & ENUMS["PublicTransportPurpose"]["TransportLine"]):
            rep.error("live.purpose_mask",
                      f"PublicTransportVehicleData.m_PurposeMask is {mask!r}, which has "
                      f"no TransportLine bit: this vehicle is never dispatched as a "
                      f"passenger line (PublicTransport.cs:33). Declare "
                      f"PublicTransport.m_Purposes: TransportLine.")
        return
    want_mask = declared_number("m_Purposes", declared_purposes)
    got_mask = _ecs_number("m_PurposeMask", mask)
    if want_mask is ABSENT:
        return                           # already refused by check_schema
    if got_mask == ABSENT:
        rep.error("live.derived_absent",
                  f"PublicTransportVehicleData.m_PurposeMask is {mask!r}, which is not "
                  f"a PublicTransportPurpose member this tool can compare with the "
                  f"declared {declared_purposes!r}. UNCHECKED, not correct.")
        return
    if got_mask != want_mask:
        rep.error("live.purpose_mask",
                  f"PublicTransportVehicleData.m_PurposeMask is {mask!r}, declared "
                  f"PublicTransport.m_Purposes {declared_purposes!r} ({want_mask}). The "
                  f"ECS component is built once from the field (PublicTransport.cs:62), "
                  f"so this is either an inherited value from the template or a write "
                  f"that landed after registration. A mask without the TransportLine "
                  f"bit (1) is never dispatched as a line vehicle "
                  f"(PublicTransport.cs:33).")


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _emit(rep: Report, as_json: bool, strict: bool = False,
          show_info: bool = False) -> int:
    """Print a report. `show_info` is for commands whose OUTPUT is the INFO.

    `plan` puts every operation it would perform in an INFO finding, and
    `--dry-run` does the same with its target list. Without `show_info` the
    human-readable form of those two commands prints `PASS ... 0 errors` and
    nothing else -- a command whose whole purpose is to show what would happen
    would show nothing. Not hypothetical: that is what it did.
    """
    if as_json:
        print(json.dumps(rep.as_dict(), indent=2))
    else:
        print(f"{'PASS' if rep.ok else 'FAIL'}  {rep.subject}  "
              f"({len(rep.errors)} errors, {len(rep.warnings)} warnings)")
        for f in rep.findings:
            if f["level"] == "INFO" and not (strict or show_info):
                continue
            print(f"  {f['level']:5s} {f['code']:24s} {f['message']}")
    bad = (not rep.ok) or (strict and rep.warnings)
    return 1 if bad else 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    ap.add_argument("command", choices=COMMANDS)
    ap.add_argument("--name", required=True, help="asset name, e.g. TTCT1")
    ap.add_argument("--ports", default=PORTS)
    ap.add_argument("--projectfiles", default=PROJECTFILES)
    ap.add_argument("--imported", default=None,
                    help="ImportedData root (default: %%CSII_USERDATAPATH%%/ImportedData)")
    ap.add_argument("--dry-run", action="store_true",
                    help="plan and print; no HTTP, no write, no city needed")
    ap.add_argument("--live", action="store_true",
                    help="also read the ECS buffer back from the running game")
    ap.add_argument("--strict", action="store_true", help="warnings fail too")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)

    name = a.name
    bad_name = check_name(name)
    if bad_name:
        print(f"refusing: {bad_name}", file=sys.stderr)
        return 2
    if a.command == "template":
        # Prints only; never writes a state file. A skeleton that overwrote an
        # authored state would be the worst kind of convenience.
        print(template_text(name), end="")
        return 0
    refused = check_not_recorded(name, a.ports)
    if refused.errors:
        if a.json:
            print(json.dumps(refused.as_dict(), indent=2))
            return 2
        _emit(refused, False)
        return 2
    state = load_state(name, a.ports)
    imported = a.imported or os.path.join(_user_data(), "ImportedData")

    if a.command == "preflight":
        return _emit(preflight(state, name, a.projectfiles), a.json, a.strict)

    pre = preflight(state, name, a.projectfiles)
    if not pre.ok:
        return _emit(pre, a.json, a.strict)

    if a.command == "plan":
        p = plan(name, state, imported)
        rep = Report(name)
        rep.facts = p.get("facts") or {}
        for e in p["errors"]:
            rep.error("plan.refused", e)
        for n in p["notes"]:
            rep.info("plan.note", n)
        if p["ok"]:
            rep.info("plan.ops", json.dumps(
                {"asset": [{"path": o["path"], "value": o["value"]} for o in p["asset"]["ops"]],
                 "meshes": {m: [{"path": o["path"], "value": o["value"]} for o in e["ops"]]
                            for m, e in p["meshes"].items()}}, indent=2))
            rep.facts["before"] = p.get("before")
        return _emit(rep, a.json, a.strict, show_info=True)

    if a.command in ("apply", "run"):
        p = plan(name, state, imported)
        if not a.dry_run:
            city_guard()
        ar = apply_plan(p, transport=post, dry_run=a.dry_run)
        code = _emit(ar, a.json, a.strict, show_info=True)
        if a.dry_run or code != 0 or a.command == "apply":
            return code

    # verify (always, for `run` and `verify`)
    vr = verify_deployed(name, state, imported, a.projectfiles)
    if a.live:
        city_guard()
        lr = verify_live(name, state, imported=imported)
        vr.findings.extend(lr.findings)
        vr.facts["live"] = lr.facts
    # A file-only run lacks the cold world's ECS buffer. Never let it erase
    # the tracked live receipt. A separate --ports workspace owns its output.
    output_dir = a.ports
    if not a.live and os.path.realpath(a.ports) == os.path.realpath(PORTS):
        output_dir = os.path.join(REPO, "out", "vehicle-state")
    out = os.path.join(output_dir, f"{name}.verify.json")
    try:
        os.makedirs(output_dir, exist_ok=True)
        with open(out, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(vr.as_dict(), indent=1) + "\n")
        vr.info("verify.wrote", out)
    except OSError as exc:                                    # noqa: BLE001
        vr.warn("verify.write_failed", f"{out}: {exc}")
    return _emit(vr, a.json, a.strict)


def template_text(name: str = "NEWBUS1") -> str:
    """A schema-valid skeleton for `ports/<Name>.state.json`, to copy and fill.

    Every value here is a PLACEHOLDER and deliberately fails preflight where a
    real answer is required (the folder, the exported bone names, the template).
    It exists so the contract's shape is one command away instead of a doc that
    can drift.
    """
    st = {
        "asset": name,
        "preset": "ExistingPrefab",
        "template": "Bus03",
        "prefabType": "CarPrefab",
        "fields": {
            "m_MaxSpeed": 72,
            "m_Acceleration": 1,
            "m_Braking": 2,
            "m_EnergyType": "Fuel",
            "m_SizeClass": "Large",
            "PublicTransport.m_TransportType": "Bus",
            "PublicTransport.m_PassengerCapacity": 40,
            "PublicTransport.m_Purposes": "TransportLine",
        },
        "boneRoles": {
            f"{name}_RootBone": "None",
            f"{name}_WheelFront": "RollingTire",
            f"{name}_WheelRear": "RollingTire",
        },
        "source": {"crp": "PLACEHOLDER", "recon": "out/recon/<Package>/manifest.json"},
        "notes": "PLACEHOLDER: replace every value from the CS1 source; the bone names "
                 "must be the EXACT exported names.",
    }
    return json.dumps(st, indent=2) + "\n"


def _user_data() -> str:
    import testcity
    return str(testcity.user_data_path())


if __name__ == "__main__":
    raise SystemExit(main())
