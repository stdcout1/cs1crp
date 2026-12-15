"""Turn a CS1 mesh DUMP (OBJ) into the intermediate FBX that `rig_train.py` expects.

Run:

    blender -b --python tools/blender/obj_conform.py -- <in.obj> <out.fbx> <name>

Why this exists
---------------
The recon dump (`out/recon/<package>/meshes/*.obj`) is an OBJ, not an FBX, and
`tools/blender/rig_train.py` starts from an *FBX* because it relies on one
property an OBJ import does not give you: after `bpy.ops.wm.obj_import` with the
default axes the mesh is already in Blender space (X = width, Y = length, Z = up)
in METRES, and `rig_train.py` then applies `fbxrig.CONV` to bake centimetres and
the file-space axes. Conforming the OBJ here, before the rig, keeps that
pipeline intact:

    obj_conform.py  obj -> intermediate.fbx      (Blender space, metres)
    rig_train.py    intermediate.fbx -> shipped   (CONV + bones + weights)

Two things this script deliberately does NOT do, both of which are traps:

  * It does not bake `CONV`. `rig_train.py` applies it; applying it here as well
    leaves the mesh in file space before the rig and the second application turns
    a 21.25 m car into a 21.25 m car lying on its side inside a 0.21 m frame.
  * It does not flip the model. Which end is the nose is per-asset data and lives
    in `ports/<Name>.rig.json` as `flip_front`, where it is reviewable next to the
    bone positions it has to agree with.

The export uses the repo's own `fbxrig.export_params()`, so the intermediate is
written with the same exporter settings as the shipped FBX -- and a round trip
through those settings is lossless: measured on a 3834-vertex car body, importing
`Object001.obj`, exporting and re-importing gives identical bounds to 4 decimal
places ([-1.4145, -10.6243, -0.0] .. [1.4145, 10.6243, 3.2861] both times).
"""
import os
import sys

import bpy

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fbxrig import export_params


def main():
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    if len(argv) < 3:
        raise SystemExit("obj_conform.py: usage -- <in.obj> <out.fbx> <name>")
    src, dst, name = argv[0], argv[1], argv[2]
    if not os.path.exists(src):
        raise SystemExit(f"obj_conform.py: input does not exist: {src}")

    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.wm.obj_import(filepath=src)
    meshes = [o for o in bpy.data.objects if o.type == "MESH"]
    # A CS1 dump is one object per mesh file. More than one means the OBJ carried
    # groups, and silently picking the first would ship a body without its bogies.
    if len(meshes) != 1:
        raise SystemExit(f"obj_conform.py: {os.path.basename(src)} imported {len(meshes)} "
                         f"mesh objects, expected exactly 1")
    mesh = meshes[0]
    bpy.context.view_layer.objects.active = mesh
    mesh.select_set(True)
    bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)
    mesh.name = name
    mesh.data.name = name

    vs = [v.co for v in mesh.data.vertices]
    lo = [round(min(c[i] for c in vs), 4) for i in range(3)]
    hi = [round(max(c[i] for c in vs), 4) for i in range(3)]
    tris = sum(len(p.vertices) - 2 for p in mesh.data.polygons)
    print("CONFORM", [name, len(vs), tris, lo, hi])

    d = os.path.dirname(os.path.abspath(dst))
    if d:
        os.makedirs(d, exist_ok=True)
    bpy.ops.object.select_all(action="DESELECT")
    mesh.select_set(True)
    bpy.context.view_layer.objects.active = mesh
    params = export_params(dst)
    params["object_types"] = {"MESH"}
    bpy.ops.export_scene.fbx(**params)
    print("WROTE", dst)


main()
