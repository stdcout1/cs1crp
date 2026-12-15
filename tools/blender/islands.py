import bpy, sys, json, bmesh
argv = sys.argv[sys.argv.index("--")+1:]
bpy.ops.wm.read_factory_settings(use_empty=True)
bpy.ops.import_scene.fbx(filepath=argv[0])
o=[o for o in bpy.data.objects if o.type=="MESH"][0]
bm=bmesh.new(); bm.from_mesh(o.data); bm.verts.ensure_lookup_table()
M=o.matrix_world
seen=set(); isl=[]
for v in bm.verts:
    if v.index in seen: continue
    stack=[v]; comp=[]; seen.add(v.index)
    while stack:
        x=stack.pop(); comp.append(x.index)
        for e in x.link_edges:
            y=e.other_vert(x)
            if y.index not in seen: seen.add(y.index); stack.append(y)
    ws=[M@bm.verts[i].co for i in comp]
    isl.append({"n":len(comp),"min":[round(min(w[k] for w in ws),3) for k in range(3)],"max":[round(max(w[k] for w in ws),3) for k in range(3)]})
isl.sort(key=lambda d:d["min"][1])
print("JSON:"+json.dumps(isl))
