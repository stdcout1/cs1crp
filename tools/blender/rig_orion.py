"""Rig a CS1 road vehicle (bus/car) for CS2: tyre bones at the real wheel centres.

Run inside Blender, driven by `ports/<Name>.rig.json`:

    blender -b --python tools/blender/rig_orion.py -- ports/TTCOrionVII.rig.json

What is different from `rig_train.py`
-------------------------------------
A train has two bogies on the centreline. A bus has one steering axle and one or
more driven axles, and every tyre is *outboard*: left and right tyres of the same
axle sit ~2.3 m apart. CS2 reads those coordinates:

* `ObjectInterpolateSystem` `case BoneType.SteeringTire:` rotates the wheel by
  `atan((bone.z - pivotOffset) / (steeringRadius - bone.x))`, so a bone at x=0
  makes the radius collapse and the wheel swings through the body.
* `case BoneType.RollingTire:` spins by `dot(a, b) / max(0.01, bone.y)`, so bone
  y must be the tyre radius above the ground, not 0.

So this script differs from the train one in exactly two ways: bones are given an
explicit x (which `fbxrig.build_armature` already accepts as a 5-tuple), and
vertices are assigned to a tyre by a *radial* test around the measured axle
centre rather than by a bbox window. The armature creation and the FBX export are
still `fbxrig.build_armature` / `fbxrig.export_rigged` -- there is one
implementation of "write a rigged FBX", not two.

Why a radial test and not a bbox window
---------------------------------------
The first attempt selected every vertex within +-0.62 m of the axle z and below
1.25 m. That selects 1533 of 4543 vertices -- and it also selects the *wheel
arch*, the painted fender cut-out that surrounds the tyre, because the arch bbox
is centred on the same z as the tyre. Weighting the arch to the tyre bone makes
the bodywork rotate with the wheel. Measured on this asset: the arch island
(spans z 3.368..4.590) and the tread ring (spans z 3.487..4.453) have the *same*
bbox centre, so no centre-based test can separate them.

A tyre is a body of revolution about the axle, so its vertices lie at a constant
radius from the axle line. The arch does not. The test is therefore

    max over the island of hypot(y - axle_y, z - axle_z) <= radius * 1.12

per island, with the island's mean x sign choosing left vs right. That rejects
the arch (reaches ~0.90 m from the axle on a 0.485 m tyre) and keeps every part
of the wheel: hub, rim, tread and the red rim decal.

Islands are the unit of assignment, and weighting is rigid 1.0, matching
`rig_train.py`: a bus body is a hard shell, and a partially weighted vertex
stretches the paint. An island that is not a tyre goes to the root bone.

The mirrored-artwork repair
---------------------------
Every face of this mesh measures the SAME UV handedness on both flanks (610 of
615 +X faces and 487 of 509 -X faces negative), where a correct two-sided livery
measures OPPOSITE signs. The visible defect is the destination sign: the raw dump
renders "54 LAURENCE EAST" in mirror image, while the shipped CS1 screenshot
`TTC_Orion_VII_SteamPreview.png` shows it reading normally.

The fix is to reflect U about ONE rect -- the destination-sign island, atlas
u 0.225..0.495 x v 0.950..1.001 -- and nothing else. Three candidate repairs were
rendered against that ground-truth screenshot and two were rejected:

* reflecting EVERY UV island makes the sign read correctly but scrambles the
  flank livery: the two flank bands in the atlas are different views of the bus,
  not mirror images of each other, so reflecting both swaps skirt stripe, window
  band and wheel-arch geometry between the two sides.
* mirroring the mesh about X also makes the sign read correctly, but it moves the
  passenger doors from +X to -X. CS1's own `VehicleInfo.m_doors` puts both doors
  at x = +1.30 and the door islands measure x = +1.24..+1.27, so the geometry
  agrees with the data and must not be mirrored.
* reflecting only the sign rect: sign reads correctly, both flanks keep their own
  artwork, doors stay on +X. This is the one that matches the reference.

This is the same operation, and the same reasoning, as `uvaudit.repair` for the
MP36PH logo: reflect a rect about its own u-centre, so the faces keep sampling
exactly the same rectangle of the atlas and only the direction they are traversed
in reverses. The rect is per-LOD data in `ports/<Name>.rig.json`, because it is a
fact about one atlas: the LOD uses a 128x128 atlas with its own layout, and
applying the body's rect there matched 3 unrelated slots and corrupted them.
"""
import bpy
import bmesh
import json
import math
import os
import sys
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fbxrig import CM, CONV, build_armature, export_rigged  # noqa: E402

