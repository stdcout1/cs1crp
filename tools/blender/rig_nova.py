"""Rig the TTC Nova LFS60's two CS1 halves into ONE rigid CS2 bus mesh.

Usage:  blender -b --python tools/blender/rig_nova.py -- <spec.json>

spec = {
  "prefix": "TTCNovaLFS",
  "shift": 4.0306,                      # metres; ONE number for every LOD, see below
  "tyres": [{"name": "TireFront_R", "x": 1.1297, "y": 0.4828, "z": 2.4421,
             "r": 0.4838, "steer": true}, ...],   # CS1 metres, UNshifted
  "lods": [{"out": "...fbx", "name": "TTCNovaLFS",
            "parts": [{"in": "<obj>", "offset_z": 0.0, "quadrant": [0, 1]}, ...]}, ...]
}

Why this is Nova-specific and not a rig_train.py spec
-----------------------------------------------------
`rig_train.py` is an FBX-to-FBX stage: a conformed locomotive arrives as one
already-joined mesh and gets bogie bones from a z-window and a height ceiling. The
Nova is two CS1 OBJ meshes that must be joined, its four source atlases must be
packed into quadrants (tools/novatex.py) and its UVs remapped to match, and its
rig is a bus rig -- six outboard tyre bones whose (x, y, z) are read by CS2's own
steering and rolling maths, not four centreline bogies. Sharing rig_train.py would
have meant a train script growing a bus branch, so this one is named for the asset
that needs it.

The join, measured
------------------
The two halves' bellows are stepped rib sleeves that INTERLEAVE, so no offset
makes their vertices coincide -- a global coincident-vertex search locks onto the
repeated wheel geometry 18 m away and reports a false match (median 5.13 m at the
one offset where 53 vertices happen to coincide). What matches exactly is the set
of rib PLANES. The front body's boot ribs sit at z = -5.269, -5.013, -4.785,
-4.597, -4.456, -4.369 and the trailer's mirrored sleeve ribs at local
z = +3.566, +3.822, +4.050, +4.238, +4.379, +4.466. One offset maps the second
set onto the first to within 1 mm: the trailer's z is shifted by -8.835 m. The
union is then 18.600 m long, which is what a Nova LFS Artic actually measures;
the "just touching" offset of -9.765 m would give 19.53 m and is wrong.

The bellows does NOT articulate. CS2 has no articulated bus archetype
(`docs/PORT-ARCHETYPES.md`): the whole 18.6 m bus is one rigid `CarPrefab` and the
joint is frozen at the mid-position. That is a documented compromise, not an
omission -- the alternative, a `CarTrailerPrefab`, is a towbar tow with
`m_FixedTractor`/`m_AttachOffset`/`TrailerMovementType`, a different mechanism
that would make the rear half swing like a caravan.

Centring, and why the shift is one explicit number
--------------------------------------------------
CS1 keeps the whole articulated bus's pivot at the HEAD's origin, so the joined
mesh spans z [-13.331, +5.269] -- the origin sits near the nose. Vanilla buses are
essentially bbox-centred (Bus03: bounds z [-6.941, +6.091], centre -0.42 m), and
CS2 places a vehicle's origin on the road curve. Carrying CS1's off-centre pivot
would hang 18.6 m of bus behind the path point, so the mesh is shifted +4.0306 m
(the body's own bbox centre) and the tyre bones shift with it.

The shift is read from the spec rather than computed per LOD because the two LOD
pairs do NOT share a bbox: the full mesh spans z [-13.3306, +5.2694] (centre
-4.0306) while the CS1 LOD pair spans z [-12.8660, +5.2694] (centre -3.7983),
because CS1's LOD trailer (Group_031, z +-4.031) is genuinely shorter than its
full trailer (Group_019, z +-4.496). Centring each LOD on its own bbox would put
the same six tyre bones at two different z values, and preflight rejects that as
`rig.lod_mismatch` -- and rightly so, since the game drives one bone set and the
wheels would jump 23 cm at the LOD switch.

Tyre bones must sit at the real wheel centres
---------------------------------------------
`ObjectInterpolateSystem` computes a steering tyre's swing angle from the bone's
own x and z relative to the pivot that `VehicleInitializeSystem` derives from the
tyre bones, and `VehicleInitializeSystem.cs:109`
(`if ((uint)(type - 4) <= 1u || type == BoneType.FixedTire)`) is how a bone
qualifies as a tyre at all. A tyre bone left at x=0 swings the wheel through the
body. So every bone below is a measured island centroid, not a rounded guess.

Which islands are a wheel, measured
----------------------------------
Weighting is per connected island, rigid 1.0, exactly as rig_train.py does it: the
CS1 meshes are hundreds of tiny disconnected islands (the biggest flank panel is a
single 112-vertex island), so a radius gate far smaller than a train's is needed
or the gate swallows the entire side of the bus. Measured on Group_003's front
axle, by maximum radial distance from the axle centre in the (y, z) plane:

    r <= 0.25 m   2 islands /  48 verts   the 24-vert hub discs
    r =  0.34 m  32 islands / 440 verts   + the arch ring
    r =  0.483 m              the tyre cylinder itself (y 0..0.966, z +-0.483)
    r =  0.50 m  65 islands / 649 verts   + underbody trim slivers

The tyre cylinder's radius is 0.4838 m, which is exactly CS1's `m_tyres` radius
for this bus, so a gate of 0.34 m would have handed the tyres to RootBone and left
the bus with wheels that never turn. The gate is therefore each tyre's own
measured radius plus 2%, and tiny islands are excluded: the only things inside the
disc that are not wheel parts are 3-vertex trim triangles spanning 6-12 cm, while
every wheel part on this asset is >= 24 vertices (both body meshes and both LODs).
"""
import bpy, bmesh, sys, os, json
from mathutils import Matrix

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fbxrig import CM, CONV, build_armature, export_rigged

