"""Rig a conformed CS1 train mesh for CS2: a rigid armature with per-island weights.

Usage:  blender -b --python tools/blender/rig_train.py -- <spec.json>

spec = {
  "prefix": "MP36PH_Loco",                 # bone prefix = mesh prefab first token
  "lods": [{"in": "a.fbx", "out": "b.fbx", "name": "MP36PH_Loco"}, ...],
  "bogies":   {"BogieFront": [z, y], "BogieRear": [z, y]},     # GAME space, metres
  "walkways": {"WalkwayRear": [z, y]},     # a front engine has no WalkwayFront
  "bogie_half_len": 2.0,                    # island must lie within z +- this
  "bogie_max_y": 1.4,                       # ...and below this height
  "flip_front": true,                       # turn 180 deg so the cab faces +Z
  "logo_islands": [[u0, u1, v0, v1]],      # atlas rect of the text/decal island
  "logo_bands":  [[u0, u1, v0, v1]]        # FULL-WIDTH row: reflect u once for the band
}

UV repair
---------
`logo_islands` names the atlas rectangle that carries text or a badge. A face
sampling it with negative UV handedness (u running the wrong way when the
surface is seen from outside) is mirrored: the glyphs come out back to front.
The CS1 art shares one logo rectangle between both flanks and the mesh runs u
the same way on both, so both flanks sampled it backwards -- that is what put
an "OG" on the MP36PH. `uvaudit.repair` reflects each mirrored rect's u about
its own u-centre, which keeps every face sampling the same rectangle of the
atlas while reversing the direction it is traversed in -- so nothing else on the
body moves.

Doing it here, in the stage that writes the shipped FBX, means a re-run of the
port cannot reintroduce the defect. The rectangles are per-asset data, so they
live in ports/*.rig.json rather than in this script.

`logo_bands` is the OTHER repair, for a full-width livery row, and the two are
not interchangeable. `uvaudit.repair` reflects each face about its own uv box;
that is correct for one badge quad sampling the whole rect, and wrong for a band
made of hundreds of one- and two-face tiles -- reflecting each tile in place
mirrors the tile and leaves the TILE ORDER reversed. So a band gets ONE
reflection about the band's own u-centre, applied to every face inside it.

A whole-atlas `u' = 1 - u` is neither of these and must not be used as a
shortcut: for a full-width band it happens to be the same reflection, but for
every small island it is a REMAP that sends the face to different artwork. On
the T1 that turned the wheels into door panels. The band test is the correct
scope, and `tests/test_port_ttc_t1.py` pins that the wheels keep source UVs.

Everything is done in FBX *file* space: centimetres, Y up, +Z = the train's
front (vanilla BogieFront sits at +z, WalkwayRear at -z). The mesh and the
armature objects get matrix_world = conv^-1, so Blender's export conversion
cancels and every node in the written FBX is identity. That matters because
CS2 reads bone localPosition straight from the node and bind poses from the
cluster; a -90 deg / x100 Armature node would leave the two disagreeing.

Weights are rigid (1.0) and assigned per connected island: an island that
lies entirely within a bogie's z-window and below bogie_max_y follows that
bogie, everything else follows RootBone.
"""
import bpy, bmesh, sys, os, json
from mathutils import Matrix

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fbxrig import CM, CONV, build_armature, export_rigged
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import uvaudit

spec = json.load(open(sys.argv[sys.argv.index("--") + 1]))
P = spec["prefix"]
report = {"lods": []}


def repair_logo_uvs(mesh, islands):
    """Undo the mirrored-U logo sampling described in the module docstring.

    Works on the mesh's UV loop layer -- the same numbers Blender writes into the
    per-corner UV stream the exporter emits, so the audit reported here is read
    off the real data.

    One slot per LOOP, deliberately. Blender stores a UV per loop, not per
    vertex, and a vertex on a UV seam carries different coordinates in each face
    that uses it. Folding loops together by (vertex, u, v) looks harmless --
    coincident UVs merge -- but on the cab's end panel the badge quad shares its
    seam vertices with the panel slices around it, so a merged slot would drag
    those neighbours along with the reflection. Keying on the loop keeps every
    face's UVs its own, which is both what Blender stores and what the artist
    draws.
    """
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
            "rectsFlipped": res["rectsFlipped"],
            "islands": [list(i) for i in islands]}


