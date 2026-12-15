#!/usr/bin/env python3
"""Plan, and read back, the prefab replay for ONE member of the GO family.

Why this exists
---------------
A re-import resets everything the Asset Importer copies from the template, not
anything this repo authored: bone roles, the train stats, `m_AddReversedEndCarriage`
and the `m_Carriages` list. `tools/asset_reimport.py` already replays those for
the *engine*, from `ports/GOMP36PH.state.json`. The three coach members have no
such file -- and they cannot borrow the engine's, because the bone names are
per-asset (`GOMP36PHCoach_BogieFront`, not `GOMP36PH_BogieFront`), so a replay
driven by the engine's record finds zero matching bones and either raises or,
worse, silently sets nothing.

So the coach replay source is the live deployment itself, archived read-only as
JSON. This tool turns one such archive into (a) the exact `/prefab/set` payloads
that would restore it, and (b) a comparator that diffs a *fresh* archive against
the recorded one and names every field that moved. Both are pure reads: nothing
here talks to the bridge, starts a game, or writes into a deployment.

Two defects this encodes, both measured on the 2026-12-14 archive
-----------------------------------------------------------------
1. **LOD1 bone roles are all `None`.** Every member's `<name>_LOD1 Mesh` prefab
   carries `m_Type: None` for its bogies and walkways while the main mesh
   carries `TrainBogie`/`VehicleConnection` on the same bone names. A re-import
   of the LOD1 mesh therefore produces a rig with no typed bones, which is the
   class of defect `prefabcheck` reads. The plan repairs it by taking the role
   for each bone **by exact name** from the member's own main mesh -- never by
   bone index (an import may reorder), never by another member (the names differ).
2. **`m_Carriages` must never be replayed as empty.** It is the consist. A
   default of `None` or `[]` silently turns a hauled train into a single engine,
   and no later check reports it.

Usage (both offline; the supervisor performs any import or `/prefab/set`):

    python tools/logo_replay.py plan --archive <dir> --name GOMP36PHCoach
    python tools/logo_replay.py diff --recorded <dir> --fresh <dir> --name GOMP36PHCoach
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent

#: The GO family. Exact names only -- `GOMP36PH` prefixes the other three.
FAMILY = ("GOMP36PH", "GOMP36PHCoach", "GOMP36PHCab", "GOMP36PHBikeCoach")

#: Bone roles that mean "this bone has no role". `None` and 0 are the same
#: answer in the file format: `m_Type` is an int enum and 0 is `None`.
NO_ROLE = (None, 0, "None")


def _members(folder: Path) -> list[str]:
    return [p.name for p in sorted(folder.glob("*.prefab.json"))]


def load_prefab(folder: Path, prefab: str) -> dict:
    """One archived `/prefab` envelope: fields, components, and the ECS extras."""
    p = Path(folder) / f"{prefab}.prefab.json"
    if not p.exists():
        raise SystemExit(f"no archived prefab for {prefab!r} at {p}")
    return json.loads(p.read_text(encoding="utf-8"))


def load_ecs(folder: Path, name: str) -> dict:
    p = Path(folder) / f"{name}.ecs.json"
    if not p.exists():
        return {}
    return json.loads(p.read_text(encoding="utf-8"))


def component(prefab: dict, type_name: str) -> dict | None:
    for c in prefab.get("components") or []:
        if c.get("type") == type_name:
            return c.get("fields") or {}
    return None


def bone_roles(prefab: dict) -> list[dict]:
    """[{'name','m_Type','parentId'}] from ProceduralAnimationProperties, in order.

    `parentId` only, not the nested `m_ParentId` the recorder writes: the live
    archive keys it `parentId`, and a checker that looks for the other spelling
    reports every bone as parentless without ever failing.
    """
    fields = component(prefab, "ProceduralAnimationProperties")
    if fields is None:
        return []
    out = []
    for b in fields.get("m_Bones") or []:
        out.append({"name": b.get("name"),
                    "m_Type": b.get("m_Type"),
                    "parentId": b.get("parentId")})
    return out


def typed(role) -> bool:
    return role not in NO_ROLE


def mesh_prefabs_for(folder: Path, name: str) -> list[str]:
    """Every `<member>* Mesh` prefab the archive holds, main first.

    Main first matters: the LOD repair reads roles from it. Exact-prefix plus the
    ` Mesh` suffix, so `GOMP36PH` never picks up `GOMP36PHCoach Mesh`.
    """
    out = []
    for p in sorted(Path(folder).glob("*.prefab.json")):
        prefab = p.name[: -len(".prefab.json")]
        if not prefab.endswith(" Mesh"):
            continue
        stem = prefab[: -len(" Mesh")]
        base = stem.split("_LOD")[0]
        if base == name:
            out.append(prefab)
    return sorted(out, key=lambda s: (("_LOD" in s), s))


def plan_replay(folder: Path, name: str) -> dict:
    """The exact set-payloads that would restore this member, and the reasons.

    Everything is derived from one archived snapshot, so the plan is reviewable
    without a game and reproducible from the archive alone.
    """
    folder = Path(folder)
    notes: list[str] = []
    payloads: list[dict] = []

    meshes = mesh_prefabs_for(folder, name)
    if not meshes:
        raise SystemExit(f"no <member> Mesh prefabs for {name!r} in {folder}")
    main = meshes[0]
    main_roles = {b["name"]: b["m_Type"] for b in bone_roles(load_prefab(folder, main))}
    if not main_roles:
        raise SystemExit(f"{main} has no bones; refusing to plan roles blind")
    untyped_main = sorted(n for n, r in main_roles.items() if not typed(r))
    if untyped_main:
        notes.append(f"{main}: bones with no role in the archive itself: {untyped_main}")

    for mesh in meshes:
        roles = bone_roles(load_prefab(folder, mesh))
        if not roles:
            raise SystemExit(f"{mesh} has no ProceduralAnimationProperties to set")
        sets: dict[str, object] = {}
        for b in roles:
            wanw = None
            want = b["m_Type"]
            if not typed(want):
                # The LOD1 bug: an untyped bone whose NAME the main mesh types.
                # Repair by exact name from this member's own main mesh, which is
                # the only source that is both the same rig and a different LOD.
                borrowed = main_roles.get(b["name"])
                if typed(borrowed):
                    want = borrowed
                    notes.append(
                        f"{mesh}: bone {b['name']!r} archived as {b['m_Type']!r}; "
                        f"repaired to {borrowed!r} from {main} by exact name")
                else:
                    notes.append(
                        f"{mesh}: bone {b['name']!r} archived as {b['m_Type']!r} and "
                        f"{main} types it {borrowed!r}; left alone")
            if not typed(want):
                continue
            sets[f"ProceduralAnimationProperties.m_Bones[name={b['name']}].m_Type"] = want
        if sets:
            payloads.append({"prefab": mesh, "save": True, "set": sets})

    # The member prefab: stats, the reversed-tail flag, and the consist.
    prefab = load_prefab(folder, name)
    pf = prefab.get("prefabFields") or {}
    stats = {k: pf[k] for k in ("m_TrackType", "m_EnergyType", "m_MaxSpeed",
                                "m_Acceleration", "m_Braking")
             if k in pf and not isinstance(pf[k], (dict, list))}
    if stats:
        payloads.append({"prefab": name, "save": True, "set": stats})

    if "m_AddReversedEndCarriage" in pf:
        # A bool, and it must be read as one: float-casting makes "absent" and
        # "false" the same answer, which for this field is the difference between
        # a loco-hauled train and an engine appended at both ends.
        payloads.append({"prefab": name, "save": True,
                         "set": {"m_AddReversedEndCarriage":
                                 bool(pf["m_AddReversedEndCarriage"])}})
    elif "Front" in (prefab.get("prefabType") or ""):
        # Only a front prefab has the field. Saying this for a car would be noise
        # that trains the reader to ignore the note that matters for the engine.
        notes.append(f"{name}: no m_AddReversedEndCarriage in the archive; the "
                     f"importer will copy the TEMPLATE's value (true) unless set")

    carriages = pf.get("m_Carriages")
    if carriages:
        notes.append(f"{name}: {len(carriages)} carriage entr(y/ies) must survive the "
                     f"re-import; they cannot be replayed by /prefab/set and a "
                     f"re-import that loses them is not repairable from this archive")
    else:
        notes.append(f"{name}: archive carries no m_Carriages")

    return {"name": name, "archive": str(folder), "meshes": meshes,
            "mainMesh": main, "payloads": payloads, "notes": notes}


# ---------------------------------------------------------------------------
# read-back: what moved between two snapshots


def _flat(d: dict, prefix: str = "") -> dict:
    out: dict[str, object] = {}
    for k, v in d.items():
        key = f"{prefix}{k}"
        if isinstance(v, dict):
            out.update(_flat(v, key + "."))
        elif isinstance(v, list):
            out[key] = json.dumps(v, sort_keys=True)
        else:
            out[key] = v
    return out


def diff_member(recorded: Path, fresh: Path, name: str) -> dict:
    """Every prefab field and bone role that differs between two snapshots.

    A missing prefab on either side is reported as a drift, not skipped: the
    reason this comparator exists is to prove the deployment came back, and "one
    side has no such prefab" is the loudest possible way for that to be false.
    """
    drift: list[dict] = []
    rec, fre = Path(recorded), Path(fresh)

    meshes: list[str] = []
    for m in mesh_prefabs_for(rec, name):
        if m not in meshes:
            meshes.append(m)
    for m in mesh_prefabs_for(fre, name):
        if m not in meshes:
            meshes.append(m)

    for prefab_name in [name] + meshes:
        pa, pb = rec / f"{prefab_name}.prefab.json", fre / f"{prefab_name}.prefab.json"
        if not pa.exists() or not pb.exists():
            drift.append({"prefab": prefab_name, "field": "<prefab>",
                          "before": pa.exists(), "after": pb.exists(),
                          "why": "prefab missing on one side"})
            continue
        a, b = json.loads(pa.read_text(encoding="utf-8")), json.loads(pb.read_text(encoding="utf-8"))
        fa = _flat(a.get("prefabFields") or {})
        fb = _flat(b.get("prefabFields") or {})
        for k in sorted(set(fa) | set(fb)):
            if fa.get(k) != fb.get(k):
                drift.append({"prefab": prefab_name, "field": k,
                              "before": fa.get(k), "after": fb.get(k)})
        ra = {x["name"]: x["m_Type"] for x in bone_roles(a)}
        rb = {x["name"]: x["m_Type"] for x in bone_roles(b)}
        for k in sorted(set(ra) | set(rb)):
            if ra.get(k) != rb.get(k):
                drift.append({"prefab": prefab_name,
                              "field": f"ProceduralAnimationProperties.m_Bones[{k}].m_Type",
                              "before": ra.get(k), "after": rb.get(k)})

    ea, eb = load_ecs(rec, name), load_ecs(fre, name)
    if ea and eb:
        fa = _flat(ea.get("components") or {})
        fb = _flat(eb.get("components") or {})
        for k in sorted(set(fa) | set(fb)):
            if fa.get(k) != fb.get(k):
                drift.append({"prefab": name, "field": f"ecs.{k}",
                              "before": fa.get(k), "after": fb.get(k)})
        ba = ea.get("buffers") or {}
        bb = eb.get("buffers") or {}
        for k in sorted(set(ba) | set(bb)):
            if json.dumps(ba.get(k), sort_keys=True) != json.dumps(bb.get(k), sort_keys=True):
                drift.append({"prefab": name, "field": f"buffer.{k}",
                              "before": len(ba.get(k) or []) if isinstance(ba.get(k), list) else ba.get(k),
                              "after": len(bb.get(k) or []) if isinstance(bb.get(k), list) else bb.get(k)})

    return {"name": name, "recorded": str(rec), "fresh": str(fre),
            "ok": not drift, "drift": drift, "prefabs": [name] + meshes}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("plan")
    p.add_argument("--archive", required=True)
    p.add_argument("--name", required=True, choices=list(FAMILY))
    p.add_argument("--json", action="store_true")

    d = sub.add_parser("diff")
    d.add_argument("--recorded", required=True)
    d.add_argument("--fresh", required=True)
    d.add_argument("--name", required=True, choices=list(FAMILY))

    args = ap.parse_args(argv)
    if args.cmd == "plan":
        plan = plan_replay(Path(args.archive), args.name)
        if args.json:
            print(json.dumps(plan, indent=1))
        else:
            print(f"{plan['name']}  archive {plan['archive']}")
            print(f"  meshes: {', '.join(plan['meshes'])}  (main: {plan['mainMesh']})")
            for p in plan["payloads"]:
                print(f"  set {p['prefab']}: {len(p['set'])} field(s)")
            for n in plan["notes"]:
                print(f"  - {n}")
        return 0

    res = diff_member(Path(args.recorded), Path(args.fresh), args.name)
    print(json.dumps(res, indent=1))
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
