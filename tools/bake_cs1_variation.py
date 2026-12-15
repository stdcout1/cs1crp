"""
Bake a CS1 shader colour variation into a CS2 `_BaseColor`.

Why this exists
---------------
`Custom/Vehicles/Vehicle/Default` does not paint every panel from `_MainTex`.
It paints three of them from `_ColorV0..V3` (measured colour-variation slots) and
uses `_ACIMap`'s G channel as the mask that selects them, so a CS1 vehicle can
show livery areas that exist in NO texture. The Orion VII is exactly that case:
`_MainTex` has no red anywhere, yet the shipped in-game screenshot
`TTC_Orion_VII_SteamPreview.png` is covered in red stripes.

Measured on TTCOrionVII:

    _ACIMap channels          R identically 0, G mean 237.2, B mean 128.1
    mask (G < 128)            18323 px = 6.99% of the 512x512 atlas
    _MainTex under the mask   mean RGB 252.4 252.3 252.3, 98.8% brighter than 200
    _MainTex off the mask     mean RGB 131.2 130.6 129.5
    variation colours         _ColorV0 (1.0, 0.0, 0.0), _ColorV2 (1.0, 0.641, 0.0)
    ground-truth stripe       mean RGB 251.4 22.6 19.2 over 2834 px

The mask sits under near-white texture and the variation is a red, so the shader
multiplies white by red and the result is the stripe. `tools/tocs2.py` zeroes
`_ControlMask` (correct for a baked livery: CS2 has no `_ColorV*` without a
`ColorProperties` component on the prefab), and with the mask gone the red is
gone with it -- the ported bus renders white where the original is red.

Why bake rather than emit a ControlMask
---------------------------------------
Emitting `_ControlMask.R = mask` and letting CS2 tint it would need a
`ColorProperties` component wired on the imported prefab with a `VariationSet`
whose first colour is that red. That is prefab surgery after an import that
resets prefab fields, and it cannot be checked without the game. The livery here
is one specific transit agency's, not a recolourable paint scheme, so the honest
port is to put the red where the pixels already live: the base colour. The result
then needs no prefab field at all and is visible in `tools/iterate.py`.

The bake is per-pixel: where the mask is set, the base colour is replaced by the
measured ground-truth colour, so the value written is a measurement from the
shipped screenshot rather than a colour picked by eye.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
from PIL import Image

# The CS1 mask convention: `_ACIMap` G is the colour-mask channel and it is 255
# on unmasked texels, 0 on masked ones. Inverting the test would paint 93% of the
# atlas red, so the direction is named rather than inlined.
MASKED_BELOW = 128


def aci_mask(acimap: Path, channel: int = 1) -> np.ndarray:
    """Boolean mask from an `_ACIMap` channel: True where the variation applies."""
    with Image.open(acimap) as im:
        arr = np.asarray(im.convert("RGB"), dtype=np.uint8)
    return arr[..., channel] < MASKED_BELOW


def stripe_colour(preview: Path) -> tuple[np.ndarray, int]:
    """The variation colour, measured off the shipped in-game screenshot.

    A red-dominant pixel is one whose R beats both other channels by a wide
    margin; on this screenshot that selects the stripes and nothing else. The
    count is returned so a caller can refuse to trust an empty selection instead
    of silently baking the mean of no pixels.
    """
    with Image.open(preview) as im:
        arr = np.asarray(im.convert("RGB"), dtype=np.float32)
    r, g, b = arr[..., 0], arr[..., 1], arr[..., 2]
    red = (r > 150) & (g < 90) & (b < 90)
    n = int(red.sum())
    if n == 0:
        raise ValueError(f"{preview}: no red pixels found, cannot measure the variation colour")
    return arr[red].mean(axis=0), n


def bake(basecolor: Path, acimap: Path, preview: Path, out: Path,
         channel: int = 1) -> dict:
    """Write `out` = `basecolor` with the masked texels replaced by the stripe colour."""
    mask = aci_mask(acimap, channel)
    colour, n = stripe_colour(preview)
    with Image.open(basecolor) as im:
        arr = np.asarray(im.convert("RGB"), dtype=np.float32).copy()
    before = arr.copy()
    arr[mask] = colour
    out.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8), "RGB").save(out, optimize=True)
    changed = int(np.any(np.abs(arr - before) > 0.5, axis=-1).sum())
    return {
        "from": basecolor.name,
        "acimap": acimap.name,
        "preview": preview.name,
        "to": out.name,
        "maskChannel": channel,
        "maskedPixels": int(mask.sum()),
        "maskedFraction": round(float(mask.mean()), 4),
        "stripeColour": [round(float(c), 1) for c in colour],
        "stripeColourSamples": n,
        "pixelsChanged": changed,
    }


def main(argv=None) -> int:
    import argparse
    import json

    p = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    p.add_argument("basecolor", type=Path)
    p.add_argument("acimap", type=Path)
    p.add_argument("preview", type=Path)
    p.add_argument("out", type=Path)
    p.add_argument("--channel", type=int, default=1)
    a = p.parse_args(argv)
    rep = bake(a.basecolor, a.acimap, a.preview, a.out, a.channel)
    print(json.dumps(rep, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