spec = json.load(open(sys.argv[sys.argv.index("--") + 1]))
P = spec["prefix"]
MIN_WHEEL_VERTS = 8          # measured: trim slivers are 3, wheel parts are >= 24
GATE_SLACK_M = 0.012         # metres past the tyre radius; measured disc is 0.4838
report = {"lods": []}


def import_obj(path):
    """Import one CS1 OBJ (metres, Y up) and bake the transform into its vertices.

    Several parts share one scene during a join, so the new mesh is found by
    diffing the object set rather than by counting meshes in the scene -- the
    count would be 2 on the second part and the assert would fire on valid input.
    """
    before = {o.name for o in bpy.data.objects}
    bpy.ops.wm.obj_import(filepath=path)
    new = [o for o in bpy.data.objects if o.name not in before and o.type == "MESH"]
    assert len(new) == 1, f"{path}: expected one new mesh, found {len(new)}"
    o = new[0]
    bpy.context.view_layer.objects.active = o
    o.select_set(True)
    bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)
    return o


def remap_quadrant(o, qx, qy):
    """Move a part's 0..1 UVs into quadrant (qx, qy) of the packed 2x2 atlas.

    Must be the exact inverse of tools/novatex.py's paste_quadrant, or the bus
    renders with the wrong art on a flank. Both use +v up (v = 1 is the top of the
    image), which is why the paste uses row (1 - qy) * 512.
    """
    uv = o.data.uv_layers.active or o.data.uv_layers[0]
    for d in uv.data:
        d.uv = (d.uv[0] * 0.5 + 0.5 * qx, d.uv[1] * 0.5 + 0.5 * qy)


def drop_articulation_pillar(mesh, x_cm=25.0, y_cm=30.0):
    """Delete the CS1 turntable pillar that hangs below the bellows.

    Measured in the joined mesh: the trailer carries a centreline column at
    x = +-0.113, y from 0.966 down to 0.000, over z -5.752..-4.787 -- it reaches
    the ground plane, 0.251 m below the lowest bellows rib (y = 0.251). In CS1
    that is the articulation kingpin, hidden inside the joint. Joined into one
    rigid 18.6 m bus it is a wrong-looking seventh contact patch under the middle
    of the vehicle, which is exactly what the supervisor's review saw as a
    "spurious narrow seventh tyre at x=0 below the bumper".

    Only islands that are BOTH entirely within the centreline band and entirely
    below the floor are removed, so a bellows rib that happens to cross x=0 is
    untouched: the check is on the island's own bounds, not on a vertex.
    """
    me = mesh.data
    vs = me.vertices
    bm = bmesh.new(); bm.from_mesh(me); bm.verts.ensure_lookup_table()

    seen, drop = set(), []
    for v in bm.verts:
        if v.index in seen:
            continue
        stack, comp = [v], []
        seen.add(v.index)
        while stack:
            x = stack.pop(); comp.append(x.index)
            for e in x.link_edges:
                w = e.other_vert(x)
                if w.index not in seen:
                    seen.add(w.index); stack.append(w)
        xs = [bm.verts[i].co.x for i in comp]
        ys = [bm.verts[i].co.y for i in comp]
        if max(abs(x) for x in xs) <= x_cm and max(ys) < y_cm:
            drop.append(comp)

    if drop:
        doomed = {i for comp in drop for i in comp}
        bmesh.ops.delete(bm, geom=[bm.verts[i] for i in sorted(doomed)], context="VERTS")
    bm.to_mesh(me)
    bm.free()
    me.update()
    return {"removedIslands": len(drop), "removedVerts": sum(len(c) for c in drop)}


