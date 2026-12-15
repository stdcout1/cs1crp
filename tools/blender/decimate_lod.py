"""Decimate a rigged train LOD1 FBX into a LOD2 with the same rig.

Usage:  blender -b --python tools/blender/decimate_lod.py -- <in_LOD1.fbx> <out_LOD2.fbx> <name> [max_tris]

<in> is a rig_train.py output (cm-baked vertices, identity nodes, one skinned mesh).
<name> is the mesh node name in the new file (e.g. GOMP36PH_LOD2). max_tris
defaults to 300; CS2's prop budget for a LOD2 is 10-500.

The CS1 conformed meshes are hundreds of tiny disconnected islands (a window is a
quad, a bogie plate is a box; the biggest island is 21 vertices), so Blender's
edge-collapse Decimate has nothing to merge and, where it does, pulls vertices
outside the silhouette (tried: roof +10 cm, nose -16 cm). The LOD2 is therefore made
by culling whole islands, smallest surface area first, until the budget is met.
What it never culls:

* the KEEP_PER_BONE largest islands of every non-root bone (the rig must survive:
  a bone with no weighted vertex can be dropped by the native FBX importer),
* the island that sets each of the six bounding-box faces (the LOD2 keeps the
  LOD1 extent, so the prop does not change size or snapping at the switch).

The vertex groups come straight from the LOD1 (islands never merge, so weights stay
rigid 1.0), the bone list and positions are read back from the LOD1 armature, and
the file is written by fbxrig.export_rigged, the same writer rig_train.py uses.
Prints JSON:{...} with the numbers; asserts on any weight, bone or bbox regression.
"""
import bpy, bmesh, sys, os, json
from mathutils import Matrix

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fbxrig import build_armature, export_rigged

KEEP_PER_BONE = 2
BBOX_TOL_CM = 0.5

argv = sys.argv[sys.argv.index("--") + 1:]
src, dst, name = argv[0], argv[1], argv[2]
max_tris = int(argv[3]) if len(argv) > 3 else 300

bpy.ops.wm.read_factory_settings(use_empty=True)
bpy.ops.import_scene.fbx(filepath=src)
armatures = [o for o in bpy.data.objects if o.type == "ARMATURE"]
meshes = [o for o in bpy.data.objects if o.type == "MESH"]
assert len(armatures) == 1 and len(meshes) == 1, f"{src}: want 1 armature + 1 mesh, got {len(armatures)}+{len(meshes)}"
old_arm, mesh = armatures[0], meshes[0]
arm_name = old_arm.name
# Mesh data is already in FBX file space (cm); the importer only hangs a 0.01 / 90 deg
# armature node above it.
assert mesh.matrix_basis == Matrix.Identity(4), "LOD1 mesh node is not identity"

# Bones as rig_train wrote them: (name, z cm, y cm, parent). Heads are (0, y, z) in armature
# space; the importer returns them with float noise (47.999996), rounded back to 1e-3 cm so
# the new nodes match the LOD1's exactly (noise shows up as a Lcl Scaling of 0.99999994).
bones = [(b.name, round(b.head_local.z, 3), round(b.head_local.y, 3), b.parent.name if b.parent else None)
         for b in old_arm.data.bones]
bone_names = [b[0] for b in bones]
group_name = {g.index: g.name for g in mesh.vertex_groups}


def bbox(obj):
    vs = [v.co for v in obj.data.vertices]
    return [[min(v[i] for v in vs) for i in range(3)], [max(v[i] for v in vs) for i in range(3)]]


lod1_tris = sum(len(p.vertices) - 2 for p in mesh.data.polygons)
lod1_box = bbox(mesh)

# ---- 1. islands: bone, triangles, area -------------------------------------------------
bm = bmesh.new(); bm.from_mesh(mesh.data); bm.verts.ensure_lookup_table(); bm.faces.ensure_lookup_table()
deform = bm.verts.layers.deform.verify()
seen, islands = set(), []
for v in bm.verts:
    if v.index in seen:
        continue
    stack, comp = [v], []
    seen.add(v.index)
    while stack:
        x = stack.pop(); comp.append(x)
        for e in x.link_edges:
            w = e.other_vert(x)
            if w.index not in seen:
                seen.add(w.index); stack.append(w)
    owners = {group_name[g] for x in comp for g in x[deform].keys()}
    assert len(owners) == 1, f"island at vertex {v.index} is weighted to {owners}; rig weights are not per-island"
    faces = {f for x in comp for f in x.link_faces}
    islands.append({"verts": comp, "faces": faces, "bone": owners.pop(),
                    "tris": sum(len(f.verts) - 2 for f in faces), "area": sum(f.calc_area() for f in faces)})

# ---- 2. keep: bone islands and bbox-defining islands first, then biggest-first to budget --
root = bones[0][0]
islands.sort(key=lambda i: -i["area"])
keep = []
for b in bone_names:
    if b != root:
        keep += [i for i in islands if i["bone"] == b][:KEEP_PER_BONE]
for k in range(3):
    for pick in (min, max):
        keep.append(pick(islands, key=lambda i: pick(v.co[k] for v in i["verts"])))
keep = list({id(i): i for i in keep}.values())
tris = sum(i["tris"] for i in keep)
keep_ids = {id(i) for i in keep}
for i in islands:
    if id(i) not in keep_ids and tris + i["tris"] <= max_tris:
        keep.append(i); keep_ids.add(id(i)); tris += i["tris"]
drop_faces = [f for i in islands if id(i) not in keep_ids for f in i["faces"]]
bmesh.ops.delete(bm, geom=drop_faces, context="FACES")
loose = [v for v in bm.verts if not v.link_faces]
bmesh.ops.delete(bm, geom=loose, context="VERTS")
bm.to_mesh(mesh.data); bm.free()

# ---- 4. rig it back up and write --------------------------------------------------------
lod2_tris = sum(len(p.vertices) - 2 for p in mesh.data.polygons)
lod2_box = bbox(mesh)
per_bone = {b: 0 for b in bone_names}
for v in mesh.data.vertices:
    for g in v.groups:
        assert abs(g.weight - 1.0) < 1e-6, f"vertex {v.index} lost its rigid weight ({g.weight})"
        per_bone[group_name[g.group]] += 1
for b, n in per_bone.items():
    assert n > 0, f"bone {b} owns no vertex in the LOD2; the importer could drop it"
for k in range(3):
    for side in (0, 1):
        assert abs(lod2_box[side][k] - lod1_box[side][k]) <= BBOX_TOL_CM, \
            f"LOD2 bbox moved {lod2_box[side][k] - lod1_box[side][k]:.2f} cm on axis {k} ({'max' if side else 'min'}): {lod1_box} -> {lod2_box}"
assert 10 <= lod2_tris <= 500, f"LOD2 has {lod2_tris} tris, outside CS2's 10-500 budget"

bpy.data.objects.remove(old_arm)
mesh.name = name; mesh.data.name = name
arm = build_armature(arm_name, bones)
export_rigged(mesh, arm, dst)
print("JSON:" + json.dumps({"out": dst, "lod1Tris": lod1_tris, "lod2Tris": lod2_tris,
                            "islands": len(islands), "keptIslands": len(keep),
                            "vertsPerBone": per_bone, "bboxCm": {"lod1": lod1_box, "lod2": lod2_box}}))
