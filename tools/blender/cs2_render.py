"""Render a CS2 asset folder with the game's material conventions. Blender side.

Run through `tools/render.py`, which finds Blender and fills the arguments in:

    blender -b --python tools/blender/cs2_render.py -- <assetDir> <outDir> [opts]

`<assetDir>` is an *asset folder* (`<Name>.fbx` + `_LOD1.fbx` + the four PNGs),
i.e. exactly what the Asset Importer reads, so what is rendered here is what gets
imported -- not a re-authored copy.

The material is the CS2 prop/building layout, read the way the game reads it:

    _BaseColor    RGB diffuse (sRGB), A opacity
    _Normal       OpenGL tangent space, flat = (128,128,255)
    _MaskMap      R metallic, G coat, B unused (must be 0), A glossiness
    _ControlMask  R/G/B colour masks 1/2/3, A snow-remove

Glossiness is the inverse of roughness, so `Roughness = 1 - MaskMap.A`. `Coat`
becomes Principled `Coat Weight`. `_ControlMask` is loaded and reported but not
shaded: on a vehicle the livery is baked into the base colour and the mask is
all-zero, so it has nothing to drive (see `tools/tocs2.py`).

Output is a PNG per view plus one machine-readable line per view:

    VIEW {"name": "right", "file": "...", "azimuth": -90.0, "elevation": 0.0, ...}

The camera is ORTHOGRAPHIC and fit to the mesh bounds. Orthographic matters for
the one job this tool exists for: a mirrored texture must stay obvious, and a
perspective camera makes a mirror on the far side read ambiguously.

Orientation is derived from the asset, not assumed. Blender space after the FBX
import is X = width, Y = length, Z = up. Which end is the nose is read from the
rig: the front bogie or tyre bone’s length-axis sign. So `nose` and `front-quarter`
mean the same *thing* on every asset without a per-asset constant.
"""
import bpy
import json
import math
import os
import sys
from mathutils import Vector

# --------------------------------------------------------------------------- args

argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
if len(argv) < 2:
    sys.exit("usage: cs2_render.py -- <assetDir> <outDir> [--views a,b] [--res WxH] "
             "[--samples N] [--tag NAME] [--lod 0|1|2] [--engine EEVEE|CYCLES]")
asset_dir, out_dir = argv[0], argv[1]
opts = {}
i = 2
while i < len(argv):
    k = argv[i].lstrip("-")
    opts[k] = argv[i + 1] if i + 1 < len(argv) else ""
    i += 2

# Two different names, and conflating them was a bug: the ASSET name is what the
# files on disk are called (`<asset>_BaseColor.png`, `<asset>.fbx`), while the TAG
# only labels the output PNGs. `--tag v2` used to look for `v2.fbx` and die.
asset_name = os.path.basename(os.path.normpath(asset_dir))
lod = int(opts.get("lod", "0"))
mesh_name = asset_name + (f"_LOD{lod}" if lod else "")
name = opts.get("tag") or mesh_name
shared = {}
settings = os.path.join(asset_dir, "settings.json")
if lod and os.path.isfile(settings):
    with open(settings, encoding="utf-8-sig") as stream:
        shared = json.load(stream).get("sharedAssets") or {}
views = [v for v in opts.get("views", "right,left,front-quarter-left,top").split(",") if v]
res = opts.get("res", "1024x512")
res_w, res_h = (int(x) for x in res.lower().split("x"))
samples = int(opts.get("samples", "24"))
engine = opts.get("engine", "EEVEE")
os.makedirs(out_dir, exist_ok=True)


def tex_path(slot):
    key = f"{mesh_name}_{slot}.png"
    file = shared.get(key, key)
    # Only resolve this folder's maps. Never substitute main textures just
    # because an authored lower LOD happens to be missing its own atlas.
    if not file or os.path.basename(file) != file:
        sys.exit(f"unsupported texture reference: {key} -> {file!r}")
    p = os.path.abspath(os.path.join(asset_dir, file))
    if lod and not os.path.isfile(p):
        sys.exit(f"missing LOD texture: {key} -> {p}")
    return p if os.path.isfile(p) else None


def mesh_path():
    p = os.path.abspath(os.path.join(asset_dir, mesh_name + ".fbx"))
    if not os.path.isfile(p):
        sys.exit(f"missing {p}")
    return p


# ------------------------------------------------------------------------- scene

bpy.ops.wm.read_factory_settings(use_empty=True)
bpy.ops.import_scene.fbx(filepath=mesh_path())
meshes = [o for o in bpy.data.objects if o.type == "MESH"]
if not meshes:
    sys.exit(f"no mesh object in {mesh_path()}")
m = max(meshes, key=lambda o: len(o.data.polygons))