def _uv_axis_gradient(p, uv, axis):
    """d(position)/du along world `axis` for one triangle, by inverting the UV map.

    p is the triangle's 3 positions, uv its 3 UVs. Returns None for a degenerate
    UV triangle. This is the same 2x2 solve uvaudit uses; kept local so the cap
    check has no import of the project's audit tool (Blender's sys.path here does
    not include tools/ on every entry point).
    """
    e1 = [p[1][k] - p[0][k] for k in range(3)]
    e2 = [p[2][k] - p[0][k] for k in range(3)]
    u1 = [uv[1][0] - uv[0][0], uv[1][1] - uv[0][1]]
    u2 = [uv[2][0] - uv[0][0], uv[2][1] - uv[0][1]]
    det = u1[0] * u2[1] - u1[1] * u2[0]
    if abs(det) < 1e-14:
        return None
    return (e1[axis] * u2[1] - e2[axis] * u1[1]) / det


def _uv_islands(faces):
    """Group cap faces into UV islands by shared UV *values*.

    Two faces belong to one island when they share a UV coordinate, which is
    what makes a decal one island and a separate decal another. Measured on the
    rear cap: 278 faces fall into 11 islands -- the destination/tail plate
    (u[0.505,0.622]) in two, and nine small decals (wheel, badge, yellow bar)
    scattered elsewhere.
    """
    par = list(range(len(faces)))

    def find(a):
        while par[a] != a:
            par[a] = par[par[a]]
            a = par[a]
        return a

    owner = {}
    for i, f in enumerate(faces):
        for q in f["uv"]:
            k = (round(q[0], 5), round(q[1], 5))
            if k in owner:
                ra, rb = find(i), find(owner[k])
                if ra != rb:
                    par[rb] = ra
            else:
                owner[k] = i
    groups = {}
    for i in range(len(faces)):
        groups.setdefault(find(i), []).append(i)
    return [groups[k] for k in sorted(groups)]


