#!/usr/bin/env python3
"""Pack the TTC Nova LFS60's four CS1 atlases into one CS2 texture set.

Why this asset cannot use `tocs2.convert_texture_set` unchanged
---------------------------------------------------------------
The Nova is one articulated bus shipped as FOUR CS1 meshes, and each mesh carries
its own material and therefore its own atlas:

    part        mesh (OBJ)                      material     atlas
    front_body  Group_003                        bf096e31     512x512
    front_det   Group_029   (front LOD)          f5ac8d65     128x128
    trail_body  Group_019TTCNovaLFS60...        0828dfde     512x512
    trail_det   Group_031TTCNovaLFS60...         b5ed0ce6     128x128

Every one of those atlases uses the full 0..1 UV square, so a single CS2 mesh
cannot sample all four unless the UVs are remapped into quadrants of one bigger
image. This module does the packing and the UV arithmetic together, because the
two must agree exactly or the bus renders with the wrong art on a flank:

    quadrants (qx, qy), +vy up:   front_body (0,1) | trail_body (1,1)
                                  front_det  (0,0) | trail_det  (1,0)
    UV remap for quadrant (qx, qy):  u' = 0.5u + 0.5qx,  v' = 0.5v + 0.5qy

The two 128px "detail" atlases are NOT downscales of the 512px body atlases --
measured mean abs RGB difference is 31.7 (front) and 33.4 (trailer) at every
downscale factor, and 108.5 between the two 128px sets -- so all four quadrants
carry distinct art and all four are kept. The 128px sources are upscaled x4 with
BICUBIC, not LANCZOS: these maps have hard alpha edges and Lanczos rings on them.

Two CS1->CS2 conversions needed a real change from `tocs2`, both measured
-------------------------------------------------------------------------
1. `_ACIMap` emissive. Its I channel (B, the third colour component of CS1's
   packing) is 91.92% neutral 128 on this pack, with only 0.188% of texels
   actually lit. `tocs2.emissive_from_aci` gates on a 0.9 threshold but then
   writes the WHOLE channel, so neutral grey becomes 0.5 emissive and the entire
   body glows. The neutral point must be subtracted first:
        lit = clip((I - 128) / 127, 0, 1)
   in float, before the uint8 cast, so 128 -> 0 and 255 -> 1 exactly.

2. `_XYSMap` specular. Its B channel is near-binary (86.8% of texels are exactly
   1.0, 12.2% below 0.05) because CS1 used it as a mask, not a gloss gradient.
   `tocs2.maskmap_from_xys` copies it straight into `_MaskMap.A`, where 1.0 means
   roughness 0 -- a perfect mirror on every painted panel and on the tyres. A constant gloss of 0.45 avoids turning paint and tyres into mirrors.

Everything else (BaseColor, Normal, flat ControlMask, MaskMap.B forced to 0) is
`tocs2`'s arithmetic, reused rather than reimplemented where the function fits.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent))
import tocs2  # noqa: E402

ATLAS = 1024
QUAD = ATLAS // 2

# part -> (maintex, xysmap, acimap, (qx, qy)) with +v up. Keyed by the mesh part
# names tools/blender/rig_nova.py uses, so the two stages cannot drift apart.
PARTS = {
    "front_body": ("MainTex_60759de5.png", "XYSMap_8048eaab.png",
                   "ACIMap.png", (0, 1)),
    "trail_body": ("MainTex.png", "XYSMap.png",
                   "ACIMap.png", (1, 1)),
    "front_det": ("6be79f44d74495c64d8ddac3d499d383.png",
                  "5389c2258dbc06f2bbadea161dc51344.png",
                  "61d9db77a2757a6f55642a326c87460d.png", (0, 0)),
    "trail_det": ("Clone.png", "Clone_34b580f0.png",
                  "Clone_41fb28f2.png", (1, 0)),
}

# Gloss is a CONSTANT, not a ramp off _XYSMap.B, and that is a measurement.
# On this pack B is near-binary -- 86.8% of the front body's texels are exactly
# 1.0 and 12.2% are below 0.05 -- and it is equally 1.0 on bright paint and on
# the dark tyres (measured means 0.9949 vs 0.9955). So it encodes CS1's specular
# MASK, not a roughness gradient. Copying it into _MaskMap.A gives roughness 0.15
# everywhere, which in a grey environment makes every panel and every tyre mirror
# the sky and read pale -- the defect the review saw as "wheels oddly pale, only
# hubs show reflections". A single stated value is the honest mapping: it invents
# nothing, and it is what a painted vehicle actually is.
GLOSS = 0.45                  # roughness 0.55
NEUTRAL = 128.0

# The CS1 shader paints three livery areas from _ColorV0..V3 using _ACIMap's G
# channel as the mask, so a red stripe can exist in NO texture. It does here:
# _MainTex has only 0.15% red texels, yet the shipped SteamPreview is a
# red-striped bus. Measured on ACIMap.png: G < 128 on 11.04% of texels, and
# those texels sit under near-white texture (mean RGB 190.6 vs 103.4 off-mask) --
# exactly the "multiply white by the variation colour" case. Both halves share
# this one ACIMap (e3fb55fb), which is why the stripe runs the full 18.6 m.
VARIATION_MASKED_BELOW = 128
VARIATION_RGB = (249.3, 22.0, 19.2)   # measured off TTC_Nova_LFS60_SteamPreview.png


def quadrant_uv(qx: int, qy: int, u, v):
    """Remap 0..1 atlas UVs into quadrant (qx, qy). Exact inverse of `paste_quadrant`."""
    return u * 0.5 + 0.5 * qx, v * 0.5 + 0.5 * qy


def paste_quadrant(canvas: np.ndarray, tile: np.ndarray, qx: int, qy: int) -> None:
    """Upscale one part's map and paste it into quadrant (qx, qy) of `canvas`.

    `tile` is a part map at its native size: (h, w) for a scalar map, (h, w, c)
    for colour. `canvas` is the full ATLAS with the same rank. A single-channel
    canvas is used for the scalar maps (gloss, emissive), so the two shapes never
    have to be reconciled by guessing.

    PIL row 0 is the TOP of the image, so the row offset is (1 - qy) * QUAD ==
    the same expression `quadrant_uv` needs on the v axis, which is why both live
    in this module.
    """
    if tile.ndim != canvas.ndim:
        raise ValueError(f"tile {tile.shape} and canvas {canvas.shape} differ in rank")
    arr = np.clip(tile * 255.0 + 0.5, 0, 255).astype(np.uint8)
    mode = "RGB" if arr.ndim == 3 else "L"
    img = Image.fromarray(arr, mode).resize((QUAD, QUAD), Image.BICUBIC)
    out = np.asarray(img, dtype=np.float32) / 255.0
    row = (1 - qy) * QUAD
    col = qx * QUAD
    canvas[row:row + QUAD, col:col + QUAD] = out


def _load(path: Path) -> np.ndarray:
    with Image.open(path) as im:
        return np.asarray(im.convert("RGBA"), dtype=np.float32) / 255.0


def build(src: Path, out_dir: Path, stem: str) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    colour = np.zeros((ATLAS, ATLAS, 3), dtype=np.float32)
    normal = np.zeros((ATLAS, ATLAS, 3), dtype=np.float32)
    gloss = np.zeros((ATLAS, ATLAS), dtype=np.float32)
    emis = np.zeros((ATLAS, ATLAS), dtype=np.float32)
    report = {"stem": stem, "atlas": [ATLAS, ATLAS], "parts": {}}

    for part, (mt, xs, ac, (qx, qy)) in PARTS.items():
        maintex, xys, aci = src / mt, src / xs, src / ac
        c = _load(maintex)
        x = _load(xys)
        a = _load(aci)

        # _MainTex RGB -> _BaseColor, then the _ColorV* variation baked in where
        # _ACIMap.G masks it (alpha is 255 on this pack; verified below)
        base = c[..., :3].copy()
        mask = a[..., 1] * 255.0 < VARIATION_MASKED_BELOW
        if mask.any():
            base[mask] = np.asarray(VARIATION_RGB, dtype=np.float32) / 255.0
        paste_quadrant(colour, base, qx, qy)
        # _XYSMap RG -> _Normal, z reconstructed, y flipped for OpenGL. Same
        # arithmetic as tocs2.normal_from_xys; done inline so every array already
        # sits on the shared canvas.
        nx = x[..., 0] * 2.0 - 1.0
        ny = -(x[..., 1] * 2.0 - 1.0)
        nz = np.sqrt(np.clip(1.0 - nx * nx - ny * ny, 0.0, 1.0))
        paste_quadrant(normal, np.stack([nx, ny, nz], -1) * 0.5 + 0.5, qx, qy)
        # flat gloss (see GLOSS): CS1's B channel is a mask, not a roughness ramp
        paste_quadrant(gloss, np.full(c.shape[:2], GLOSS, dtype=np.float32), qx, qy)
        # _ACIMap I -> emissive with the neutral point subtracted (see docstring)
        lit = np.clip((a[..., 2] * 255.0 - NEUTRAL) / (255.0 - NEUTRAL), 0.0, 1.0)
        paste_quadrant(emis, lit, qx, qy)

        report["parts"][part] = {
            "quadrant": [qx, qy],
            "size": list(c.shape[1::-1]),
            "baseColorMean": [round(float(c[..., i].mean()), 4) for i in range(3)],
            "alphaMin": round(float(c[..., 3].min()), 4),
            "specMean": round(float(x[..., 2].mean()), 4),
            "specAtOne": round(float((x[..., 2] > 0.99).mean()), 4),
            "aciNeutralFrac": round(float((np.abs(a[..., 2] * 255.0 - NEUTRAL) < 3).mean()), 4),
            "aciLitFrac": round(float((lit > 0.02).mean()), 4),
        }

    # The trailer's small LED display uses a rotated atlas island. Screen
    # horizontal runs down the PNG, not across. Only the ink, not the housing
    # or any adjacent body art, must reverse: "28" is a mirrored "85".
    for plane in (colour, emis):
        window = plane[44:70, 946:962]
        window[:] = window[::-1].copy()

    tocs2._save_rgb(out_dir / f"{stem}_BaseColor.png", colour)
    tocs2._save_rgb(out_dir / f"{stem}_Normal.png", normal)
    mask = np.zeros((ATLAS, ATLAS, 4), dtype=np.float32)
    mask[..., 2] = 0.0                       # unused by CS2; must stay black
    mask[..., 3] = gloss
    tocs2._save_rgba(out_dir / f"{stem}_MaskMap.png", mask)
    tocs2._save_rgb(out_dir / f"{stem}_Emissive.png",
                    np.stack([emis, emis, emis], -1))
    tocs2.control_mask_blank(out_dir / f"{stem}_ControlMask.png", (ATLAS, ATLAS))

    report["emissive"] = {
        "litFraction": round(float((emis > 0.5).mean()), 4),
        "max": round(float(emis.max()), 4),
        "mean": round(float(emis.mean()), 6),
    }
    report["maskMap"] = {
        "gloss": GLOSS,
        "glossMean": round(float(mask[..., 3].mean()), 4),
        "blueMax": round(float(mask[..., 2].max()), 4),
    }
    return report


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", required=True, help="CS1 dumped textures directory")
    ap.add_argument("--out", required=True, help="asset folder, e.g. ProjectFiles/TTCNovaLFS")
    ap.add_argument("--stem", default="TTCNovaLFS")
    args = ap.parse_args()
    rep = build(Path(args.src), Path(args.out), args.stem)
    print("JSON:" + json.dumps(rep))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