def reflect_bands(mesh, bands):
    """Reflect u once across each full-width band, for every face inside it.

    A band is a livery row hundreds of faces long whose tiles each sample a
    slice of it. Reflecting a tile about its OWN box (what `uvaudit.repair`
    does) mirrors each tile in place and leaves the tile ORDER reversed, which
    reads as garbled text; reflecting the whole band about the band's centre
    reverses the order AND each tile, which reads correctly. That is why this is
    a separate operation from `repair_logo_uvs`, and why a whole-atlas
    `u' = 1 - u` is not a shortcut for it -- that remaps small islands (wheels,
    doors) onto unrelated atlas art.

    Returns per-band face/slot counts, so a stale rect shows up as 0 faces in
    the build log rather than as a silently unchanged render.
    """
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

    before = uvaudit.audit(verts, uvs, vtris, normals, bands)

    # Collect every slot first, then reflect, so each slot moves exactly once
    # even if a face sits on the boundary of two bands.
    per_band = []
    band_slots = set()
    for band in bands:
        faces = uvaudit.logo_faces(verts, uvs, vtris, normals, [band])
        slots = {s for f in faces for s in vtris[f.index]}
        mid = (band[0] + band[1]) / 2.0
        entry = {"band": list(band), "faces": len(faces),
                 "slots": len(slots), "u_mid": round(mid, 6)}
        per_band.append(entry)
        if not faces:
            entry["warning"] = "no faces sample this band -- the rect is stale"
            continue
        signs = [f.handedness() for f in faces]
        npos = sum(1 for h in signs if h is not None and h > 0)
        nneg = sum(1 for h in signs if h is not None and h < 0)
        entry["signs"] = {"correct": npos, "mirrored": nneg}
        # Reflect ONLY what is demonstrably mirrored. A band that already reads
        # correctly is not a defect to fix, and reflecting it would break it --
        # that is exactly what happened to the T1 LOD1, whose 6 band faces come
        # from a different (box-mapped) atlas layout and were never reversed.
        if npos and nneg:
            raise SystemExit(
                f"rig_train.py: band {band} holds {npos} correctly-read and {nneg} "
                f"mirrored faces; one band cannot legitimately need both")
        if not nneg:
            entry["skipped"] = "already reads correctly; not reflected"
            continue
        for s in slots - band_slots:
            uvs[s][0] = 2.0 * mid - uvs[s][0]
        band_slots |= slots

    for s in band_slots:
        uvl.data[loop_of[s]].uv = (uvs[s][0], uvs[s][1])

    after = uvaudit.audit(verts, uvs, vtris, normals, bands)

    def summary(a):
        return {"correct": sum(1 for d in a["logo"]
                               if d["handed"] is not None and d["handed"] > 0),
                "mirrored": sum(1 for d in a["logo"]
                                if d["handed"] is not None and d["handed"] < 0)}

    return {"bands": per_band, "slotsReflected": len(band_slots),
            "before": summary(before), "after": summary(after)}


for lod in spec["lods"]:
    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.import_scene.fbx(filepath=lod["in"])
    for o in list(bpy.data.objects):
        if o.type != "MESH":                       # strip stray Camera/Light/Empty
            bpy.data.objects.remove(o)
    meshes = [o for o in bpy.data.objects if o.type == "MESH"]
    assert len(meshes) == 1, f"{lod['in']}: expected one mesh, found {len(meshes)}"
    mesh = meshes[0]
    bpy.context.view_layer.objects.active = mesh
    mesh.select_set(True)
    bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)
    mesh.name = lod["name"]; mesh.data.name = lod["name"]
    mesh.data.transform(CONV)                       # vertices now in file space (cm)
    if spec.get("flip_front"):
        # CS1 meshes face -Z; CS2 trains face +Z (BogieFront at +z). Turn 180 about Y.
        import math
        mesh.data.transform(Matrix.Rotation(math.pi, 4, "Y"))

    bones = [(P + "_RootBone", 0.0, 0.0, None)]
    bones += [(f"{P}_{n}", z * CM, y * CM, P + "_RootBone") for n, (z, y) in spec["bogies"].items()]
    bones += [(f"{P}_{n}", z * CM, y * CM, P + "_RootBone") for n, (z, y) in spec.get("walkways", {}).items()]
    arm = build_armature(P + "_Armature", bones)
    arm_data = arm.data

    groups = {b.name: mesh.vertex_groups.new(name=b.name) for b in arm_data.bones}
    counts = {k: 0 for k in groups}
    half = spec.get("bogie_half_len", 2.0) * CM
    maxy = spec.get("bogie_max_y", 1.4) * CM
    bm = bmesh.new(); bm.from_mesh(mesh.data); bm.verts.ensure_lookup_table()
    seen = set()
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
        zs = [bm.verts[i].co.z for i in comp]
        ys = [bm.verts[i].co.y for i in comp]
        target = P + "_RootBone"
        for n, (zc, _) in spec["bogies"].items():
            if min(zs) >= zc * CM - half and max(zs) <= zc * CM + half and max(ys) <= maxy:
                target = f"{P}_{n}"
        # Walkway bones: islands wholly at that end, near the bone's height. A bone
        # with no weighted vertex can be dropped by the native FBX importer, so a
        # walkway must own at least the coupler.
        for n, (zc, yc) in spec.get("walkways", {}).items():
            reach = spec.get("walkway_reach", 0.8) * CM
            near_end = (max(zs) <= zc * CM + reach) if zc < 0 else (min(zs) >= zc * CM - reach)
            if near_end and min(ys) >= yc * CM - 1.5 * CM and max(ys) <= yc * CM + 1.5 * CM:
                target = f"{P}_{n}"
        groups[target].add(comp, 1.0, "REPLACE")
        counts[target] += len(comp)
    bm.free()

    islands = spec.get("logo_islands")
    uv_report = repair_logo_uvs(mesh, islands) if islands else None
    bands = spec.get("logo_bands")
    if bands:
        band_report = reflect_bands(mesh, bands)
        uv_report = dict(uv_report or {})
        uv_report["bands"] = band_report

    export_rigged(mesh, arm, lod["out"])
    report["lods"].append({"out": lod["out"], "vertsPerBone": counts,
                           "bones": [b.name for b in arm_data.bones],
                           "logoUV": uv_report})

print("JSON:" + json.dumps(report))
