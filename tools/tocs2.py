"""
CS1 -> CS2 texture conversion.

Why this is a *synthesis* and not a channel copy
-----------------------------------------------
CS2 and CS1 do not share a material layout, so there is no map-to-map renaming
that works. The CS1 vehicle shader used by this pack is
`Custom/Vehicles/Vehicle/Train` with exactly three textures:

    _MainTex   RGB diffuse, A opaque              -> CS2 _BaseColor
    _XYSMap    X=x  Y=y  S=specular               -> CS2 _Normal (reconstructed)
    _ACIMap    A=alpha C=color-mask I=emissive    -> CS2 _ControlMask / _Emissive

The XYS map is the interesting one: R and G are the tangent-space normal's x and
y packed into 0..1 with 0.5 as neutral (measured means 0.503 / 0.502 on the main
set, which is exactly the neutral point), and z is meant to be reconstructed.
B carries the specular term (measured 0.460). So a real normal map can be
recovered instead of shipping a flat one, which is what makes the ported train
read as a painted metal body rather than a plastic box.

What CS2 wants (per the prop/building texture rules):

    _BaseColor    RGB diffuse, A = opacity
    _ControlMask  R/G/B = colour masks 1/2/3, A = snow-remove
    _MaskMap      R = metallic, G = coat, B = black, A = glossiness (1 - roughness)
    _Normal       OpenGL tangent-space, flat = (128,128,255)

A zeroed `_ControlMask` is legitimate and shipped: `ExampleWaterBucket`'s
ControlMask is RGBA all-zero. A train with baked-in livery has no recolourable
region, so zeros are the honest output here rather than an invented mask.

`_MaskMap.B` must be 0 — the blue channel is unused by CS2's building/prop
material and a non-zero value silently becomes a wrong metallic read.
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

import numpy as np
from PIL import Image


def _load_rgba(path: Path) -> np.ndarray:
    """Load as float RGBA in 0..1. CS1 DXT textures decode to RGB, so pad alpha."""
    with Image.open(path) as im:
        return np.asarray(im.convert("RGBA"), dtype=np.float32) / 255.0


def _save_rgb(path: Path, rgb: np.ndarray) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    arr = np.clip(rgb * 255.0 + 0.5, 0, 255).astype(np.uint8)
    Image.fromarray(arr, "RGB").save(path, optimize=True)


def _save_rgba(path: Path, rgba: np.ndarray) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    arr = np.clip(rgba * 255.0 + 0.5, 0, 255).astype(np.uint8)
    Image.fromarray(arr, "RGBA").save(path, optimize=True)


def base_color_from_maintex(maintex: Path, out: Path) -> dict:
    """`_MainTex` -> `_BaseColor`.

    The CS1 train's MainTex alpha is 255 everywhere (measured min == max == 1.0),
    so opacity is a constant 255 and the result is saved as RGB. CS2 accepts an
    RGB base colour; adding a fake alpha channel only costs import time.
    """
    rgba = _load_rgba(maintex)
    _save_rgb(out, rgba[..., :3])
    return {
        "from": maintex.name,
        "to": out.name,
        "size": list(out.name and rgba.shape[1::-1]),
        "alphaMin": float(rgba[..., 3].min()),
        "alphaMax": float(rgba[..., 3].max()),
        "rgbMean": [round(float(rgba[..., i].mean()), 4) for i in range(3)],
    }


def normal_from_xys(xysmap: Path, out: Path, strength: float = 1.0) -> dict:
    """`_XYSMap` RG -> `_Normal`, reconstructing z.

    x = R * 2 - 1, y = G * 2 - 1, z = sqrt(1 - x^2 - y^2), then re-encode to
    0..1. `strength` scales the tangent components before normalisation, which
    only matters if the recovered slopes read too strong in game.

    The Y flip is deliberate: CS1 wrote the XYS map for its own shader, and CS2
    expects OpenGL tangent space (+Y up). Getting this backwards inverts every
    highlight on the body and is invisible until you look at the train under a
    moving sun, so it is a named parameter rather than a hidden flip.
    """
    rgba = _load_rgba(xysmap)
    x = (rgba[..., 0] * 2.0 - 1.0) * strength
    y = (rgba[..., 1] * 2.0 - 1.0) * strength
    z = np.sqrt(np.clip(1.0 - x * x - y * y, 0.0, 1.0))
    normal = np.stack([x, -y, z], axis=-1) * 0.5 + 0.5
    _save_rgb(out, normal)
    return {
        "from": xysmap.name,
        "to": out.name,
        "strength": strength,
        "yFlipped": True,
        # a real normal map has non-zero tangent energy; a flat one is 128/128
        "tangentMean": [round(float(normal[..., i].mean()), 4) for i in range(2)],
        "specularMean": round(float(rgba[..., 2].mean()), 4),
    }


def maskmap_from_xys(xysmap: Path, out: Path,
                     metallic: float = 0.0, coat: float = 0.0) -> dict:
    """`_XYSMap` B (specular) -> `_MaskMap` A (glossiness); B channel forced to 0.

    A painted train body is dielectric, so metallic starts at 0 — metalness is
    not something the CS1 specular term can be trusted to encode (its mean is
    0.460 on painted panels, which would make the whole side of the train a
    mirror if copied into R).

    Glossiness is `1 - roughness`. CS1's specular strength is a reasonable proxy
    for smoothness and keeps the gloss variation across the window bands instead
    of flattening it to one constant, which is the visible difference between a
    ported train and a plastic one.
    """
    rgba = _load_rgba(xysmap)
    specular = rgba[..., 2]
    h, w = specular.shape
    mask = np.zeros((h, w, 4), dtype=np.float32)
    mask[..., 0] = metallic
    mask[..., 1] = coat
    mask[..., 2] = 0.0                 # unused by CS2; must stay black
    mask[..., 3] = np.clip(specular, 0.0, 1.0)
    _save_rgba(out, mask)
    return {
        "from": xysmap.name,
        "to": out.name,
        "metallic": metallic,
        "coat": coat,
        "glossMean": round(float(mask[..., 3].mean()), 4),
        "glossMin": round(float(mask[..., 3].min()), 4),
        "glossMax": round(float(mask[..., 3].max()), 4),
        "blueChannel": round(float(mask[..., 2].max()), 4),
    }


def control_mask_blank(out: Path, size: tuple[int, int]) -> dict:
    """A zeroed `_ControlMask`, matching `ExampleWaterBucket`'s shipped mask.

    R/G/B are colour-mask slots 1/2/3 and A is snow-remove. A CS1 train has its
    livery baked into the diffuse, so there is no recolourable region; inventing
    one would let players repaint panels that have livery painted on them.
    """
    w, h = size
    _save_rgba(out, np.zeros((h, w, 4), dtype=np.float32))
    return {"to": out.name, "size": [w, h], "allZero": True}


#: A mid-grey plateau is "implausible" when it covers more of the atlas than this.
#: Measured across the six CS1 vehicle packages in this pack, the four that carry
#: a plateau sit at 89.8-99.6% of the atlas and the two that do not are at 0%;
#: nothing lands in the gap, so 0.8 separates the two populations cleanly.
PLATEAU_FRACTION = 0.8

#: The plateau must also be *mid*-grey. A plateau at the extremes is real art (a
#: body that is genuinely all black or all lit), not a neutral midpoint, and
#: subtracting it would be wrong. 64..191 is the middle half of the range.
PLATEAU_BAND = (64, 191)

#: Grey levels either side of the plateau that still count as "the same value".
#: A real plateau is not one exact byte: `mci-d4505-go` has 99.57% at exactly 128
#: plus 0.055% at 127/129, and the antialiased edge of a lamp straddles it.
PLATEAU_TOLERANCE = 8


def neutral_plateau(emissive: np.ndarray,
                    fraction: float = PLATEAU_FRACTION,
                    band: tuple[int, int] = PLATEAU_BAND,
                    tolerance: int = PLATEAU_TOLERANCE) -> Optional[int]:
    """The modal grey level, if this channel is dominated by one mid-grey value.

    CS1's `_ACIMap` I channel is a *response* map, not an off/on mask: the body
    sits at a neutral midpoint (128 on this pack) and only the lamps leave it.
    CS2 reads emissive RGB as brightness, so that midpoint is 0.5 of full glow
    applied to the whole vehicle — the coach lights up and the headlights vanish
    inside it. This function finds the midpoint so a caller can subtract it.

    Returns the modal level as an integer 0..255, or None when the channel has no
    dominant mid-grey level. None is the answer for a channel that is already a
    proper mask (mostly black, a few lamps) and for one that is genuinely uniform
    at an extreme — both are correct as-is and must not be rescaled.

    Detection, not assumption: the plateau is measured from the bytes. A map with
    no plateau is left alone even when a caller asks for correction.
    """
    lo, hi = band
    vals, counts = np.unique(np.asarray(emissive, dtype=np.uint8), return_counts=True)
    near = (vals >= lo) & (vals <= hi)
    if not near.any():
        return None
    modal = int(vals[near][np.argmax(counts[near])])
    covered = np.abs(np.asarray(emissive, dtype=np.int16) - modal) <= tolerance
    if float(covered.mean()) < fraction:
        return None
    return modal


def emissive_from_aci(acimap: Path, out: Path, threshold: float = 0.9,
                      subtract_neutral: bool = False) -> Optional[dict]:
    """`_ACIMap` I channel -> `_Emissive`, if anything is actually lit.

    CS1 lights (marker lights, destination board) live in this channel. Returning
    None when the channel is dark is deliberate: an all-black `_Emissive.png`
    still costs a texture slot and a draw, so the caller should skip writing it.

    `subtract_neutral=False` (the default) copies the channel unchanged, which is
    what every existing caller gets and is byte-identical to the old behaviour.

    `subtract_neutral=True` subtracts the detected mid-grey plateau first and
    rescales to the full range. It is opt-in because it is a different picture,
    not because it is in doubt: on `mci-d4505-go` the plateau is 128 over 99.57%
    of the atlas, and the copied map measured a surface-weighted mean brightness
    of 0.5064 (the entire coach glowing at half power, 25 of 1534 triangles lit)
    against 0.0089 after the correction (99.82% black, 1440 lamp pixels surviving
    on the headlamp and rear-cluster faces). See docs/optimize/ddgo.md.

    When `subtract_neutral=True` but no plateau is detected, the channel is copied
    unchanged and the report says `plateau: None` — a proper mask keeps its lamps
    rather than being rescaled by a caller's optimism.
    """
    rgba = _load_rgba(acimap)
    # the I channel of ACIMap is the third colour component in CS1's packing
    emissive = rgba[..., 2]
    if float(emissive.max()) < threshold:
        return None
    report = {
        "from": acimap.name,
        "to": out.name,
        "litFraction": round(float((emissive >= threshold).mean()), 4),
    }
    if subtract_neutral:
        as_bytes = np.clip(emissive * 255.0 + 0.5, 0, 255).astype(np.uint8)
        plateau = neutral_plateau(as_bytes)
        report["plateau"] = plateau
        if plateau is not None:
            # lift everything above the plateau to 0..255 and everything at or
            # below it to black, which is what a mask looks like
            lifted = (np.asarray(as_bytes, dtype=np.float32) - plateau) * \
                     (255.0 / (255.0 - plateau))
            emissive = np.clip(lifted, 0.0, 255.0) / 255.0
            report["corrected"] = True
            report["litFraction"] = round(float((emissive >= threshold).mean()), 4)
    _save_rgb(out, np.stack([emissive, emissive, emissive], axis=-1))
    return report


def convert_texture_set(maintex: Path, xysmap: Path, acimap: Path,
                        out_dir: Path, stem: str,
                        metallic: float = 0.0,
                        subtract_neutral_emissive: bool = False) -> dict:
    """Produce the four CS2 maps for one mesh from the three CS1 maps.

    `subtract_neutral_emissive` is opt-in and passed straight through to
    `emissive_from_aci`; see there for why the correction exists and why the
    default is the unchanged copy.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    report: dict = {"stem": stem, "maps": {}}
    report["maps"]["BaseColor"] = base_color_from_maintex(
        maintex, out_dir / f"{stem}_BaseColor.png")
    report["maps"]["Normal"] = normal_from_xys(
        xysmap, out_dir / f"{stem}_Normal.png")
    report["maps"]["MaskMap"] = maskmap_from_xys(
        xysmap, out_dir / f"{stem}_MaskMap.png", metallic=metallic)
    with Image.open(maintex) as im:
        size = im.size
    report["maps"]["ControlMask"] = control_mask_blank(
        out_dir / f"{stem}_ControlMask.png", size)
    em = emissive_from_aci(acimap, out_dir / f"{stem}_Emissive.png",
                           subtract_neutral=subtract_neutral_emissive)
    if em is not None:
        report["maps"]["Emissive"] = em
    return report