# A tyre island must reach no further than this multiple of the tyre radius from
# the axle. Measured: tread/hub/rim all reach 0.99-1.01 x radius; the wheel arch
# reaches ~1.86 x. 1.12 keeps a margin for float noise and LOD boxes without
# admitting an arch.
RADIUS_TOLERANCE = 1.12


def islands_of(bm):
    """Connected vertex components, as lists of bmesh vert indices."""
    seen = set()
    out = []
    for v in bm.verts:
        if v.index in seen:
            continue
        stack, comp = [v], []
        seen.add(v.index)
        while stack:
            x = stack.pop()
            comp.append(x.index)
            for e in x.link_edges:
                w = e.other_vert(x)
                if w.index not in seen:
                    seen.add(w.index)
                    stack.append(w)
        out.append(comp)
    return out


def classify(verts, islands, tyres, tolerance=RADIUS_TOLERANCE):
    """Assign each island to a tyre bone, or to the root.

    `verts` is [(x, y, z)] in FBX file space (cm). `tyres` is
    {bone name: (x_cm, y_cm, z_cm, radius_cm)}. Returns {bone: [vert index]},
    with a "root" key holding everything unclaimed.

    `tolerance` is per LOD, because the LOD's tyres are boxes, not discs: measured
    corner reach is 1.15-1.30 x radius on `Group_031` against 0.99-1.01 x on
    `Group_032`. See the spec's `radiusToleranceWhy`.
    """
    claim = {"root": []}
    detail = {}
    for comp in islands:
        pts = [verts[i] for i in comp]
        cx = sum(p[0] for p in pts) / len(pts)
        best, best_r = None, None
        for name, (tx, ty, tz, radius) in tyres.items():
            # A tyre may only claim an island on its own side of the vehicle. The
            # left/right tyres of one axle are ~2.3 m apart and their z, y and
            # radius are nearly identical, so the side split is the only thing
            # that tells them apart.
            if (cx > 0) != (tx > 0):
                continue
            reach = max(math.hypot(p[1] - ty, p[2] - tz) for p in pts)
            if reach <= radius * tolerance and (best_r is None or reach < best_r):
                best, best_r = name, reach
        key = best or "root"
        claim.setdefault(key, []).extend(comp)
        d = detail.setdefault(key, {"islands": 0, "verts": 0})
        d["islands"] += 1
        d["verts"] += len(comp)
    return claim, detail


def uv_islands(mesh):
    """Group UV corners into islands: faces joined where they share a UV slot.

    Two faces that meet in 3D are only in the same UV island if they also share
    the SAME uv coordinate, which is what makes a seam a seam. Returns a list of
    lists of uv-loop indices.
    """
    me = mesh.data
    uvl = me.uv_layers.active or me.uv_layers[0]
    parent = list(range(len(uvl.data)))

    def find(a):
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    by_uv = defaultdict(list)
    for poly in me.polygons:
        loops = list(poly.loop_indices)
        for li in loops:
            u, v = uvl.data[li].uv
            by_uv[(round(u, 6), round(v, 6))].append(li)
        for li in loops[1:]:
            union(loops[0], li)
    for group in by_uv.values():
        for li in group[1:]:
            union(group[0], li)

    islands = defaultdict(list)
    for li in range(len(uvl.data)):
        islands[find(li)].append(li)
    return list(islands.values())


