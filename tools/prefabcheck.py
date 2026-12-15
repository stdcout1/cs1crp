#!/usr/bin/env python3
"""Check what the game ACTUALLY LOADED, from the saved prefab JSON -- no game, no boot.

Why this exists
---------------
`tools/preflight.py` validates an asset FOLDER. Every one of its ~28 checks reads
the FBX/PNG/settings.json on disk, and not one of them opens a prefab. That is a
structural blind spot, and it is the one this project keeps falling into:

  * the LOD2 was authored, was present on disk, and was **never taken by the
    importer** -- `LodProperties.m_LodMeshes` on the deployed prefab had one
    entry. preflight said PASS.
  * the livery shipped mirrored. preflight said PASS.
  * ExampleAgingTree's own shipped settings.json has a doubled name prefix that
    silently drops a sharedAssets slot -- a file defect, caught by a folder check,
    which is the exception that proves the rule.

A folder-only gate cannot see what the importer did with the folder. This module
reads the result instead: the `.Prefab` files the importer wrote under
`%USERPROFILE%/AppData/LocalLow/Colossal Order/Cities Skylines II/ImportedData`.

Cost: milliseconds. It is plain regex over JSON-ish text, no game, no render.

The `.Prefab` format (do not re-derive)
--------------------------------------
`Colossal.Json` with three quirks that break `json.loads`:

  * `$id` / `$type` / `$rlength` / `$rcontent` wrappers, and `$type` is only
    spelled out on FIRST use of a type within the file (bare int afterwards),
  * `$fstrref:"CID:<hex>"` and `$fstrref:"UnityGUID:<hex>"` are UNQUOTED,
  * value types may be POSITIONAL (`{ "$type": "..Quaternion..", 0, 0, 0, 1 }`).

So this module does not parse JSON. It reads the fields it needs with regexes
that are pinned by tests against the real prefabs on this machine.

TWO prefabs, not one (do not merge these)
-----------------------------------------
An import writes a family of prefabs per asset, and the fields split across them:

  <Name>_<hash>.Prefab          the ASSET prefab. Carries `m_Carriages`, the
                                `TrainData` stats, `prefabType`. No bones.
  <Name> Mesh_<hash>.Prefab     one per LOD. Carries `ProceduralAnimationProperties
                                .m_Bones` and `LodProperties.m_LodMeshes`.
  <Name>_LOD1 Mesh_<hash>.Prefab

A checker that opens only the asset prefab sees the consist and no rig; one that
opens only a mesh prefab sees the rig and no consist. Reading one and reporting
on both is how a gate ends up certifying an asset it never looked at -- this tool
did exactly that on its first run and printed PASS on the asset whose rig was
the thing under test.

What it checks
--------------
The six assertions all three council advisors ranked first
(`docs/council/2026-12-14-baseprefab-council.md`), each of which has shipped
broken here at least once or is one sign-flip from doing so:

  prefab.lodmesh_count     LodProperties.m_LodMeshes length == LOD FBX files on disk
  prefab.bone_roles        every non-RootBone m_Type > 0 (checked on EVERY LOD)
  prefab.bogie_z_signs     the TrainBogie bones straddle z=0, front bone on +z
  prefab.bogie_offsets     not the bbox fallback fingerprint (see below)
  prefab.consist_stats     every consist member carries the engine's TrainData
  prefab.consist_class     prefabType suits the consist (MU vs loco-hauled)

The fingerprint, and why it is one equality
-------------------------------------------
`Game.Prefabs/VehicleInitializeSystem.cs:216-233` derives `m_BogieOffsets` from
the TrainBogie bones' world z. With ZERO TrainBogie bones it takes the else
branch at `:230-234` and synthesises `bbox - 15% - seed`. So a rig can be
entirely untyped and the engine will still invent plausible bogie offsets --
"wired" and "silently defaulted" look identical in gameplay. Requiring
`m_BogieOffsets != (max.z - 0.15*Size(z), -min.z - 0.15*Size(z))` separates them
with one comparison.

Usage
-----
    python tools/prefabcheck.py GOMP36PH
    python tools/prefabcheck.py GOMP36PH --asset-dir ProjectFiles/GOMP36PH
    python tools/prefabcheck.py --all
    python tools/prefabcheck.py GOMP36PH --json
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import re
import sys

IMPORTED = os.path.join(
    os.path.expandvars(r"%USERPROFILE%"),
    "AppData", "LocalLow", "Colossal Order", "Cities Skylines II", "ImportedData",
)

# BoneType.None is 0. Everything above it means "this bone does something".
# Game.Prefabs/BoneType.cs: VehicleConnection = 14, TrainBogie = 15.
TRAIN_BOGIE = 15
VEHICLE_CONNECTION = 14

# The bbox fallback's shrink factor, from VehicleInitializeSystem.cs:230-234.
BBOX_SEED = 0.15


# ------------------------------------------------------------------ text readers
#
# One regex per field, each tolerant of the $type-once and positional-value
# quirks. Pinned against real files by tests/test_prefabcheck.py.

def _field(text: str, name: str, cast=float):
    """First `"name": <number>` in the file, or None."""
    m = re.search(r'"%s"\s*:\s*(-?[\d.]+(?:[eE][-+]?\d+)?)' % re.escape(name), text)
    return cast(m.group(1)) if m else None


def _bool_field(text: str, name: str):
    """First `"name": true|false`, or None when absent.

    Deliberately separate from _field(): that one casts to float, so a JSON boolean
    falls through its number regex and comes back None. Reading a bool with it would
    make "field is absent" and "field is false" the same answer, which for
    m_AddReversedEndCarriage is the difference between a MU and a loco-hauled train.
    """
    m = re.search(r'"%s"\s*:\s*(true|false)' % re.escape(name), text)
    return None if not m else (m.group(1) == "true")


def _all_fields(text: str, name: str, cast=float):
    return [cast(m.group(1)) for m in
            re.finditer(r'"%s"\s*:\s*(-?[\d.]+(?:[eE][-+]?\d+)?)' % re.escape(name), text)]


def _vec2(text: str, name: str):
    """`"name": { "x": a, "y": b }` or a positional `{.., a, b }` variant."""
    m = re.search(r'"%s"\s*:\s*\{([^{}]*)\}' % re.escape(name), text)
    if not m:
        return None
    body = m.group(1)
    xs = re.search(r'"x"\s*:\s*(-?[\d.]+)', body)
    ys = re.search(r'"y"\s*:\s*(-?[\d.]+)', body)
    if xs and ys:
        return (float(xs.group(1)), float(ys.group(1)))
    nums = re.findall(r'-?[\d.]+(?:[eE][-+]?\d+)?', body)
    if len(nums) >= 2:
        return (float(nums[-2]), float(nums[-1]))
    return None


def _top_type(text: str) -> str | None:
    m = re.search(r'"\$type"\s*:\s*"?\d+\|([^",]+)', text)
    return m.group(1).strip() if m else None


def _bones(text: str):
    """[{name, type, z}] from ProceduralAnimationProperties.m_Bones, in order.

    Each BoneInfo carries `name`, then `position` (a POSITIONAL Vector3 -- the
    numbers are bare, not `"x":`-keyed), then `bindPose`, then `parentId`,
    `m_Type`, `m_Speed`, ... So the role is ~1000 characters AFTER the name. A
    `{0,400}` window from the name silently misses it and every bone reads as
    None -- the exact bug this checker exists to catch, so the window must be
    wide enough or the tool reports the defect it is blind to.

    Membership is decided by `"parentId"`, which only a BoneInfo has; filtering
    on the bone NAME does not work, because this rig's bones are
    `GOMP36PH_RootBone`, `GOMP36PH_BogieFront`, `GOMP36PH_BogieRear`,
    `GOMP36PH_WalkwayRear` and only the first contains the substring "Bone".
    """
    m = re.search(r'"m_Bones"\s*:\s*\{', text)
    if not m:
        return []
    start = m.end()
    rl = re.search(r'"\$rlength"\s*:\s*(\d+)', text[start:start + 200])
    if not rl:
        return []
    n = int(rl.group(1))
    region = text[start:start + 400 + n * 2600]
    out = []
    parts = re.split(r'"name"\s*:\s*"([^"]+)"', region)
    for i in range(1, len(parts) - 1, 2):
        name, body = parts[i], parts[i + 1]
        if '"parentId"' not in body:
            continue                      # not a BoneInfo
        tm = re.search(r'"m_Type"\s*:\s*(\d+)', body)
        # position is positional: { "$type": "5|UnityEngine.Vector3, ...", x, y, z }.
        # The "5|" in the type string is itself a digit, so take the LAST three
        # numbers rather than the first three -- the first three would be
        # (5, x, y) and every bone would report the wrong z.
        z = None
        pm = re.search(r'"position"\s*:\s*\{([^{}]*)\}', body)
        if pm:
            nums = re.findall(r'-?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?', pm.group(1))
            if len(nums) >= 3:
                z = float(nums[-1])
        out.append({"name": name,
                    "type": int(tm.group(1)) if tm else 0,
                    "z": z})
    return out


def _lod_mesh_refs(text: str):
    """The m_LodMeshes array: its declared length and the $fstrref targets in it."""
    m = re.search(r'"m_LodMeshes"\s*:\s*\{', text)
    if not m:
        return None, []
    start = m.end()
    rl = re.search(r'"\$rlength"\s*:\s*(\d+)', text[start:start + 200])
    n = int(rl.group(1)) if rl else 0
    region = text[start:start + 400 + n * 400]
    return n, re.findall(r'\$fstrref\s*:\s*"([^"]+)"', region)


def _carriages(text: str):
    """[{cid, min, max, direction}] from m_Carriages.

    Field ORDER in the file is m_Carriage, m_Direction, m_MinCount, m_MaxCount --
    reading them in declaration order rather than assuming the class order is
    what makes this survive a patch that reorders the struct.
    """
    m = re.search(r'"m_Carriages"\s*:\s*\{', text)
    if not m:
        return []
    start = m.end()
    rl = re.search(r'"\$rlength"\s*:\s*(\d+)', text[start:start + 200])
    if not rl:
        return []
    n = int(rl.group(1))
    region = text[start:start + 400 + n * 600]
    out = []
    for chunk in re.split(r'\$fstrref\s*:\s*"CID:', region)[1:]:
        cid = chunk[:32]
        d = re.search(r'"m_Direction"\s*:\s*(\d+)', chunk)
        mn = re.search(r'"m_MinCount"\s*:\s*(\d+)', chunk)
        mx = re.search(r'"m_MaxCount"\s*:\s*(\d+)', chunk)
        if not (d and mn and mx):
            continue
        out.append({"cid": cid, "direction": int(d.group(1)),
                    "min": int(mn.group(1)), "max": int(mx.group(1))})
    return out


def resolve_cid(cid: str, imported: str = None):
    """The .Prefab whose `.Prefab.cid` sidecar holds this CID.

    Every imported prefab writes a sidecar containing its own 32-hex CID, so this
    is an exact lookup -- no name guessing, no hash recomputation. The sidecar is
    the ONLY way to go from a consist's `$fstrref:"CID:..."` to a file, which is
    why a checker that skipped it could not verify a consist at all.
    """
    root = imported or IMPORTED
    want = cid.lower().encode()
    for sidecar in glob.glob(os.path.join(root, "**", "*.Prefab.cid"), recursive=True):
        try:
            if open(sidecar, "rb").read().strip().lower() == want:
                return sidecar[:-4]  # strip the ".cid"
        except OSError:
            continue
    return None


# ------------------------------------------------------------------ the checks

class Report:
    def __init__(self, seed: str):
        self.seed = seed
        self.findings = []
        self.facts = {}

    def add(self, level, code, message, **extra):
        self.findings.append({"level": level, "code": code, "message": message, **extra})

    def error(self, code, msg, **kw):
        self.add("ERROR", code, msg, **kw)

    def warn(self, code, msg, **kw):
        self.add("WARN", code, msg, **kw)

    def info(self, code, msg, **kw):
        self.add("INFO", code, msg, **kw)

    @property
    def errors(self):
        return [f for f in self.findings if f["level"] == "ERROR"]

    @property
    def warnings(self):
        return [f for f in self.findings if f["level"] == "WARN"]

    @property
    def ok(self):
        return not self.errors

    def as_dict(self):
        return {"seed": self.seed, "ok": self.ok,
                "errors": len(self.errors), "warnings": len(self.warnings),
                "findings": self.findings, "facts": self.facts}


def _seed_for(name: str, imported: str = None) -> str:
    """`gomp36ph_coach` for `GOMP36PHCoach` -- the seed a member deploys under.

    The Asset Importer names the deployment directory after the *seed*, not
    after the asset, and the two are not always the same string: the three
    coach members ship from one seed (`gomp36ph_coach`), so looking them up by
    asset name finds nothing. That made `prefabcheck GOMP36PHCoach` answer
    `prefab.missing` -- a FALSE NEGATIVE on a live, working deployment, and
    exactly the failure this tool exists to catch, in reverse.

    So: an exact directory match wins; failing that, a directory that holds a
    prefab this member OWNS. Returns the input unchanged when neither matches, so
    the honest `prefab.missing` message still names what the caller asked for.

    Ownership is exact, not `startswith`. `GOMP36PH` is a prefix of all three
    coach members, so a prefix test makes the ENGINE resolve to the coach's seed
    and report itself deployed -- the same prefix sweep that would let a re-import
    of the engine eat its own coaches. A prefab belongs to `name` when its stem is
    exactly `name`, or `name_<hex>` (the per-asset hash suffix); a coach stem is
    `GOMP36PHCoach_<hex>`, whose tail is not hex after the engine's name.
    """
    root = imported or IMPORTED
    if os.path.isdir(os.path.join(root, name)):
        return name
    if not os.path.isdir(root):
        return name
    for d in sorted(os.listdir(root)):
        base = os.path.join(root, d)
        if not os.path.isdir(base):
            continue
        for pf in glob.glob(os.path.join(base, "**", "*.Prefab"), recursive=True):
            stem = re.sub(r"_LOD\d+$", "", os.path.basename(pf).split(" Mesh_")[0])
            stem = re.sub(r"\.Prefab$", "", stem)
            if _owns(stem, name):
                return d
    return name


def _owns(stem: str, name: str) -> bool:
    """Is `stem` a prefab of `name`, exactly -- never a mere prefix match."""
    if stem == name:
        return True
    if not stem.startswith(name + "_"):
        return False
    tail = stem[len(name) + 1:]
    return bool(tail) and all(c in "0123456789abcdef" for c in tail.lower())


def _prefab_dirs(seed: str, imported: str = None):
    """Every directory that could hold this seed's prefabs, shallowest first.

    An import writes two shapes, and both are on this machine right now:
        ImportedData/<seed>/*.Prefab
        ImportedData/<seed>/<Name>/*.Prefab      (the Asset Importer's per-asset subdir)
    Searching only the first is why `prefabcheck gomp36ph_coach` answered
    'no deployed prefab' for a folder that plainly had one.

    `seed` may also be an ASSET name: it is resolved to the seed directory it
    actually deploys under first, because the caller (`iterate.py`) knows the
    asset it is iterating, not the seed it was imported as.
    """
    root = imported or IMPORTED
    base = os.path.join(root, _seed_for(seed, imported))
    if not os.path.isdir(base):
        return []
    out = [base]
    for entry in sorted(os.listdir(base)):
        sub = os.path.join(base, entry)
        if os.path.isdir(sub) and glob.glob(os.path.join(sub, "*.Prefab")):
            out.append(sub)
    return out


def find_prefab(seed: str, imported: str = None):
    """The ASSET prefab: the one carrying the consist/stats, not a mesh prefab."""
    for d in _prefab_dirs(seed, imported):
        cands = [p for p in glob.glob(os.path.join(d, "*.Prefab"))
                 if " Mesh_" not in os.path.basename(p)]
        if cands:
            cands.sort(key=lambda p: (" " in os.path.basename(p), -os.path.getsize(p)))
            return cands[0]
    return None


def find_mesh_prefabs(seed: str, imported: str = None):
    """Every `<Name> Mesh_*.Prefab` -- one per LOD -- as [(lodLabel, path)]."""
    out = []
    for d in _prefab_dirs(seed, imported):
        for p in glob.glob(os.path.join(d, "*.Prefab")):
            base = os.path.basename(p)
            if " Mesh_" not in base:
                continue
            m = re.search(r"_LOD(\d+) Mesh_", base)
            out.append((f"LOD{m.group(1)}" if m else "LOD0", p))
        if out:
            break                      # first dir that has any wins
    out.sort(key=lambda t: int(t[0][3:]))
    return out


def find_child_prefab(name: str, imported: str = None):
    """Look a consist member up by prefab name across every seed folder."""
    root = imported or IMPORTED
    for p in glob.glob(os.path.join(root, "**", "*.Prefab"), recursive=True):
        base = os.path.basename(p)
        if " Mesh_" in base:
            continue
        if base.split("_")[0].lower() == name.lower():
            return p
    return None


def check(seed: str, asset_dir: str = None, imported: str = None) -> Report:
    rep = Report(seed)
    pf = find_prefab(seed, imported)
    meshes = find_mesh_prefabs(seed, imported)
    if not pf and not meshes:
        rep.error("prefab.missing",
                  f"no deployed prefab under ImportedData/{seed}. The folder may be "
                  f"correct and still never have been imported -- run the import, then "
                  f"re-run this check. (This is the check preflight cannot do.)")
        return rep

    # The asset prefab carries the consist and the stats; the mesh prefabs carry
    # the rig. Reading only one of the two certifies an asset nobody looked at.
    asset_text = open(pf, encoding="utf-8-sig", errors="replace").read() if pf else ""
    rep.facts["prefabFile"] = pf
    rep.facts["meshPrefabs"] = [os.path.basename(p) for _, p in meshes]
    rep.facts["prefabType"] = _top_type(asset_text) if asset_text else None

    # ---- 1. LOD meshes the importer actually took -------------------------
    if meshes:
        lod0_label, lod0_path = meshes[0]
        lod0_text = open(lod0_path, encoding="utf-8-sig", errors="replace").read()
        n_lod, refs = _lod_mesh_refs(lod0_text)
        rep.facts["lodMeshes"] = n_lod
        rep.facts["meshPrefabCount"] = len(meshes)
        on_disk = 0
        if asset_dir and os.path.isdir(asset_dir):
            on_disk = len([f for f in os.listdir(asset_dir)
                           if re.search(r"_LOD\d+\.fbx$", f, re.I)])
            rep.facts["lodFbxOnDisk"] = on_disk
        if n_lod is not None and on_disk and n_lod < on_disk:
            rep.error("prefab.lodmesh_count",
                      f"LodProperties.m_LodMeshes on {lod0_label} has {n_lod} entr"
                      f"{'y' if n_lod == 1 else 'ies'} but {on_disk} LOD FBX file(s) "
                      f"exist in the folder. The importer only sees files present at "
                      f"import time, so an LOD authored afterwards is dead weight. "
                      f"Re-import the folder (tools/asset_reimport.py) and replay the "
                      f"hand-set bone roles -- the import resets them.")
        elif n_lod is not None:
            rep.info("prefab.lodmesh_count",
                     f"m_LodMeshes has {n_lod} entries"
                     + (f" and {on_disk} LOD FBX file(s) are on disk -- consistent."
                        if on_disk else "."))
        # A mesh prefab per LOD must exist, or the importer skipped an LOD.
        if on_disk and len(meshes) < on_disk + 1:
            rep.warn("prefab.mesh_prefab_count",
                     f"{len(meshes)} mesh prefab(s) for {on_disk + 1} LOD level(s) "
                     f"(LOD0 + {on_disk}). A missing mesh prefab means that LOD did not "
                     f"import.")
    else:
        rep.info("prefab.no_mesh_prefab",
                 "no `<Name> Mesh_*.Prefab` in this seed -- there is no rig to check. "
                 "Either the asset has no geometry, or the import did not produce one.")

    # ---- 2. bone roles, on EVERY LOD --------------------------------------
    bones = []
    for label, path in meshes:
        btext = open(path, encoding="utf-8-sig", errors="replace").read()
        bl = _bones(btext)
        bones.extend([{**b, "lod": label} for b in bl])
        if not bl:
            rep.warn("prefab.no_bones", f"{label} ({os.path.basename(path)}) has no "
                                        f"ProceduralAnimationProperties.m_Bones.")
            continue
        untyped = [b["name"] for b in bl
                   if b["type"] == 0 and "root" not in b["name"].lower()]
        if untyped:
            # LOD0 is a hard error: it is the rig the vehicle actually animates.
            # A LOD1/LOD2 rig is reported as a WARNING on purpose -- nothing in the
            # decompiled game reads a LOD mesh prefab's ProceduralAnimationProperties
            # (ObjectInterpolateSystem resolves m_ProceduralBones through a vehicle's
            # SubMesh.m_SubMesh, and VehicleInitializeSystem only ever reads the base
            # vehicle's). So an untyped LOD1 rig is most likely inert data, and
            # calling it an ERROR would be a precise-sounding guess. It is still
            # worth saying: if the importer ever starts reading it, the failure is
            # silent, and this is the only place it would be visible.
            level = rep.error if label == "LOD0" else rep.warn
            level("prefab.bone_roles",
                  f"{label}: {len(untyped)} bone(s) have m_Type 0 (None): "
                  f"{', '.join(untyped)}. The importer copies roles only from an "
                  f"existing ProceduralAnimationProperties, so a fresh import lands "
                  f"them all on None (AssetImportPipeline.cs:2557-2596). "
                  f"ObjectInterpolateSystem.cs:2135-2145 switches on m_Type with no "
                  f"default arm, so a None-typed bone is silently never animated."
                  + ("" if label == "LOD0" else
                     " On a non-base LOD this is probably inert -- no decompiled "
                     "reader resolves a LOD prefab's rig -- but it is the same "
                     "import defect, so re-import replays the roles onto every LOD."),
                  lod=label)
        else:
            rep.info("prefab.bone_roles",
                     f"{label}: all bones typed: "
                     + ", ".join(f"{b['name']}={b['type']}" for b in bl), lod=label)

    # ---- 3 + 4. bogie geometry, on LOD0 -----------------------------------
    if meshes:
        lod0_text = open(meshes[0][1], encoding="utf-8-sig", errors="replace").read()
        bog = [b for b in bones if b["type"] == TRAIN_BOGIE
               and b["lod"] == meshes[0][0]]
        if len(bog) == 2 and all(b["z"] is not None for b in bog):
            zs = [b["z"] for b in bog]
            rep.facts["bogieZ"] = zs
            if (zs[0] > 0) == (zs[1] > 0):
                rep.error("prefab.bogie_z_signs",
                          f"both TrainBogie bones are on the same side of z=0 "
                          f"({zs[0]:+.2f}, {zs[1]:+.2f}). "
                          f"ObjectInterpolateSystem.cs:2118 picks front/rear lane by "
                          f"`m_ObjectPosition.z >= 0f == curReversed`, so both bogies "
                          f"ride the same lane and the train articulates wrongly "
                          f"through every curve.")
            else:
                rep.info("prefab.bogie_z_signs",
                         f"bogies straddle z=0 ({zs[0]:+.2f}, {zs[1]:+.2f}) -- correct.")
        elif len(bog) == 2:
            rep.warn("prefab.bogie_z_unreadable",
                     "two TrainBogie bones found but their position z could not be "
                     "read; the sign test was skipped.")
        elif bog:
            rep.warn("prefab.bogie_count",
                     f"{len(bog)} TrainBogie bone(s); the lane logic expects 2. With 0 the "
                     f"engine synthesises bogie offsets from the bounding box "
                     f"(VehicleInitializeSystem.cs:230-234) and nothing reports it.")

        # ---- 4. bogie offsets: wired or invented? -------------------------
        offs = _vec2(lod0_text, "m_BogieOffsets")
        rep.facts["bogieOffsets"] = offs
        bounds = None
        bm = re.search(r'"m_Bounds"\s*:\s*\{([^{}]*)\}', lod0_text)
        if bm:
            mn = re.search(r'"min"\s*:\s*\{([^{}]*)\}', bm.group(1))
            mx = re.search(r'"max"\s*:\s*\{([^{}]*)\}', bm.group(1))
            if mn and mx:
                def zof(body):
                    z = re.search(r'"z"\s*:\s*(-?[\d.]+)', body)
                    return float(z.group(1)) if z else None
                a, b2 = zof(mn.group(1)), zof(mx.group(1))
                if a is not None and b2 is not None:
                    bounds = (a, b2)
        rep.facts["boundsZ"] = bounds
        if offs and bounds:
            size = bounds[1] - bounds[0]
            fallback = (bounds[1] - BBOX_SEED * size, -bounds[0] - BBOX_SEED * size)
            near = (abs(offs[0] - fallback[0]) < 1e-3
                    and abs(offs[1] - fallback[1]) < 1e-3)
            if near:
                rep.error("prefab.bogie_offsets",
                          f"m_BogieOffsets {offs} equals the bounding-box fallback "
                          f"{fallback} -- the engine INVENTED them because it found no "
                          f"TrainBogie bones (VehicleInitializeSystem.cs:230-234). "
                          f"The rig is not wired, whatever the mesh looks like.")
            else:
                rep.info("prefab.bogie_offsets",
                         f"m_BogieOffsets {offs} is not the bbox fallback {fallback} -- "
                         f"derived from real bones.")

    # ---- 5 + 6. the consist, from the ASSET prefab ------------------------
    cars = _carriages(asset_text) if asset_text else []
    rep.facts["carriages"] = cars
    ptype = rep.facts["prefabType"] or ""
    if cars:
        # The TAIL ENGINE is decided by m_AddReversedEndCarriage, not by the class.
        # MultipleUnitTrainFrontPrefab.cs:52-56 appends exactly one extra
        # VehicleCarriageElement(entity, 1, 1, Reversed) when that field is true, and
        # TransportVehicleSelectData.cs:270-289 materialises it as a second copy of the
        # engine facing the other way. Every shipped MU front in vanilla leaves it true
        # (EU_/NA_TrainPassengerEngine01 both read True); the cargo engines are
        # TrainEnginePrefab and have no such field at all. So a front prefab with the
        # field FALSE is the documented-but-unshipped loco-hauled shape, and it is what
        # this check now accepts without comment.
        rev = _bool_field(asset_text, "m_AddReversedEndCarriage")
        rep.facts["addReversedEndCarriage"] = rev
        if "MultipleUnitTrainFrontPrefab" in ptype and not cars:
            rep.warn("prefab.consist_class",
                     "prefab is MultipleUnitTrainFrontPrefab but declares no m_Carriages. "
                     "With m_AddReversedEndCarriage true that leaves a train whose only "
                     "trailer is its own reversed copy.")
        elif "MultipleUnitTrainFrontPrefab" in ptype and rev is True:
            rep.warn("prefab.consist_class",
                     f"prefab is MultipleUnitTrainFrontPrefab with {len(cars)} carriage "
                     f"entries AND m_AddReversedEndCarriage true, so the engine appears at "
                     f"BOTH ends (MultipleUnitTrainFrontPrefab.cs:55). Correct for a true MU "
                     f"multiple-unit; wrong for a loco-hauled train, which wants "
                     f"m_AddReversedEndCarriage false.")
        elif "MultipleUnitTrainFrontPrefab" in ptype and rev is False:
            rep.info("prefab.consist_class",
                     f"MultipleUnitTrainFrontPrefab with m_AddReversedEndCarriage false: one "
                     f"engine hauling {len(cars)} carriage group(s), no reversed tail. No "
                     f"vanilla prefab ships this combination, so it is worth one in-game "
                     f"look -- the code path is MultipleUnitTrainFrontPrefab.cs:52-56 taking "
                     f"its false branch.")
        elif rev is True and "MultipleUnitTrainCarPrefab" in ptype:
            rep.warn("prefab.consist_class",
                     "this is a MU CAR but carries m_AddReversedEndCarriage; only the FRONT "
                     "prefab's value is read, so it is dead data -- harmless, but it means "
                     "the file was cloned from a front.")
        if any(c.get("direction") == 2 for c in cars):
            rep.info("prefab.consist_direction",
                     "at least one carriage uses m_Direction 2 (Random), so the consist "
                     "orientation is randomised per spawn -- fine for symmetric coaches, "
                     "wrong if any member has a distinct front.")
        eng = {k: _field(asset_text, k) for k in
               ("m_MaxSpeed", "m_EnergyType", "m_Acceleration", "m_Braking")}
        rep.facts["engineStats"] = eng
        for c in cars:
            child = resolve_cid(c["cid"], imported)
            if not child:
                rep.warn("prefab.member_unresolved",
                         f"consist member CID:{c['cid']} has no deployed prefab (no "
                         f".Prefab.cid sidecar anywhere under ImportedData holds it). "
                         f"That member will not spawn.")
                continue
            ct = open(child, encoding="utf-8-sig", errors="replace").read()
            cst = {k: _field(ct, k) for k in
                   ("m_MaxSpeed", "m_EnergyType", "m_Acceleration", "m_Braking")}
            diffs = [(k, eng.get(k), cst.get(k)) for k in eng
                     if eng.get(k) is not None and cst.get(k) is not None
                     and abs((eng.get(k) or 0) - (cst.get(k) or 0)) > 1e-6]
            if diffs:
                def fmt(k, v):
                    return str(int(v)) if k == "m_EnergyType" else f"{v:g}"
                detail = ", ".join(f"{k} {fmt(k, e)} -> {fmt(k, c)}" for k, e, c in diffs)
                rep.error("prefab.consist_stats",
                          f"{os.path.basename(child)} disagrees with the engine: {detail}. "
                          f"TrainLaneSpeedIterator.cs:124 takes the MINIMUM m_MaxSpeed "
                          f"across the layout, so a carriage faster than its loco is "
                          f"harmless and a carriage slower than it silently caps the whole "
                          f"train with no error. m_EnergyType is also not cosmetic: "
                          f"TransportVehicleSelectData.cs:449 filters dispatch by it and "
                          f"TransportTrainAISystem.cs:923 checks it before refuelling.")
            else:
                rep.info("prefab.consist_stats",
                         f"{os.path.basename(child)} agrees with the engine on all four "
                         f"TrainData fields.")
    elif "Train" in ptype and "CarPrefab" not in ptype:
        # A MultipleUnitTrainCarPrefab / CabPrefab is a MEMBER, not a consist: having
        # no m_Carriages is its correct state. Only a front/engine prefab that lacks
        # them is silently going to spawn as a single unit.
        rep.warn("prefab.consist_empty",
                 "this is a train front/engine prefab with no m_Carriages -- it will "
                 "spawn alone. The importer never writes m_Carriages (no hit for it in "
                 "AssetImportPanel.cs or AssetImportPipeline.cs), so it has to be "
                 "authored via /prefab/set.")

    return rep

def seeds(imported: str = None):
    root = imported or IMPORTED
    if not os.path.isdir(root):
        return []
    out = []
    for d in sorted(os.listdir(root)):
        p = os.path.join(root, d)
        if os.path.isdir(p) and find_prefab(d, imported):
            out.append(d)
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("seed", nargs="?", help="ImportedData seed folder name")
    ap.add_argument("--all", action="store_true", help="every seed with a prefab")
    ap.add_argument("--asset-dir", help="ProjectFiles folder, to count LOD FBX on disk")
    ap.add_argument("--imported", help=f"override ImportedData (default {IMPORTED})")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--strict", action="store_true", help="exit non-zero on warnings too")
    a = ap.parse_args(argv)

    targets = seeds(a.imported) if a.all else ([a.seed] if a.seed else [])
    if not targets:
        ap.error("give a seed name or --all")
    reps = [check(s, a.asset_dir, a.imported) for s in targets]
    if a.json:
        payload = reps[0].as_dict() if len(reps) == 1 else [r.as_dict() for r in reps]
        print(json.dumps(payload, indent=2))
    else:
        for r in reps:
            print(f"{'PASS' if r.ok else 'FAIL'}  {r.seed}  "
                  f"({len(r.errors)} errors, {len(r.warnings)} warnings)")
            for f in r.findings:
                if f["level"] == "INFO" and not a.strict:
                    continue
                print(f"  {f['level']:5s} {f['code']:24s} {f['message']}")
    bad = any(not r.ok for r in reps) or (a.strict and any(r.warnings for r in reps))
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
