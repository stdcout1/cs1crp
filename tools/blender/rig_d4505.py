"""Rig a conformed CS1 **bus** mesh for CS2: one bone per wheel, at the wheel's real x.

Usage:  blender -b --python tools/blender/rig_d4505.py -- <spec.json>

Why this is not `rig_train.py`
------------------------------
A train's bogie bones sit on the centreline and its islands are picked by a
z-window. A bus needs neither: CS2's `CarPrefab` drives `SteeringTire` bones off
their own x (`ObjectInterpolateSystem.CalculateSteeringRadius`), the wheels are
solid discs at six known centres, and the artwork (livery bands, badges, door
frames) must NOT follow a wheel because it spans the whole flank. So the weight
rule here is a cylinder: an island belongs to a wheel only if every one of its
vertices lies within the tyre radius of that wheel's axis and within a narrow
x-slab across it. Everything else -- 54% of the body's vertices on the D4505 --
follows the root bone and stays rigid.

The two magic numbers are measured, not chosen: with `radius + 0.02 m` and
`|x - tyre_x| <= 0.30 m` the six wheels take exactly 115 vertices each and every
vertex of the body lands in exactly one bone, with no island split across two
(see docs/optimize/ddgo.md).

Handedness of the OBJ dump
--------------------------
`tools/dump.py` writes Unity vertices as-is into a Wavefront OBJ. Unity is
left-handed, OBJ is right-handed, and no axis is negated in between, so the mesh
arrives reflected: the artwork reads backwards on every face of the model. The
check that separates "the dump is reflected" from "the texture is flipped" is
`uvaudit`'s handedness, which is camera-independent and measured off the dumped
normals:

    as dumped   311 unmirrored / 1223 mirrored  (20.3% readable)
    x negated  1223 unmirrored /  311 mirrored  (79.7% readable)

and confirming it with a render instead of the metric is impossible in principle
-- a mirrored picture and a mirrored model look identical. So the spec states the
parity (`"parity": "negate_x"`) rather than leaving it to the caller's eye.
Negating x also inverts face winding, which is why `flip_normals()` is applied:
otherwise every triangle is back-facing and the exporter writes inverted normals.

Everything is done in FBX *file* space: centimetres, Y up, +Z = the bus's front
(vanilla `Bus03` puts `TireFront` at +z, and the CS1 tyre table agrees: the single
front axle at z=+3.199, the rear tandem at -5.374 and -6.456).

spec = {
  "prefix": "GOMCID4505",
  "source": "…/Cube_Instance.obj",       # CS1 dump, metres
  "parity": "negate_x",                  # see above; "none" to trust the dump
  "bones": [                             # GAME space, metres; x may be signed
    {"name": "TireFront_L", "x": -1.0474, "y": 0.5035, "z": 3.1991, "role": "SteeringTire"},
    ...
  ],
  "wheel": {"radius": 0.5155, "xband": 0.30, "eps": 0.02},
  "lods": [{"out": "…/X.fbx", "name": "X", "max_tris": null},
           {"out": "…/X_LOD1.fbx", "name": "X_LOD1", "max_tris": 420}]
}

A LOD with `max_tris` is built by culling whole islands, smallest surface area
first, and it never culls: the largest island of every wheel bone (a bone with no
weighted vertex can be dropped by the native FBX importer), or the island that
sets any of the six bounding-box faces (so the LOD keeps the LOD0 extent).
"""
import bpy, bmesh, sys, os, json, math
from mathutils import Matrix

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fbxrig import CM, CONV, build_armature, export_rigged

spec = json.load(open(sys.argv[sys.argv.index("--") + 1]))
P = spec["prefix"]
report = {"lods": []}


def load_obj(path):
    """Read the dump's OBJ keeping the per-corner (v, vt, vn) triples."""
    v, vt, vn, faces = [], [], [], []
    for line in open(path, encoding="utf-8"):
        p = line.split()
        if not p:
            continue
        if p[0] == "v":
            v.append(tuple(map(float, p[1:4])))
        elif p[0] == "vt":
            vt.append(tuple(map(float, p[1:3])))
        elif p[0] == "vn":
            vn.append(tuple(map(float, p[1:4])))
        elif p[0] == "f":
            corners = []
            for c in p[1:]:
                a = c.split("/")
                corners.append((int(a[0]) - 1,
                                int(a[1]) - 1 if len(a) > 1 and a[1] else None,
                                int(a[2]) - 1 if len(a) > 2 and a[2] else None))
            for i in range(1, len(corners) - 1):
                faces.append((corners[0], corners[i], corners[i + 1]))
    return v, vt, vn, faces


