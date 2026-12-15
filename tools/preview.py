"""Rasterise a CS2 asset folder with numpy only -- the zero-dependency preview.

`tools/render.py` is the accurate one: Blender, real PBR, real material. This is
the cheap one: a z-buffered orthographic rasteriser in numpy that samples
`_BaseColor` through the mesh's own UVs and shades it with a fixed three-light rig.
No Blender, no subprocess, no scene graph.

Why both exist. The Blender render costs a process launch plus a 3-4 s factory
startup before it draws a pixel. That is fine when you are looking at a picture,
and too expensive when a *test* wants to look at a picture -- 241 tests already
run in 14 s, so a 4 s image test would be the slowest thing in the suite. This
module renders the same asset in a fraction of a second and is importable, so
`tests/test_preview.py` can assert "the livery on the starboard flank is not
mirrored" on every `pytest` run.

It is deliberately NOT a shading model: flat Lambert, no normal map, no metallic,
no gloss. It answers one question -- *is this texture on these faces, the right
way round, in the right place* -- and it must not be trusted for anything else.
`--diff` against a Blender render of the same view is the calibration.

    from preview import preview
    img = preview("ProjectFiles/GOMP36PH", "right", 640, 360)   # uint8 HxWx3

    python tools/preview.py ProjectFiles/GOMP36PH --out out/preview --views right,left
"""
from __future__ import annotations

import argparse
import json
import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fbxbin import FbxFile  # noqa: E402

# Nominal views in a frame where +Z is the model's front, +Y up, +X to its left --
# i.e. the FBX file space itself. `azimuth` is degrees around +Y measured from the
# front (+Z); the returned basis is (eye_direction, screen_right, screen_up).
# Azimuth is measured from the nose (+Z) toward +X, and +X is the vehicle's LEFT
# (right-handed: forward x up = Z x Y = -X = starboard). So `right` -- the flank
# you see with the nose pointing to the right of the frame -- is az = -90. These
# angles are chosen to agree with `tools/render.py`, so the same view name gives
# the same picture from either renderer and a diff between them is meaningful.
VIEWS = {
    "right": (-90.0, 0.0),
    "left": (90.0, 0.0),
    "nose": (0.0, 0.0),
    "tail": (180.0, 0.0),
    "front-quarter-right": (-45.0, 18.0),
    "front-quarter-left": (45.0, 18.0),
    "top": (0.0, 89.0),
}


def _basis(az_deg: float, el_deg: float):
    """(eye, right, up) unit vectors for an orthographic camera at that angle."""
    a, e = np.radians(az_deg), np.radians(el_deg)
    eye = np.array([np.sin(a) * np.cos(e), np.sin(e), np.cos(a) * np.cos(e)])
    up_ref = np.array([0.0, 1.0, 0.0])
    if abs(eye @ up_ref) > 0.999:
        up_ref = np.array([0.0, 0.0, 1.0])
    right = np.cross(up_ref, eye)
    right /= np.linalg.norm(right)
    up = np.cross(eye, right)
    return eye, right, up


def _load(asset_dir: str, name: str):
    """Triangles as (n,3,3) positions + (n,3,2) uvs, in FBX file units (cm)."""
    fbx = FbxFile.load(os.path.join(asset_dir, f"{name}.fbx"))
    geom = fbx.geometries()[0]
    raw = geom.first("Vertices").props[0]
    verts = np.asarray(raw, dtype=np.float64).reshape(-1, 3)
    idx = np.asarray(geom.first("PolygonVertexIndex").props[0], dtype=np.int64)
    uvn = geom.first("LayerElementUV")
    uv_raw = np.asarray(uvn.first("UV").props[0], dtype=np.float64).reshape(-1, 2)
    uv_idx = np.asarray(uvn.first("UVIndex").props[0], dtype=np.int64)

    # PolygonVertexIndex ends each polygon with the bit-complemented last index.
    ends = np.nonzero(idx < 0)[0]
    starts = np.concatenate(([0], ends[:-1] + 1))
    tris, uvtris = [], []
    for s, e in zip(starts, ends):
        poly = idx[s:e + 1].copy()
        poly[-1] = ~poly[-1]
        uvp = uv_idx[s:e + 1]          # UVIndex runs parallel to PolygonVertexIndex
        for k in range(1, len(poly) - 1):   # fan
            tris.append((poly[0], poly[k], poly[k + 1]))
            uvtris.append((uvp[0], uvp[k], uvp[k + 1]))
    tris = np.asarray(tris, dtype=np.int64)
    uvtris = np.asarray(uvtris, dtype=np.int64)
    return verts[tris], uv_raw[uvtris], fbx


