"""Orion VII's two texture decisions that are NOT a straight CS1 -> CS2 rename.

Why this file is Orion-specific
-------------------------------
`tools/tocs2.py` is the shared converter and it makes two assumptions that hold
for the GO MP36 pack and do not hold for the Toronto vehicle pack:

1. **`_ACIMap` G is a colour-variation mask over near-white `_MainTex`.** On
   TTCOrionVII the whole red livery lives there: `_MainTex` has no red texel
   inside the mask, and CS1 multiplies white by `_ColorV0 = (1,0,0)` at runtime.
   CS2 has no `_ColorV*` without a `ColorProperties` component, and a re-import
   resets prefab fields, so the red is baked into `_BaseColor` instead. That is
   `bake_basecolor()` below; the measurement behind it is in
   `tools/bake_cs1_variation.py`'s docstring.

2. **`_XYSMap` B is painted as glossiness 1:1.** On the GO MP36 pack B is
   distributed (mean 139/255) and the copy is fine. On TTCOrionVII B is
   essentially binary and its two states are BACKWARDS for a vehicle: paint is
   255 (gloss 1.0, a perfect mirror) and glass and tyre are 0 (gloss 0.0,
   matte). Measured on the 512x512 atlas, restricted to the 206083 texels the
   body's UV islands actually use: 83.1% are >=250 and 16.7% are <=10, with
   0.2% in between. `bake_maskmap()` separately.

Both functions take the CS1 maps and write the CS2 map, and both are pure
file-in/file-out so `tests/test_port_orion.py` can pin them without Blender, the
game or the importer.

    python tools/orion_maps.py ProjectFiles/TTCOrionVII \
        --maintex <CS1 MainTex.png> --xysmap <CS1 XYSMap.png> --acimap <CS1 ACIMap.png>
"""
from __future__ import annotations

import argparse
import os
import sys

import numpy as np
from PIL import Image

# The CS1 mask convention: `_ACIMap` G is 255 on unmasked texels, 0 on masked
# ones. Named, not inlined, because inverting it would paint 93% of the atlas.
MASKED_BELOW = 128

# Ground truth for the livery colour, measured off the shipped in-game
# screenshot `TTC_Orion_VII_SteamPreview.png` (2834 red px, eroded core 1690 px
# mean 254.0/14.5/12.3, dominant clusters (248,8,8) and (248,0,0)). The bake
# writes the whole-image mean, not a colour picked by eye.
STRIPE_RGB = (251, 22, 19)

# `_XYSMap` B, split at the two plateaus the measurement found.
SPECULAR_SHINY = 250
SPECULAR_MATTE = 10

# Albedo luminance that separates glass from rubber. Both are `B <= 10`, so the
# specular channel cannot tell them apart and the base colour has to: measured
# glass-ish texels are (110,115,120) and tyre texels are (27,26,27).
GLASS_MIN_LUMA = 0.30

# Smoothness per surface class, 0..255, authored -- these are NOT measurements.
# The CS1 channel says "shiny paint" and "not shiny paint", which is inverted for
# glass, so the two channels are combined into values a vehicle actually has:
# glossy automotive paint, near-mirror glass, matte rubber. A smoothness of 255
# (roughness 0) on a flat panel is a perfect mirror: the wheel disc then reflects
# the world and reads as background, which is what made this look like a hole.
SMOOTH_PAINT = 204      # ~0.20 roughness
SMOOTH_GLASS = 235      # ~0.08 roughness
SMOOTH_RUBBER = 40      # ~0.84 roughness

# `_ACIMap` I is an RGB channel that is stored with a neutral 128 floor, not a
# black 0 floor. Measured on the body atlas: 93.86% of texels are exactly 128
# (246059 of 262144), 5.69% are above and 0.45% below, over 70 distinct values.
# The LOD's atlas is 95.1% neutral 128. Copying the channel straight into
# `_Emissive` therefore lights the entire vehicle at mid grey -- a glow nothing
# in CS1 shows -- so the floor is subtracted first and the remainder rescaled.
NEUTRAL = 128.0
EMISSIVE_SPAN = 255.0 / (255.0 - NEUTRAL)


def _load(path: str, mode: str = "RGB") -> np.ndarray:
    with Image.open(path) as im:
        return np.asarray(im.convert(mode), dtype=np.uint8)


def bake_basecolor(maintex: str, acimap: str) -> np.ndarray:
    """`_MainTex` with the colour-variation mask painted in the livery colour."""
    rgb = _load(maintex).copy()
    mask = _load(acimap)[..., 1] < MASKED_BELOW
    rgb[mask] = STRIPE_RGB
    return rgb