def build_mesh(v, vt, vn, faces, name, parity):
    """One Blender mesh with the dump's parity corrected, in the dump's own topology.

    The dump writes `f a/a/a b/b/b c/c/c` -- one index shared by position, uv and
    normal. So the mesh is built from the unique vertex list, NOT from per-corner
    copies: copying would give 4602 vertices instead of 1492 and would turn every
    triangle into its own island, which silently breaks both the island weighting
    rule and the LOD culler that relies on it.
    """
    sx = -1.0 if parity == "negate_x" else 1.0
    assert all(c[0] == c[1] == c[2] for tri in faces for c in tri), \
        "dump is not index-shared (v/vt/vn differ); per-corner build needed"

    verts = [(sx * x, y, z) for (x, y, z) in v]
    norms = [(sx * x, y, z) for (x, y, z) in vn]
    tris = [tuple(c[0] for c in tri) for tri in faces]
    if sx < 0:
        # a mirror inverts winding; swap two corners so the face normal agrees with
        # the dumped normal again (otherwise every triangle exports back-facing)
        tris = [(t[0], t[2], t[1]) for t in tris]

    me = bpy.data.meshes.new(name)
    me.from_pydata(verts, [], tris)
    me.update()
    uvl = me.uv_layers.new(name="UVMap")
    for poly in me.polygons:
        for li in poly.loop_indices:
            uvl.data[li].uv = vt[me.loops[li].vertex_index]
    me.normals_split_custom_set_from_vertices(norms)
    return me


def islands_of(me):
    bm = bmesh.new(); bm.from_mesh(me); bm.verts.ensure_lookup_table()
    seen, comps = set(), []
    for vert in bm.verts:
        if vert.index in seen:
            continue
        stack, comp = [vert], []
        seen.add(vert.index)
        while stack:
            x = stack.pop(); comp.append(x.index)
            for e in x.link_edges:
                w = e.other_vert(x)
                if w.index not in seen:
                    seen.add(w.index); stack.append(w)
        comps.append(comp)
    bm.free()
    return comps


def wheel_for(comp, verts, wheels, radius, xband, eps):
    """The wheel bone an island belongs to, or None. Cylinder + x-slab, all verts."""
    for b in wheels:
        ok = True
        for i in comp:
            x, y, z = verts[i]
            if abs(x - b["x"]) > xband:
                ok = False; break
            if (y - b["y"]) ** 2 + (z - b["z"]) ** 2 > (radius + eps) ** 2:
                ok = False; break
        if ok:
            return b["name"]
    return None


def area_of(comp, verts, tris):
    """Summed triangle area of the islands' faces, in cm^2 (used only for ranking)."""
    want = set(comp)
    a = 0.0
    for t in tris:
        if t[0] in want:
            p, q, r = (verts[t[0]], verts[t[1]], verts[t[2]])
            ax = (q[0] - p[0], q[1] - p[1], q[2] - p[2])
            bx = (r[0] - p[0], r[1] - p[1], r[2] - p[2])
            cx = (ax[1] * bx[2] - ax[2] * bx[1], ax[2] * bx[0] - ax[0] * bx[2],
                  ax[0] * bx[1] - ax[1] * bx[0])
            a += 0.5 * math.sqrt(cx[0] ** 2 + cx[1] ** 2 + cx[2] ** 2)
    return a