# Evaluated world-space vertices: the armature modifier is at rest, so this is the
# bind pose -- the same pose the game imports.
dg = bpy.context.evaluated_depsgraph_get()
ev = m.evaluated_get(dg)
me_ev = ev.to_mesh()
mw = ev.matrix_world
co = [mw @ v.co for v in me_ev.vertices]
lo = Vector((min(c.x for c in co), min(c.y for c in co), min(c.z for c in co)))
hi = Vector((max(c.x for c in co), max(c.y for c in co), max(c.z for c in co)))
ctr = (lo + hi) / 2
dims = hi - lo
ev.to_mesh_clear()
print("BBOX", [round(x, 3) for x in lo], [round(x, 3) for x in hi],
      "dims", [round(x, 3) for x in dims], "tris", sum(len(p.vertices) - 2 for p in m.data.polygons))

# Both the rail and road rigs encode the front axle. Never guess from the texture.
front_sign = 1.0
arms = [o for o in bpy.data.objects if o.type == "ARMATURE"]
front_bones = [(a, b) for a in arms for b in a.pose.bones
               if any(key in b.name for key in ("BogieFront", "TireFront", "TyreFront"))]
if front_bones:
    # World space, not bone space: the armature carries a scale/rotation of its own
    # (this asset's is scale 0.01 + 90 deg about X), so a bone head's local Y is not
    # the model's length axis. Use where the bone actually sits in the world.
    arm, bone = front_bones[0]
    head_y = (arm.matrix_world @ bone.head).y
    front_sign = 1.0 if head_y >= 0 else -1.0
    print("FRONT_BONE", bone.name, "world_y", round(head_y, 3), "sign", front_sign)
else:
    print("FRONT_BONE none; assuming +Y")

# ----------------------------------------------------------------------- material

img_bc = bpy.data.images.load(tex_path("BaseColor")) if tex_path("BaseColor") else None
img_nm = bpy.data.images.load(tex_path("Normal")) if tex_path("Normal") else None
img_mm = bpy.data.images.load(tex_path("MaskMap")) if tex_path("MaskMap") else None
img_cm = bpy.data.images.load(tex_path("ControlMask")) if tex_path("ControlMask") else None
for im in (img_nm, img_mm):
    if im:
        im.colorspace_settings.name = "Non-Color"

mat = bpy.data.materials.new(name)
nt = mat.node_tree
for n in list(nt.nodes):
    nt.nodes.remove(n)
out = nt.nodes.new("ShaderNodeOutputMaterial")
bsdf = nt.nodes.new("ShaderNodeBsdfPrincipled")
nt.links.new(bsdf.outputs["BSDF"], out.inputs["Surface"])

def add_tex(image, y):
    n = nt.nodes.new("ShaderNodeTexImage")
    n.image = image
    n.interpolation = "Linear"
    n.location = (-700, y)
    return n

if img_bc:
    t = add_tex(img_bc, 300)
    nt.links.new(t.outputs["Color"], bsdf.inputs["Base Color"])
    nt.links.new(t.outputs["Alpha"], bsdf.inputs["Alpha"])
if img_nm:
    t = add_tex(img_nm, 0)
    nmap = nt.nodes.new("ShaderNodeNormalMap")
    nmap.space = "TANGENT"
    if m.data.uv_layers:
        nmap.uv_map = m.data.uv_layers[0].name
    nmap.location = (-400, 0)
    nt.links.new(t.outputs["Color"], nmap.inputs["Color"])
    nt.links.new(nmap.outputs["Normal"], bsdf.inputs["Normal"])
if img_mm:
    t = add_tex(img_mm, -300)
    sep = nt.nodes.new("ShaderNodeSeparateColor")
    sep.mode = "RGB"
    sep.location = (-400, -300)
    nt.links.new(t.outputs["Color"], sep.inputs["Color"])
    nt.links.new(sep.outputs["Red"], bsdf.inputs["Metallic"])
    nt.links.new(sep.outputs["Green"], bsdf.inputs["Coat Weight"])
    # Blender 5.3's SeparateColor has no alpha output, so take glossiness from the
    # texture node's own Alpha socket -- same pixels, one less node to break.
    inv = nt.nodes.new("ShaderNodeMath")
    inv.operation = "SUBTRACT"
    inv.inputs[0].default_value = 1.0
    inv.location = (-200, -380)
    nt.links.new(t.outputs["Alpha"], inv.inputs[1])
    nt.links.new(inv.outputs["Value"], bsdf.inputs["Roughness"])

m.data.materials.clear()
m.data.materials.append(mat)

# --------------------------------------------------------------- lights and world
# Fixed key/fill/rim so two renders of two assets are comparable, and a shadow
# so the silhouette reads. Directions are in Blender world space; the key comes
# from front-left-above, which is the angle that shows the livery on both flanks.
sc = bpy.context.scene
sc.world = bpy.data.worlds.new("w")
sc.world.use_nodes = True
sc.world.node_tree.nodes["Background"].inputs[0].default_value = (0.18, 0.19, 0.21, 1)
sc.world.node_tree.nodes["Background"].inputs[1].default_value = 0.6

def add_sun(direction, energy, angle=0.12):
    """A sun whose light travels along `direction` (i.e. it sits the other way)."""
    d = bpy.data.lights.new("sun", "SUN")
    d.energy = energy
    d.angle = angle
    o = bpy.data.objects.new("sun", d)
    # A sun emits along its local -Z, so point local +Z away from `direction`.
    o.rotation_mode = "QUATERNION"
    o.rotation_quaternion = (-Vector(direction)).to_track_quat("Z", "Y")
    sc.collection.objects.link(o)
    return o