def bake_maskmap(xysmap: str, basecolor: np.ndarray) -> np.ndarray:
    """`_MaskMap` from `_XYSMap` B, with glass and rubber separated by albedo.

    R = metallic (0: painted panels are dielectric and CS1's specular term cannot
    be trusted to encode metalness -- copying it would make the whole side of the
    bus a mirror), G = coat (0), B = 0 (CS2 ignores it and a non-zero value reads
    as wrong metal), A = smoothness.
    """
    spec = _load(xysmap)[..., 2]
    luma = (0.2126 * basecolor[..., 0].astype(np.float32)
            + 0.7152 * basecolor[..., 1].astype(np.float32)
            + 0.0722 * basecolor[..., 2].astype(np.float32)) / 255.0

    smooth = np.full(spec.shape, SMOOTH_PAINT, dtype=np.uint8)
    matte = spec <= SPECULAR_MATTE
    smooth[matte & (luma >= GLASS_MIN_LUMA)] = SMOOTH_GLASS
    smooth[matte & (luma < GLASS_MIN_LUMA)] = SMOOTH_RUBBER
    # Anything between the two plateaus keeps the CS1 value rather than being
    # forced into one class -- 0.2% of the atlas, and it is where a genuine
    # gradient would live.
    mid = (spec > SPECULAR_MATTE) & (spec < SPECULAR_SHINY)
    smooth[mid] = spec[mid]

    out = np.zeros(spec.shape + (4,), dtype=np.uint8)
    out[..., 3] = smooth
    return out


def bake_emissive(acimap: str) -> np.ndarray:
    """`_ACIMap` I above its neutral floor, rescaled to 0..255.

    `clip((I - 128) * 255 / 127, 0, 255)` in float BEFORE casting to uint8: doing
    it in integers truncates every small value to 0 and rounds the rest wrong, and
    doing the clip after the multiply is what makes a negative become a bright
    glow once it wraps.
    """
    i = _load(acimap)[..., 2].astype(np.float32)
    out = np.clip((i - NEUTRAL) * EMISSIVE_SPAN, 0.0, 255.0)
    v = out.astype(np.uint8)
    return np.stack([v, v, v], axis=-1)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("assetDir")
    ap.add_argument("--maintex", required=True)
    ap.add_argument("--xysmap", required=True)
    ap.add_argument("--acimap", required=True)
    ap.add_argument("--lod-maintex", help="the LOD's own MainTex atlas")
    ap.add_argument("--lod-xysmap", help="the LOD's own XYSMap atlas")
    ap.add_argument("--lod-acimap", help="the LOD's ACIMap")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)

    name = os.path.basename(os.path.abspath(a.assetDir))
    pairs = [(name, a.maintex, a.xysmap, a.acimap)]
    if a.lod_maintex or a.lod_xysmap:
        if not (a.lod_maintex and a.lod_xysmap):
            ap.error("--lod-maintex and --lod-xysmap go together")
        pairs.append((name + "_LOD1", a.lod_maintex, a.lod_xysmap,
                      a.lod_acimap or a.acimap))

    for stem, maintex, xys, aci in pairs:
        bc = bake_basecolor(maintex, aci)
        mm = bake_maskmap(xys, bc)
        em = bake_emissive(aci)
        if stem == name:
            # Rear 54 is a separate vertical atlas patch, NOT the horizontal
            # tail band. At z=-597.99, +X samples rows 41.96 -> 71.35.
            # Mirror in image Y to make the digits read left to right.
            if bc.shape[:2] != (512, 512):
                raise ValueError("expected Group_032's 512px atlas")
            for plane in (bc, mm, em):
                plane[40:74, 433:451] = plane[40:74, 433:451][::-1].copy()
        print(f"{stem}: MaskMap A mean {mm[..., 3].mean():.1f} "
              f"paint {int((mm[..., 3] == SMOOTH_PAINT).sum())} "
              f"glass {int((mm[..., 3] == SMOOTH_GLASS).sum())} "
              f"rubber {int((mm[..., 3] == SMOOTH_RUBBER).sum())}; "
              f"Emissive lit {int((em[..., 0] > 0).sum())} texels, max {int(em.max())}")
        if a.dry_run:
            continue
        Image.fromarray(bc).save(os.path.join(a.assetDir, f"{stem}_BaseColor.png"))
        Image.fromarray(mm, mode="RGBA").save(os.path.join(a.assetDir, f"{stem}_MaskMap.png"))
        Image.fromarray(em).save(os.path.join(a.assetDir, f"{stem}_Emissive.png"))
        print(f"wrote {stem}_BaseColor.png, {stem}_MaskMap.png, {stem}_Emissive.png")
    return 0


if __name__ == "__main__":
    sys.exit(main())