for lod in spec["lods"]:
    bpy.ops.wm.read_factory_settings(use_empty=True)
    v, vt, vn, faces = load_obj(spec["source"])
    me = build_mesh(v, vt, vn, faces, lod["name"], spec.get("parity", "negate_x"))

    # NOT `CONV`: the dump's OBJ is already Y-up with +Z forward (the CS1 tyre
    # table's front axle at z=+3.199 agrees with the GO TRANSIT LED panel at the
    # +z end), which is exactly CS2's file space. CONV also applies Blender's
    # Z-up -> Y-up rotation and would tip the bus on its side. Only the metres ->
    # centimetres scale belongs here; `export_rigged` sets matrix_world =
    # CONV^-1 so the written nodes stay identity.
    # Ground the model: the CS1 source dips 11 mm below its own pivot (its tyre
    # bottoms sit at y = -0.0112 m, because the wheel centre is 0.5035 m up and the
    # tyre radius is 0.5155 m). CS2 places the prefab AT the prefab origin, so a mesh
    # whose lowest vertex is not 0 floats or sinks by exactly that much -- and
    # preflight measures it (`mesh.pivot_ground`, tolerance 1.0 raw unit = 1 cm).
    # Raise mesh and bones together so the wheels keep their true centres.
    dy = -min(vv.co[1] for vv in me.vertices) if spec.get("ground_to_zero", True) else 0.0
    if dy:
        me.transform(Matrix.Translation((0.0, dy, 0.0)))
    me.transform(Matrix.Scale(CM, 4))

    mesh = bpy.data.objects.new(lod["name"], me)
    bpy.context.collection.objects.link(mesh)
    bpy.context.view_layer.objects.active = mesh
    mesh.select_set(True)

    verts = [tuple(c) for c in (vv.co for vv in me.vertices)]
    tris = [tuple(p.vertices) for p in me.polygons]

    sx = -1.0 if spec.get("parity", "negate_x") == "negate_x" else 1.0

    # Side suffixes follow CS2, not the source. Vanilla Bus03 puts `TireFront_L` at
    # x = -1.08, so `_L` means "negative x in the shipped file". Negating the parity
    # moves the source's L wheel to +x, so the names have to be re-derived from the
    # final sign -- otherwise a left-labelled bone drives a right-hand wheel, which
    # no validator checks and nothing in a symmetric body render would reveal.
    def _side(x_final):
        return "_L" if x_final < 0 else "_R"

    def _normalise(bones):
        out, by_side = [], {}
        for b in bones:
            stem = b["name"][:-2] if b["name"].endswith(("_L", "_R")) else None
            final_x = sx * b["x"]
            name = (stem + _side(final_x)) if stem else b["name"]
            out.append(dict(b, name=name, x_final=final_x))
        # a duplicate name means two wheels landed on the same side: fail loudly
        names = [b["name"] for b in out]
        assert len(names) == len(set(names)), f"side normalisation collided: {names}"
        return out

    wheels = _normalise([b for b in spec["bones"]
                         if b.get("role") in ("SteeringTire", "RollingTire", "FixedTire")])
    # the mesh is in centimetres now, so the spec's metres have to come with it
    wheels = [dict(b, x=b["x_final"] * CM, y=b["y"] * CM + dy * CM, z=b["z"] * CM)
              for b in wheels]
    w = {k: spec["wheel"][k] * CM for k in ("radius", "xband", "eps")}

    # assign islands to bones BEFORE any culling so both LODs use the same rule
    assign = {}
    for comp in islands_of(me):
        assign[tuple(sorted(comp))] = wheel_for(comp, verts, wheels, w["radius"], w["xband"], w["eps"])

    if lod.get("max_tris"):
        budget = int(lod["max_tris"])
        n_tris = len(tris)
        comps = list(assign)
        # keep: every wheel's biggest island, and the islands that set each bbox face
        keep = set()
        per_bone = {}
        for comp in comps:
            b = assign[comp]
            if b:
                if b not in per_bone or len(comp) > len(per_bone[b]):
                    per_bone[b] = comp
        keep.update(tuple(sorted(c)) for c in per_bone.values())
        lo = [min(p[i] for p in verts) for i in range(3)]
        hi = [max(p[i] for p in verts) for i in range(3)]
        for axis in range(3):
            for side in (0, 1):
                target = hi[axis] if side else lo[axis]
                for comp in comps:
                    if any(abs(verts[i][axis] - target) < 0.5 for i in comp):
                        keep.add(comp)
        # rank the rest by area, ascending, and cull until the budget is met
        rest = sorted((c for c in comps if c not in keep),
                      key=lambda c: area_of(list(c), verts, tris))
        drop = set()
        for comp in rest:
            if n_tris <= budget:
                break
            faces_of = sum(1 for t in tris if t[0] in set(comp))
            # a triangle belongs to exactly one island (islands are vertex-disjoint)
            n_tris -= faces_of
            drop.add(comp)
        keep_idx = {i for comp in comps if comp not in drop for i in comp}
        bm = bmesh.new(); bm.from_mesh(me); bm.verts.ensure_lookup_table()
        bmesh.ops.delete(bm, geom=[vv for vv in bm.verts if vv.index not in keep_idx],
                         context="VERTS")
        bm.to_mesh(me); bm.free()
        me.update()
        verts = [tuple(c) for c in (vv.co for vv in me.vertices)]
        assign = {}
        for comp in islands_of(me):
            assign[tuple(sorted(comp))] = wheel_for(comp, verts, wheels, w["radius"], w["xband"], w["eps"])

    me.name = lod["name"]; mesh.name = lod["name"]

    bones = [(P + "_RootBone", 0.0, 0.0, 0.0, None)]
    # the same parity as the geometry, or the wheel bones sit mirrored from the
    # wheels they own (sx is defined above, in the same units)
    all_bones = _normalise(spec["bones"])
    bones += [(f"{P}_{b['name']}", b["z"] * CM, b["y"] * CM + dy * CM, b["x_final"] * CM,
               P + "_RootBone") for b in all_bones]
    arm = build_armature(P + "_Armature", bones)
    groups = {b.name: mesh.vertex_groups.new(name=b.name) for b in arm.data.bones}
    counts = {k: 0 for k in groups}
    split = 0
    for comp, bone in assign.items():
        target = f"{P}_{bone}" if bone else P + "_RootBone"
        comp = [i for i in comp if i < len(me.vertices)]
        if not comp:
            continue
        groups[target].add(comp, 1.0, "REPLACE")
        counts[target] += len(comp)

    export_rigged(mesh, arm, lod["out"])
    report["lods"].append({
        "out": lod["out"], "name": lod["name"],
        "verts": len(me.vertices), "tris": len(me.polygons),
        "vertsPerBone": counts, "bones": [b.name for b in arm.data.bones],
    })

print("JSON:" + json.dumps(report))