def fix_end_caps(mesh, tol_cm=160.0, min_nz=0.5, min_y_cm=100.0):
    """Reverse u per UV ISLAND on end caps that read mirrored.

    Why this is needed, measured on the raw source OBJ: the bus's flanks are
    correct -- on +X du/dz is negative and on -X positive, exactly the
    opposite-handedness-per-flank that `docs/FAST-LOOP.md` calls right for a
    two-sided livery -- but both END CAPS are not. Area-weighted over the flat
    end faces, the nose reads du/dx = -1846.7 where a +Z-facing surface needs u
    to rise along +X (screen-right for a viewer in front of the nose), and the
    rear reads +2163.8 where a -Z surface needs it to fall. Hence: repair the
    caps, do NOT flip the atlas -- a whole-atlas u flip would also mirror both
    flanks, which is the trap the supervisor named ("don't just flip the atlas").

    Granularity is the subtle part, and both wrong answers were shipped once:

    * per FACE (what `rig_train.repair_logo_uvs` does for a single logo island,
      reflecting each face about its own uv box): the destination sign is ~40
      faces each sampling a 13 cm atlas slice; unmirroring a letter while
      leaving the letters in the wrong order still reads as nonsense.
    * per CAP (reflect everything about the union of all cap u): the rear cap
      has 11 islands and only two are reversed, so the union is far wider than
      any one island. Reflecting about the union centre drags each small decal
      off its own island onto unrelated atlas -- rendered as a sideways "85", a
      vertical yellow bar, half a wheel and a black wall on the tail panel.

    Per ISLAND is correct for both: each island maps onto itself, so nothing
    leaves the art it already sampled, and a multi-face sign mirrors its letters
    and their order together. This is the same invariant as uvaudit.repair
    ("reflecting every slot of the rect about the rect's u-centre maps the rect
    onto itself"), applied to the island rather than to a hand-declared rect.
    """
    me = mesh.data
    uvl = me.uv_layers.active or me.uv_layers[0]
    vs = me.vertices
    zs = [v.co.z for v in vs]
    zmin, zmax = min(zs), max(zs)
    fixed = {"front": 0, "rear": 0, "islands": 0}

    for cap, want, near in (("front", 1.0, lambda zc: zc >= zmax - tol_cm),
                            ("rear", -1.0, lambda zc: zc <= zmin + tol_cm)):
        faces = []
        for poly in me.polygons:
            # Normal and centre are recomputed, NOT read from poly.normal /
            # poly.center: those are cached on the mesh and go stale after
            # mesh.data.transform() (this stage calls it twice). Reading them
            # matched the roof instead of the caps and the repair silently fixed
            # zero faces while reporting success.
            loops = list(poly.loop_indices)
            p = [tuple(vs[me.loops[li].vertex_index].co) for li in loops]
            e1 = [p[1][k] - p[0][k] for k in range(3)]
            e2 = [p[2][k] - p[0][k] for k in range(3)]
            n = (e1[1] * e2[2] - e1[2] * e2[1],
                 e1[2] * e2[0] - e1[0] * e2[2],
                 e1[0] * e2[1] - e1[1] * e2[0])
            nl = sum(c * c for c in n) ** 0.5
            if nl < 1e-12:
                continue
            nz = n[2] / nl
            if nz * want < min_nz:
                continue
            zc = sum(q[2] for q in p) / len(p)
            yc = sum(q[1] for q in p) / len(p)
            if not near(zc) or yc < min_y_cm:
                continue                       # bumper, not the sign band
            uv = [tuple(uvl.data[li].uv) for li in loops]
            faces.append({"loops": loops, "p": p, "uv": uv, "area": nl / 2.0})

        for idxs in _uv_islands(faces):
            area = 0.0
            weighted = 0.0
            for i in idxs:
                f = faces[i]
                for k in range(1, len(f["loops"]) - 1):
                    g = _uv_axis_gradient([f["p"][0], f["p"][k], f["p"][k + 1]],
                                          [f["uv"][0], f["uv"][k], f["uv"][k + 1]], 0)
                    if g is not None:
                        weighted += f["area"] * g
                        area += f["area"]
            if area <= 0.0:
                continue
            if (weighted / area) * want > 0:
                continue                       # this island already reads forwards
            us = [q[0] for i in idxs for q in faces[i]["uv"]]
            mid = (min(us) + max(us)) / 2.0
            for i in idxs:
                for li in faces[i]["loops"]:
                    u, v = uvl.data[li].uv
                    uvl.data[li].uv = (2.0 * mid - u, v)
            fixed[cap] += len(idxs)
            fixed["islands"] += 1
    return fixed


def join_parts(parts, name):
    """Import every part, convert it to file space, shift it, remap its UVs, join.

    The offset is applied AFTER `CONV`, deliberately. In Blender's own axes the
    imported bus runs along Y (its height is Z), while the FBX file space this
    writes has the length on Z -- `CONV` is exactly that relabelling. Translating
    a part by (0, 0, offset) before CONV would therefore move it vertically, and
    did: the trailer tyres ended up with no geometry under them. Converting each
    part first makes the offset mean what the spec says, in the same space the
    bone positions are written in.

    Overlapping halves are expected and correct: the rib sleeves interleave, so the
    two bodies share ~1.2 m of z at the bellows.
    """
    objs = []
    for i, p in enumerate(parts):
        o = import_obj(p["in"])
        o.data.transform(CONV)                    # CS1 metres -> file space cm
        if p.get("offset_z"):
            o.data.transform(Matrix.Translation((0.0, 0.0, p["offset_z"] * CM)))
        qx, qy = p["quadrant"]
        remap_quadrant(o, qx, qy)
        o.name = f"_part_{i}"
        objs.append(o)
    bpy.ops.object.select_all(action="DESELECT")
    for o in objs:
        o.select_set(True)
    bpy.context.view_layer.objects.active = objs[0]
    if len(objs) > 1:
        bpy.ops.object.join()
    mesh = bpy.context.view_layer.objects.active
    mesh.name = name
    mesh.data.name = name
    return mesh


