"""Rig a conformed CS1 *bus* mesh for CS2: one rigid bone per tyre, at the wheel centre.

Usage:  blender -b --python tools/blender/rig_enviro500.py -- <spec.json>

spec = {
  "prefix": "GOEnviro500",                       # bone prefix = asset name
  "lods": [{"in": "a.obj", "out": "b.fbx", "name": "GOEnviro500"}, ...],
  "tyres": {                                     # GAME space, metres, x,y,z
    "TyreFrontL": [-1.2747, 0.6067,  4.0965],
    "TyreFrontR": [ 1.2814, 0.6067,  4.0965],
    ...
  },
  "tyre_radius": 0.6077,                         # wheel radius from CS1 m_tyres
  "tyre_reach": 1.25,                            # island follows a tyre when every
                                                 # vertex is within radius*reach (m)
  "flip_front": false,                           # rotate 180 about Y (see below)
  "logo_islands": [[u0, u1, v0, v1]]             # optional, as in rig_train.py
}

Why a separate tool from rig_train.py
-------------------------------------
A train's bones are bogies on the centreline: "the island lies in this z-window".
A bus's bones are wheels, off the centreline, and the role that matters is
SteeringTire/RollingTire -- CS2 reads the bone's own x, y and z:

  * VehicleInitializeSystem.cs:99-140 counts `(type - 4) <= 1 || type == FixedTire`,
    i.e. exactly RollingTire/SteeringTire/FixedTire, and averages their z into
    `m_PivotOffset`. With no tyre typed at all it silently falls back to
    `m_Size.xz * (0.45, 0.3)` -- a rig that is "wired" and "invented" look the
    same, so the roles are the whole point.
  * ObjectInterpolateSystem.cs:3436-3470 spins a RollingTire by
    `dot(delta, forward) / m_ObjectPosition.y`: a wheel bone at y=0 spins at the
    wrong rate by a factor of the radius. At x=0 it also trips the
    "all tyres on the centreline" penalty at VehicleInitializeSystem.cs:150-165.

So a tyre bone goes at the wheel centre, in x, y and z, and weights are assigned
by *which wheel the island actually is*, not by a z window: the CS1 body's floor
island is one long slab whose centroid passes within 0.6 m of a rear tyre, so a
centroid-nearest rule eats the floor. The measured discriminator on the Enviro
500 is the maximum YZ distance from a wheel centre: every wheel island is within
0.755 m, the next-nearest body island is at 2.742 m. `tyre_reach` * radius is
that threshold; the side gate `sign(centroid x) == sign(wheel x)` keeps a left
island off a right-hand wheel on a short wheelbase.

Axes: the vertices end up cm-baked, Y up, +Z = the vehicle's front -- the same
file space rig_train.py writes, because it is what CS2's importer reads (it
multiplies raw coordinates by 0.01 and ignores node transforms).
"""
import bpy, bmesh, sys, os, json, math
from mathutils import Matrix

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fbxrig import CM, CONV, build_armature, export_rigged
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import uvaudit

spec = json.load(open(sys.argv[sys.argv.index("--") + 1]))
P = spec["prefix"]
RAD = float(spec.get("tyre_radius", 0.6))
REACH = float(spec.get("tyre_reach", 1.25)) * RAD * CM      # in cm, file space
report = {"lods": [], "spec": {"tyre_radius": RAD, "tyre_reach": spec.get("tyre_reach", 1.25)}}


def import_mesh(path):
    """Import an OBJ or FBX and hand back the single mesh object."""
    if path.lower().endswith(".obj"):
        bpy.ops.wm.obj_import(filepath=path)
    else:
        bpy.ops.import_scene.fbx(filepath=path)
    for o in list(bpy.data.objects):
        if o.type != "MESH":
            bpy.data.objects.remove(o)
    meshes = [o for o in bpy.data.objects if o.type == "MESH"]
    assert len(meshes) == 1, f"{path}: expected one mesh, found {len(meshes)}"
    mesh = meshes[0]
    bpy.context.view_layer.objects.active = mesh
    mesh.select_set(True)
    bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)
    return mesh


def reflect_u_in_rects(mesh, rects, tol=2e-3):
    """Reflect u about the centre of each uv rect, for faces that sample it.

    Unlike `mirror_u_all` (which flips the whole atlas and therefore also swaps
    the two END caps' artwork), this touches only the named atlas rectangles: the
    flank livery bands. A face belongs to a rect when its uv box lies inside
    rect +-tol; its slots then get u -> (u0+u1) - u, which maps the rect onto
    itself, so the face keeps sampling the same pixels and only the direction it
    is traversed in reverses.
    """
    uvl = mesh.data.uv_layers.active or mesh.data.uv_layers[0]
    hit, moved = 0, 0
    boxes = []
    for u0, u1, v0, v1 in rects:
        boxes.append((u0 - tol, u1 + tol, v0 - tol, v1 + tol))
    for poly in mesh.data.polygons:
        us = [uvl.data[li].uv[0] for li in poly.loop_indices]
        vs = [uvl.data[li].uv[1] for li in poly.loop_indices]
        box = (min(us), max(us), min(vs), max(vs))
        for u0, u1, v0, v1 in boxes:
            if box[0] >= u0 and box[1] <= u1 and box[2] >= v0 and box[3] <= v1:
                mid2 = (u0 + tol) + (u1 - tol)     # u0+u1 of the UNpadded rect
                for li in poly.loop_indices:
                    uvl.data[li].uv = (mid2 - uvl.data[li].uv[0], uvl.data[li].uv[1])
                    moved += 1
                hit += 1
                break
    return {"faces": hit, "slots": moved, "rects": [list(r) for r in rects]}