def reflect_rect_uvs(mesh, rects):
    """Reflect whole UV ISLANDS about each island's own u-centre.

    `rects` is [(u0, u1, v0, v1)] with v measured from the BOTTOM of the atlas; a
    rect names a slot the artwork lives in, not a region to reflect piecemeal.

    The unit of repair is the island, and an island is reflected only when ALL of
    its corners lie inside one rect. That is the whole point: reflecting a subset
    of an island's corners shears the artwork (a rect boundary cutting a face
    moves some of its corners and not others), and reflecting a whole set of
    islands about ONE shared centre moves each island to a different place in the
    atlas than it started -- both happen to look like a repair on the sign that
    straddles the boundary and leave the other one untouched.

    Measured on TTCOrionVII with the previous per-corner implementation and a
    single rect u 0.225..0.495: the rear sign island (u 0.0029..0.2485) had 41 of
    its 348 corners moved, all of them at its right-hand end, and the front sign
    island (u 0.2310..0.4694) was reflected about 0.36108 -- 0.011 off its own
    centre 0.35, i.e. very nearly the identity. Checking that the glyphs read the
    right way round exposed it: a two-colour atlas split down the middle of each
    slot showed the tail reversed before the repair and correct after, and showed
    the NOSE still reversed after it.

    Returns a per-rect report with the island count and each island's span, which
    doubles as the evidence that the rect matched something -- an empty rect is a
    silent no-op and must not look like a successful repair, and an island that
    straddles a rect boundary is reported as `partialIslands` rather than moved.
    """
    me = mesh.data
    uvl = me.uv_layers.active or me.uv_layers[0]
    islands = uv_islands(mesh)
    report = []
    for (u0, u1, v0, v1) in rects:
        inside, partial, moved = [], [], []
        for isl in islands:
            n_in = sum(1 for li in isl
                       if u0 <= uvl.data[li].uv[0] <= u1 and v0 <= uvl.data[li].uv[1] <= v1)
            if n_in == 0:
                continue
            if n_in == len(isl):
                inside.append(isl)
            else:
                partial.append({"slots": len(isl), "inside": n_in})
        for isl in inside:
            us = [uvl.data[li].uv[0] for li in isl]
            c = (min(us) + max(us)) / 2.0
            for li in isl:
                uvl.data[li].uv = (2.0 * c - uvl.data[li].uv[0], uvl.data[li].uv[1])
            moved.append({"slots": len(isl), "uCentre": round(c, 5),
                          "uSpanBefore": [round(min(us), 5), round(max(us), 5)]})
        report.append({"rect": [u0, u1, v0, v1],
                       "islands" : len(moved), "slots": sum(m["slots"] for m in moved),
                       "reflected": bool(moved), "moved": moved,
                       "partialIslands": partial})
    return report


def measure_handedness(mesh):
    """Mean UV handedness sign per dominant-normal axis, before and after repair.

    Coordinate-free, in the sense of `tools/preflight.py::handedness_of`: the sign
    of cross(dp/du, dp/dv) . n per face, grouped by the dominant axis of n. What
    matters for a two-sided livery is whether the two X flanks end up OPPOSITE.
    """
    me = mesh.data
    uvl = me.uv_layers.active or me.uv_layers[0]
    sums = defaultdict(float)
    counts = defaultdict(int)
    for poly in me.polygons:
        if len(poly.vertices) < 3:
            continue
        idx = list(poly.vertices)[:3]
        uvp = list(poly.loop_indices)[:3]
        p0, p1, p2 = (me.vertices[i].co for i in idx)
        n = (p1 - p0).cross(p2 - p0)
        if n.length < 1e-9:
            continue
        n.normalize()
        ax = max(range(3), key=lambda i: abs(n[i]))
        key = "%s%s" % ("XYZ"[ax], "+" if n[ax] > 0 else "-")
        t0, t1, t2 = (uvl.data[li].uv for li in uvp)
        du1, du2 = t1 - t0, t2 - t0
        r = du1[0] * du2[1] - du2[0] * du1[1]
        if abs(r) < 1e-12:
            continue
        d1, d2 = p1 - p0, p2 - p0
        T = (d1 * du2[1] - d2 * du1[1]) / r
        B = (d2 * du1[0] - d1 * du2[0]) / r
        val = T.cross(B).dot(n)
        sums[key] += 1.0 if val > 0 else -1.0
        counts[key] += 1
    return {k: (1 if sums[k] > 0 else -1) for k in sums}