def _shade(normals, ambient=0.55):
    """Fixed three-light rig, in the model's own frame so it does not swing per view."""
    lights = [(np.array([0.35, 0.75, -0.30]), 0.75),   # key, above and behind the nose
              (np.array([-0.85, 0.30, 0.15]), 0.55),   # fill, one flank
              (np.array([0.85, 0.30, 0.15]), 0.55)]    # fill, the other flank
    total = np.full(len(normals), ambient)
    for d, w in lights:
        d = d / np.linalg.norm(d)
        total += w * np.clip(normals @ d, 0.0, None)
    return np.clip(total, 0.0, 1.6)


def preview(asset_dir: str, view: str = "right", width: int = 640, height: int = 360,
            name: str = None, shadow_ground: bool = True):
    """Render one view. Returns a uint8 (height, width, 3) array."""
    name = name or os.path.basename(os.path.normpath(asset_dir))
    az, el = VIEWS[view]
    eye, right, up = _basis(az, el)
    tris, uvs, _fbx = _load(asset_dir, name)

    bc = os.path.join(asset_dir, f"{name}_BaseColor.png")
    if not os.path.exists(bc):
        raise FileNotFoundError(bc)
    from PIL import Image
    tex = np.asarray(Image.open(bc).convert("RGB"), dtype=np.uint8)

    # Screen-space coordinates: u_px right, v_px DOWN (image order).
    sx = tris @ right
    sy = -(tris @ up)
    # Fit: keep the aspect, leave 2.5% margin.
    w = sx.max() - sx.min()
    h = sy.max() - sy.min()
    scale = min(width * 0.95 / max(w, 1e-6), height * 0.95 / max(h, 1e-6))
    ox = width / 2 - (sx.min() + sx.max()) / 2 * scale
    oy = height / 2 - (sy.min() + sy.max()) / 2 * scale
    px = sx * scale + ox
    py = sy * scale + oy
    depth = tris @ eye          # larger = nearer the eye

    # Face normals, wound so they point at the eye (a back-face test we can trust
    # even though this asset is not guaranteed to be outward-wound everywhere).
    n = np.cross(tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0])
    ln = np.linalg.norm(n, axis=1)
    keep = ln > 1e-9
    n = n[keep] / ln[keep, None]
    n[n @ eye < 0] *= -1        # wound to face the eye; see the class docstring
    shade = _shade(n)

    img = np.full((height, width, 3), 58, dtype=np.float64)   # flat grey backdrop
    zbuf = np.full((height, width), -np.inf)
    th, tw = tex.shape[:2]

    for i in np.nonzero(keep)[0]:
        x0, y0, x1, y1, x2, y2 = px[i, 0], py[i, 0], px[i, 1], py[i, 1], px[i, 2], py[i, 2]
        minx, maxx = int(max(0, np.floor(min(x0, x1, x2)))), int(min(width - 1, np.ceil(max(x0, x1, x2))))
        miny, maxy = int(max(0, np.floor(min(y0, y1, y2)))), int(min(height - 1, np.ceil(max(y0, y1, y2))))
        if minx > maxx or miny > maxy:
            continue
        denom = (y1 - y2) * (x0 - x2) + (x2 - x1) * (y0 - y2)
        if abs(denom) < 1e-12:
            continue
        ys, xs = np.mgrid[miny:maxy + 1, minx:maxx + 1]
        xs = xs + 0.5
        ys = ys + 0.5
        l0 = ((y1 - y2) * (xs - x2) + (x2 - x1) * (ys - y2)) / denom
        l1 = ((y2 - y0) * (xs - x2) + (x0 - x2) * (ys - y2)) / denom
        l2 = 1.0 - l0 - l1
        inside = (l0 >= -1e-9) & (l1 >= -1e-9) & (l2 >= -1e-9)
        if not inside.any():
            continue
        z = l0 * depth[i, 0] + l1 * depth[i, 1] + l2 * depth[i, 2]
        sub_z = zbuf[miny:maxy + 1, minx:maxx + 1]
        mask = inside & (z > sub_z)
        if not mask.any():
            continue
        u = l0 * uvs[i, 0, 0] + l1 * uvs[i, 1, 0] + l2 * uvs[i, 2, 0]
        v = l0 * uvs[i, 0, 1] + l1 * uvs[i, 1, 1] + l2 * uvs[i, 2, 1]
        # FBX/Blender UV origin is bottom-left; the PIL array's row 0 is the top.
        tx = np.clip((u * (tw - 1)).astype(np.int64), 0, tw - 1)
        ty = np.clip(((1.0 - v) * (th - 1)).astype(np.int64), 0, th - 1)
        col = tex[ty[mask], tx[mask]].astype(np.float64) * shade[i]
        sub = img[miny:maxy + 1, minx:maxx + 1]
        sub[mask] = np.clip(col, 0, 255)
        img[miny:maxy + 1, minx:maxx + 1] = sub
        sub_z[mask] = z[mask]
        zbuf[miny:maxy + 1, minx:maxx + 1] = sub_z

    img = _ground_shadow(img, px, py, eye, width, height) if shadow_ground else img
    return np.clip(img, 0, 255).astype(np.uint8)