def repair_logo_uvs(mesh, islands):
    """Same repair as rig_train.py -- per loop slot, never per vertex."""
    me = mesh.data
    uvl = me.uv_layers.active or me.uv_layers[0]
    verts, normals, uvs, vtris, loop_of = [], [], [], [], []
    for poly in me.polygons:
        corner = []
        for li in poly.loop_indices:
            vi = me.loops[li].vertex_index
            co, nrm = me.vertices[vi].co, me.vertices[vi].normal
            corner.append(len(verts))
            verts.append((co.x, co.y, co.z))
            normals.append((nrm.x, nrm.y, nrm.z))
            uvs.append([round(uvl.data[li].uv[0], 7), round(uvl.data[li].uv[1], 7)])
            loop_of.append(li)
        for k in range(1, len(corner) - 1):
            vtris.append((corner[0], corner[k], corner[k + 1]))
    before = uvaudit.audit(verts, uvs, vtris, normals, islands)
    res = uvaudit.repair(verts, uvs, vtris, normals, islands)
    after = uvaudit.audit(verts, uvs, vtris, normals, islands)
    moved = {si for r in res["face"] for si in vtris[r["face"]]}
    for si in moved:
        uvl.data[loop_of[si]].uv = (uvs[si][0], uvs[si][1])

    def rows(a):
        return [{"face": d["face"],
                 "handed": None if d["handed"] is None else round(d["handed"], 4),
                 "du_along_length": round(d["du_along_length"], 4)} for d in a["logo"]]
    return {"logoFacesBefore": rows(before), "logoFacesAfter": rows(after),
            "flipped": res["flipped"], "rects": res["rects"],
            "rectsFlipped": res["rectsFlipped"], "islands": [list(i) for i in islands]}


for lod in spec["lods"]:
    bpy.ops.wm.read_factory_settings(use_empty=True)
    mesh = import_mesh(lod["in"])
    mesh.name = lod["name"]; mesh.data.name = lod["name"]
    mesh.data.transform(CONV)                       # vertices now cm, Y up, +Z front
    tyres = {n: (x, y, z) for n, (x, y, z) in spec["tyres"].items()}
    if spec.get("flip_front"):
        # CS1 body shell faces -Z and CS2 wants +Z: turn the mesh AND the wheels.
        mesh.data.transform(Matrix.Rotation(math.pi, 4, "Y"))
        tyres = {n: (-x, y, -z) for n, (x, y, z) in tyres.items()}

    root = P + "_RootBone"
    bones = [(root, 0.0, 0.0, None)]
    bones += [(f"{P}_{n}", z * CM, y * CM, x * CM, root) for n, (x, y, z) in tyres.items()]
    arm = build_armature(P + "_Armature", bones)
    groups = {b.name: mesh.vertex_groups.new(name=b.name) for b in arm.data.bones}
    counts = {k: 0 for k in groups}

    # Per-island assignment. The island table is printed in the report: it is the
    # evidence that the threshold is not tuned to this one asset by luck.
    bm = bmesh.new(); bm.from_mesh(mesh.data); bm.verts.ensure_lookup_table()
    seen, islands = set(), []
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
        islands.append(comp)

    table = []
    for comp in islands:
        xs = [bm.verts[i].co.x for i in comp]
        ys = [bm.verts[i].co.y for i in comp]
        zs = [bm.verts[i].co.z for i in comp]
        xc = sum(xs) / len(xs)
        best, best_d = root, float("inf")
        for n, (tx, ty, tz) in tyres.items():
            if (tx > 0) != (xc > 0):               # a left island cannot be a right wheel
                continue
            d = max(math.hypot(bm.verts[i].co.y - ty * CM, bm.verts[i].co.z - tz * CM)
                    for i in comp)
            if d < best_d:
                best, best_d = f"{P}_{n}", d
        if best_d > REACH:
            best = root
        groups[best].add(comp, 1.0, "REPLACE")
        counts[best] += len(comp)
        table.append({"bone": best, "verts": len(comp),
                      "rmax_m": round(best_d / CM, 4) if best_d != float("inf") else None,
                      "x": [round(min(xs) / CM, 3), round(max(xs) / CM, 3)],
                      "y": [round(min(ys) / CM, 3), round(max(ys) / CM, 3)],
                      "z": [round(min(zs) / CM, 3), round(max(zs) / CM, 3)]})
    bm.free()

    empty = [n for n, c in counts.items() if c == 0]
    assert not empty, f"{lod['name']}: bones with no weighted vertex would be dropped: {empty}"

    logo_islands = spec.get("logo_islands")
    uv_report = repair_logo_uvs(mesh, logo_islands) if logo_islands else None
    mirror_report = None
    if spec.get("mirror_u_all"):
        done = 0
        for uvl in mesh.data.uv_layers:
            for d in uvl.data:
                d.uv = (1.0 - d.uv[0], d.uv[1])
                done += 1
        mirror_report = {"mirroredSlots": done}
    local_report = None
    if spec.get("u_reflect_rects"):
        local_report = reflect_u_in_rects(mesh, spec["u_reflect_rects"])

    export_rigged(mesh, arm, lod["out"])
    report["lods"].append({"out": lod["out"], "vertsPerBone": counts,
                           "bones": [b.name for b in arm.data.bones],
                           "islands": table, "logoUV": uv_report,
                           "uReflect": local_report})

print("JSON:" + json.dumps(report))
