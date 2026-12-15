import bpy, sys, json
argv = sys.argv[sys.argv.index("--")+1:]
bpy.ops.wm.read_factory_settings(use_empty=True)
bpy.ops.import_scene.fbx(filepath=argv[0])
out = []
for o in bpy.data.objects:
    d = {"name": o.name, "type": o.type, "loc": list(o.location), "rot": list(o.rotation_euler), "scale": list(o.scale), "parent": o.parent.name if o.parent else None}
    if o.type == "MESH":
        import mathutils
        ws = [o.matrix_world @ v.co for v in o.data.vertices]
        d["verts"] = len(ws); d["tris"] = sum(len(p.vertices)-2 for p in o.data.polygons)
        d["min"] = [min(v[i] for v in ws) for i in range(3)]; d["max"] = [max(v[i] for v in ws) for i in range(3)]
        d["vgroups"] = [g.name for g in o.vertex_groups]; d["mods"] = [m.type for m in o.modifiers]
        d["uv"] = [u.name for u in o.data.uv_layers]; d["mats"] = [m.name if m else None for m in o.data.materials]
    if o.type == "ARMATURE":
        d["bones"] = [(b.name, b.parent.name if b.parent else None, list(b.head_local), list(b.tail_local)) for b in o.data.bones]
    out.append(d)
print("JSON:" + json.dumps(out))