def islands_of(mesh):
    """Connected components as lists of vertex indices, via a bmesh edge walk."""
    bm = bmesh.new(); bm.from_mesh(mesh.data); bm.verts.ensure_lookup_table()
    seen, out = set(), []
    for v in bm.verts:
        if v.index in seen:
            continue
        stack, comp = [v], []
        seen.add(v.index)
        while stack:
            x = stack.pop(); comp.append(x.index)
            for e in x.link_edges:
                w = e.other_vert(x)
                if w.index not in seen:
                    seen.add(w.index); stack.append(w)
        out.append(comp)
    bm.free()
    return out


def bbox_cm(mesh):
    vs = [v.co for v in mesh.data.vertices]
    return ([min(v[k] for v in vs) for k in range(3)],
            [max(v[k] for v in vs) for k in range(3)])


for lod in spec["lods"]:
    bpy.ops.wm.read_factory_settings(use_empty=True)
    mesh = join_parts(lod["parts"], lod["name"])   # already in file space (cm)
    pillar = drop_articulation_pillar(mesh) if lod.get("drop_pillar", True) else {}
    caps = fix_end_caps(mesh) if lod.get("fix_caps", True) else {}
    lo, hi = bbox_cm(mesh)
    # The Nova's CS1 mesh already faces +Z, which is CS2's front, so there is no
    # 180 deg turn here (contrast GOMP36PH, whose CS1 mesh faced -Z).
    shift = spec.get("shift", 0.0) * CM
    if shift:
        mesh.data.transform(Matrix.Translation((0.0, 0.0, shift)))
        lo, hi = bbox_cm(mesh)

    bones = [(P + "_RootBone", 0.0, 0.0, None)]
    for t in spec["tyres"]:
        bones.append((f"{P}_{t['name']}", t["z"] * CM + shift, t["y"] * CM,
                      t["x"] * CM, P + "_RootBone"))  # spec z is CS1, unshifted
    arm = build_armature(P + "_Armature", bones)

    groups = {b.name: mesh.vertex_groups.new(name=b.name) for b in arm.data.bones}
    counts = {k: 0 for k in groups}
    vl = mesh.data.vertices
    for comp in islands_of(mesh):
        cx = sum(vl[i].co.x for i in comp) / len(comp)
        target = P + "_RootBone"
        best = None
        for t in spec["tyres"]:
            tz, ty, tx = t["z"] * CM + shift, t["y"] * CM, t["x"] * CM
            if (cx > 0) != (tx > 0):
                continue                      # wrong side of the bus
            gate = (t["r"] + GATE_SLACK_M) * CM
            r = max(((vl[i].co.y - ty) ** 2 + (vl[i].co.z - tz) ** 2) ** 0.5 for i in comp)
            # a trim sliver can sit inside the tyre disc; a wheel part spans the
            # disc and has real vertices
            if r <= gate and len(comp) >= MIN_WHEEL_VERTS and (best is None or r < best):
                best = r
                target = f"{P}_{t['name']}"
        groups[target].add(comp, 1.0, "REPLACE")
        counts[target] += len(comp)
    empty = [k for k, v in counts.items() if v == 0]
    assert not empty, f"{lod['name']}: bones with no weighted vertex: {empty}"

    export_rigged(mesh, arm, lod["out"])
    report["lods"].append({
        "out": lod["out"], "name": lod["name"],
        "bboxCm": [[round(v, 2) for v in lo], [round(v, 2) for v in hi]],
        "shiftCm": round(shift, 3),
        "capsFixed": caps,
        "pillarDropped": pillar,
        "tris": len(mesh.data.polygons),
        "vertsPerBone": counts,
        "bones": [{"name": b.name, "headCm": [round(c, 2) for c in b.head_local]}
                  for b in arm.data.bones],
    })

print("JSON:" + json.dumps(report))
