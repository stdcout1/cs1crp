"""Derive LOD1 from a reviewed rigid vehicle without changing atlases or bones.

blender -b --factory-startup --python-exit-code 1 -P tools/blender/vehicle_lod.py -- \
    ProjectFiles/GOMCID4505 out/check 0.55

Writes a candidate to a separate directory. Render both sides before replacing
the shipped LOD. A correct extent and nonempty clusters don't prove an intact
shell: deleting disconnected islands can remove a whole side panel.
"""
from pathlib import Path
import sys

import bpy
from mathutils import Matrix

here = Path(__file__).resolve().parent
sys.path[:0] = [str(here), str(here.parent)]
from fbxbin import FbxFile
from fbxrig import build_armature, export_rigged


def build(folder: Path, out: Path, ratio: float):
    if not 0 < ratio < 1 or folder.resolve() == out.resolve():
        raise ValueError("expected a separate output folder and a fractional ratio")
    stem = folder.name
    source = folder / (stem + ".fbx")
    raw = FbxFile.load(source)
    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.import_scene.fbx(filepath=str(source.resolve()))
    old, = [o for o in bpy.data.objects if o.type == "ARMATURE"]
    mesh, = [o for o in bpy.data.objects if o.type == "MESH"]
    assert mesh.matrix_basis == Matrix.Identity(4)
    # File space is cm, +Z forward. Reading these from Blender's evaluated
    # armature would mix in the export rotation. Keep the outboard X as well.
    bones = []
    for model in raw.models("LimbNode"):
        key = raw.obj_name(model)
        bone = old.data.bones[key]
        x, y, z = raw.model_transform(model).get("Lcl Translation", (0, 0, 0))
        bones.append((key, z, y, x, bone.parent.name if bone.parent else None))
    arm_name = old.name
    bpy.data.objects.remove(old, do_unlink=True)
    mesh.parent = None
    mesh.matrix_basis = Matrix.Identity(4)
    mesh.modifiers.clear()
    bpy.context.view_layer.objects.active = mesh
    mesh.select_set(True)
    mod = mesh.modifiers.new("Vehicle LOD", "DECIMATE")
    mod.ratio = ratio
    mod.use_collapse_triangulate = True
    if stem == "GOMCID4505":
        # The long window panels need their edges more than the hubs do.
        bias = mesh.vertex_groups.new(name="LOD weights")
        body = mesh.vertex_groups[stem + "_RootBone"].index
        for v in mesh.data.vertices:
            bias.add([v.index], 0.2 if v.groups[0].group == body else 1, "REPLACE")
        mod.vertex_group = bias.name
        mod.vertex_group_factor = 12.0
    bpy.ops.object.modifier_apply(modifier=mod.name)
    if stem == "GOMCID4505":
        mesh.vertex_groups.remove(mesh.vertex_groups["LOD weights"])
    # Blender's collapse can leave vertices/edges with no incident face.
    # Exclude those *before* computing bounds or comparing to the importer.
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.select_all(action="SELECT")
    bpy.ops.mesh.delete_loose(use_verts=True, use_edges=True, use_faces=False)
    bpy.ops.object.mode_set(mode="OBJECT")
    # Keep collapsed wheels within their *own* source tyre radius, not
    # merely the overall box. Otherwise some will hop as the axle rotates.
    vertices = raw.vertices()
    ownership = raw.cluster_vertex_sets()
    limits = {}
    for key, z, y, x, parent in bones:
        if parent and ("Tire" in key or "Tyre" in key):
            radius = max(((vertices[i][1]-y)**2 + (vertices[i][2]-z)**2)**0.5
                         for i in ownership[key])
            limits[mesh.vertex_groups[key].index] = y, z, radius
    for vertex in mesh.data.vertices:
        if len(vertex.groups) != 1:
            raise ValueError("a vehicle vertex needs one rigid bone")
        limit = limits.get(vertex.groups[0].group)
        if limit:
            y, z, radius = limit
            dy, dz = vertex.co.y - y, vertex.co.z - z
            d = (dy*dy + dz*dz)**0.5
            if d > radius:
                vertex.co.y = y + dy * radius / d
                vertex.co.z = z + dz * radius / d
    # Edge collapse can push a tyre below the original ground plane.
    # Bound outliers, without rescaling the rest of the vehicle or its rig.
    lo, hi = raw.mesh_bounds()
    for vertex in mesh.data.vertices:
        for axis in range(3):
            vertex.co[axis] = min(max(vertex.co[axis], lo[axis]), hi[axis])
    mesh.data.update()
    mesh.name = mesh.data.name = stem + "_LOD1"
    arm = build_armature(arm_name, bones)
    out.mkdir(exist_ok=True, parents=True)
    path = out / (mesh.name + ".fbx")
    export_rigged(mesh, arm, str(path.resolve()))
    candidate = FbxFile.load(path)
    assert candidate.bones() == raw.bones()
    geometry, = candidate.geometries()
    indices = geometry.first("PolygonVertexIndex").props[0]
    assert {i if i >= 0 else ~i for i in indices} == set(range(len(candidate.vertices())))
    clusters = candidate.skin_clusters()
    assert set(candidate.bones()) == {key for key, count, rigid in clusters if count and rigid}
    delta = max(abs(a-b) for p, q in zip(raw.mesh_bounds(), candidate.mesh_bounds())
                for a, b in zip(p, q))
    before, after = (len(fbx.corner_arrays()["tris"]) for fbx in (raw, candidate))
    print("LOD", stem, before, "->", after, "extent delta (cm)", delta, clusters)
    assert 0 < after < before and delta <= 1.0


if __name__ == "__main__":
    src, dst, ratio = sys.argv[sys.argv.index("--") + 1:]
    build(Path(src), Path(dst), float(ratio))