def build(spec_path):
    with open(spec_path, encoding="utf-8") as fh:
        spec = json.load(fh)
    prefix = spec["prefix"]
    report = {"spec": os.path.basename(spec_path), "lods": []}

    for lod in spec["lods"]:
        bpy.ops.wm.read_factory_settings(use_empty=True)
        bpy.ops.wm.obj_import(filepath=os.path.abspath(lod["in"]))
        for o in list(bpy.data.objects):
            if o.type != "MESH":
                bpy.data.objects.remove(o)
        meshes = [o for o in bpy.data.objects if o.type == "MESH"]
        assert len(meshes) == 1, "%s: expected one mesh, found %d" % (lod["in"], len(meshes))
        mesh = meshes[0]
        bpy.context.view_layer.objects.active = mesh
        mesh.select_set(True)
        bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)

        # File space: centimetres, Y up, +Z = the front. CONV is the same matrix
        # export_rigged cancels, so what is measured here is what CS2 reads.
        mesh.data.transform(CONV)
        if spec.get("flip_front"):
            mesh.data.transform(mathutils_rotation_y(math.pi))

        handed_before = measure_handedness(mesh)
        uv_report = []
        rects = lod.get("uvFixRects", [])
        if rects:
            uv_report = reflect_rect_uvs(mesh, rects)
        handed_after = measure_handedness(mesh)

        bm = bmesh.new()
        bm.from_mesh(mesh.data)
        bm.verts.ensure_lookup_table()
        verts = [(v.co.x, v.co.y, v.co.z) for v in bm.verts]
        comps = islands_of(bm)
        bm.free()

        lo = (min(v[0] for v in verts), min(v[1] for v in verts), min(v[2] for v in verts))
        hi = (max(v[0] for v in verts), max(v[1] for v in verts), max(v[2] for v in verts))

        # Tyre geometry, measured rather than trusted: the spec gives the CS1
        # wheel centre and radius in metres, and the island pass refines the
        # centre from the vertices that actually form the wheel.
        tyres = {}
        for name, (tx, ty, tz, radius) in lod["tyres"].items():
            tyres[name] = (tx * CM, ty * CM, tz * CM, radius * CM)
        claim, detail = classify(verts, comps, tyres,
                                 tolerance=float(lod.get("radiusTolerance", RADIUS_TOLERANCE)))

        # Put each tyre bone on the axle the geometry actually has, rather than on
        # the coordinate CS1's `m_tyres` happens to list. The seeds above are only
        # used to *classify* vertices; the bone then moves to the centre of the
        # vertices it claimed. This matters because CS1 stores five tyre entries for
        # four wheels here (a duplicated rear hub) and its rear-left x is 8 cm
        # inboard of the rear-right, so the seeds are not symmetric axle centres.
        if spec.get("refineCentresFromGeometry", True):
            for name in list(tyres):
                idxs = claim.get(name) or []
                if not idxs:
                    continue
                xs = [verts[i][0] for i in idxs]
                ys = [verts[i][1] for i in idxs]
                zs = [verts[i][2] for i in idxs]
                seed_x, _sy, _sz, radius = tyres[name]
                # y and z always come from the geometry: y is the axle height
                # (it drives `RollingTire`'s spin) and z is where the axle is.
                # x is refined only when the island actually has axial thickness.
                # On `Group_031` each tyre is a FLAT PLANE at |x| = 1.2674, so its
                # bbox centre is the outer skin, not the axle; taking it would
                # push the LOD wheels 12 cm outboard and skew the steering radius.
                # The body's wheels are real discs 26 cm thick, so there the
                # measured centre is the correct one.
                thick = (max(xs) - min(xs)) > spec.get("axleThicknessCm", 2.0)
                tx = (min(xs) + max(xs)) / 2.0 if thick else seed_x
                tyres[name] = (tx,
                               (min(ys) + max(ys)) / 2.0,
                               (min(zs) + max(zs)) / 2.0,
                               (max(ys) - min(ys)) / 2.0 or radius)

        # Bone names carry the asset prefix because CS2's importer AND
        # `tools/preflight.py` both require it (`rig.foreign_bone`): a bone whose
        # name does not start with `<Name>_` is reported as somebody else's.
        # `boneRoles` in ports/<Name>.state.json then keys on these exact names.
        bones = [(prefix + "_RootBone", 0.0, 0.0, None)]
        bones += [(prefix + "_" + name, tz, ty, tx, prefix + "_RootBone")
                  for name, (tx, ty, tz, _r) in sorted(tyres.items())]
        arm = build_armature(prefix + "_Armature", bones)

        groups = {b.name: mesh.vertex_groups.new(name=b.name) for b in arm.data.bones}
        for key, idxs in claim.items():
            gname = prefix + "_RootBone" if key == "root" else prefix + "_" + key
            if idxs:
                groups[gname].add(idxs, 1.0, "REPLACE")

        # A mesh still named Group_032 creates "Group_032 Mesh", not
        # "<asset> Mesh". The vehicle rig cannot be replayed by asset name.
        mesh.name = mesh.data.name = lod["name"]
        export_rigged(mesh, arm, os.path.abspath(lod["out"]))

        per_bone = {k: v for k, v in sorted(detail.items())}
        report["lods"].append({
            "out": lod["out"], "name": lod["name"],
            "verts": len(verts), "islands": len(comps),
            "bbox": [round(c, 2) for c in (*lo, *hi)],
            "perBone": per_bone,
            "bones": sorted(b.name for b in arm.data.bones),
            "tyres": {k: [round(c, 2) for c in v] for k, v in tyres.items()},
            "handednessBefore": handed_before,
            "handednessAfter": handed_after,
            "uvFix": uv_report,
        })

    print("JSON:" + json.dumps(report))


def mathutils_rotation_y(radians):
    from mathutils import Matrix
    return Matrix.Rotation(radians, 4, "Y")


if __name__ == "__main__":
    argv = sys.argv[sys.argv.index("--") + 1:]
    build(argv[0])