# Balanced on purpose: this render is looked at from both flanks to answer "is a
# texture mirrored", so no side may be the unlit one. A key from behind-above (the
# -Y/+Z quarter, which is where the nose is on this asset's layout-agnostic frame
# is irrelevant -- the lights are fixed in world space) plus symmetric side fills.
D = lambda az, el: Vector((-math.cos(math.radians(el)) * math.sin(math.radians(az)),
                           -math.cos(math.radians(el)) * math.cos(math.radians(az)),
                           -math.sin(math.radians(el))))
add_sun(D(0, 55), 3.4)        # key, from above and ahead
add_sun(D(-90, 20), 1.6)      # fill, +X flank
add_sun(D(90, 20), 1.6)       # fill, -X flank
add_sun(D(0, 15), 0.8)        # weak head-on fill so a nose view is not black

# ----------------------------------------------------------------------- renderer
sc.render.engine = "BLENDER_EEVEE" if engine == "EEVEE" else "CYCLES"
if engine == "EEVEE":
    sc.eevee.taa_render_samples = samples
else:
    sc.cycles.samples = samples
    sc.cycles.use_denoising = False
# Standard rather than AgX: the point is whether the *texture* is right, so the
# pixels must not be re-graded by a view transform the game does not use.
sc.view_settings.view_transform = "Standard"
sc.view_settings.look = "None"
sc.render.film_transparent = False
sc.render.image_settings.file_format = "PNG"
sc.render.image_settings.color_mode = "RGB"

cam_data = bpy.data.cameras.new("cam")
cam_data.type = "ORTHO"
cam = bpy.data.objects.new("cam", cam_data)
sc.collection.objects.link(cam)
sc.camera = cam

# Nominal views, in a nose-relative frame: azimuth 0 = eye ahead of the nose,
# +90 = starboard (the vehicle's right, the -X flank of a -Y-nosed model),
# -90 = port, 180 = astern. Checked against the rig, not assumed.
# `front_sign` rotates the whole set so the names mean the same thing on any asset.
VIEWS = {
    "right":               (90.0, 0.0),
    "left":                (-90.0, 0.0),
    "nose":                (0.0, 0.0),
    "tail":                (180.0, 0.0),
    "front-quarter-right": (50.0, 18.0),
    "front-quarter-left":  (-50.0, 18.0),
    "rear-quarter-right":  (130.0, 18.0),
    "rear-quarter-left":   (-130.0, 18.0),
    "top":                 (0.0, 90.0),
    "three-quarter":       (-50.0, 18.0),
}

def frame_scale(az, el):
    """Half-extents of the mesh projected onto the view plane, so the fit is exact."""
    a, e = math.radians(az), math.radians(el)
    # camera looks from direction f (unit) toward the centre; screen right = r, up = u
    f = Vector((-math.sin(a) * math.cos(e), -math.cos(a) * math.cos(e), math.sin(e)))
    r = Vector((math.cos(a), -math.sin(a), 0.0))
    if r.length < 1e-6:
        r = Vector((1.0, 0.0, 0.0))
    r.normalize()
    u = f.cross(r).normalized()
    half_w = max(abs((c - ctr).dot(r)) for c in co)
    half_h = max(abs((c - ctr).dot(u)) for c in co)
    return f, r, u, half_w, half_h

for vname in views:
    if vname not in VIEWS:
        sys.exit(f"unknown view {vname!r}; known: {', '.join(VIEWS)}")
    az, el = VIEWS[vname]
    # Nose-relative -> model-relative. The boat is symmetric about Y, so a +Y-nosed
    # asset is the -Y-nosed layout turned 180 degrees about Z.
    if front_sign > 0:
        az = (az + 180.0) % 360.0
    f, r, u, hw, hh = frame_scale(az, el)
    dist = max(dims) * 2.0
    cam.location = ctr + f * dist
    cam.rotation_mode = "QUATERNION"
    # Point the camera's local -Z at the centre: track +Z onto (eye - centre).
    cam.rotation_quaternion = (cam.location - ctr).to_track_quat("Z", "Y")
    aspect = res_w / res_h
    need_w = hw * 2.05
    need_h = hh * 2.05
    cam_data.ortho_scale = max(need_w, need_h * aspect)
    sc.render.resolution_x = res_w
    sc.render.resolution_y = res_h
    fp = os.path.join(out_dir, f"{name}_{vname}.png")
    sc.render.filepath = fp
    bpy.ops.render.render(write_still=True)
    print("VIEW", json.dumps({
        "mesh": os.path.basename(mesh_path()),
        "name": vname, "file": fp, "azimuth": az, "elevation": el,
        "ortho_scale": round(cam_data.ortho_scale, 4),
        "res": [res_w, res_h],
        "front_sign": front_sign,
        "textures": {k: bool(v) for k, v in
                     (("BaseColor", img_bc), ("Normal", img_nm),
                      ("MaskMap", img_mm), ("ControlMask", img_cm))},
    }))