def _ground_shadow(img, px, py, eye, width, height):
    """A soft contact shadow under the silhouette.

    A floating asset reads as "hovering" and hides a mesh whose bottom edge moved;
    a grounded one makes the silhouette itself the evidence. Occupancy only -- no
    depth, no ray -- because the answer wanted here is "is the thing standing on
    its wheels", not a lighting model.
    """
    sil = np.zeros((height, width), dtype=bool)
    for i in range(len(px)):
        x0, y0, x1, y1, x2, y2 = px[i, 0], py[i, 0], px[i, 1], py[i, 1], px[i, 2], py[i, 2]
        minx, maxx = int(max(0, np.floor(min(x0, x1, x2)))), int(min(width - 1, np.ceil(max(x0, x1, x2))))
        miny, maxy = int(max(0, np.floor(min(y0, y1, y2)))), int(min(height - 1, np.ceil(max(y0, y1, y2))))
        if minx >= maxx or miny >= maxy:
            continue
        denom = (y1 - y2) * (x0 - x2) + (x2 - x1) * (y0 - y2)
        if abs(denom) < 1e-12:
            continue
        ys, xs = np.mgrid[miny:maxy + 1, minx:maxx + 1]
        xs, ys = xs + 0.5, ys + 0.5
        l0 = ((y1 - y2) * (xs - x2) + (x2 - x1) * (ys - y2)) / denom
        l1 = ((y2 - y0) * (xs - x2) + (x0 - x2) * (ys - y2)) / denom
        inside = (l0 >= 0) & (l1 >= 0) & (l0 + l1 <= 1)
        sil[miny:maxy + 1, minx:maxx + 1] |= inside
    if not sil.any():
        return img
    rows = np.nonzero(sil.any(axis=1))[0]
    floor = int(rows.max())
    band = max(3, int((floor - rows.min()) * 0.035))
    blur = np.zeros((height, width), dtype=np.float64)
    weight = 0.0
    for k in range(1, band + 1):
        w = 1.0 - k / (band + 1)
        blur += np.roll(sil.astype(np.float64), k, axis=0) * w
        weight += w
    blur /= max(weight, 1e-6)
    blur = np.clip(blur * 1.8, 0.0, 1.0)
    # Only the BACKDROP darkens: the asset itself is already lit, and multiplying
    # the shadow over the body would make the whole render read as underexposed.
    factor = (1.0 - 0.5 * blur * (1.0 - sil.astype(np.float64)))[:, :, None]
    return img * factor


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("assetDir")
    ap.add_argument("--out", default=None)
    ap.add_argument("--views", default="right,left")
    ap.add_argument("--res", default="640x360")
    ap.add_argument("--tag", default=None)
    a = ap.parse_args(argv)
    name = a.tag or os.path.basename(os.path.normpath(a.assetDir))
    out = a.out or os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                "out", "preview", name)
    os.makedirs(out, exist_ok=True)
    w, h = (int(x) for x in a.res.lower().split("x"))
    from PIL import Image
    import time
    for view in [v for v in a.views.split(",") if v]:
        t0 = time.time()
        img = preview(a.assetDir, view, w, h, name=name)
        p = os.path.abspath(os.path.join(out, f"{name}_{view}.png"))
        Image.fromarray(img).save(p)
        print(json.dumps({"view": view, "file": p, "seconds": round(time.time() - t0, 3),
                          "res": [w, h]}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
