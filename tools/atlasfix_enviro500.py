#!/usr/bin/env python3
"""Rebuild the GO Enviro's CS2 maps from a clean CS1 dump, never from a previous fix.

Run from the checkout root: python tools/atlasfix_enviro500.py
The two side panels share a longitudinal UV slope but different bands.
Mirroring a panel would move doors. The caps are rotated 90 degrees: the
screen's horizontal axis runs down the PNG. Use half-open pixel rectangles
over the ink only, preserving the grille, panel edges and lamp positions.
"""
import argparse
from pathlib import Path

import numpy as np
from PIL import Image

import tocs2


# Left, top, right, bottom in the original 1024² MainTex (top-left origin).
SIDES = (
    (74, 185, 184, 242),    # upper band GO
    (717, 181, 842, 203),   # upper METROLINX
    (74, 441, 184, 498),    # middle GO
    (722, 483, 848, 505),   # middle METROLINX
    (158, 510, 275, 529),   # side destination
)
ENDS = (
    (43, 819, 90, 919),     # nose GO, between the wipers
    (298, 781, 331, 953),   # nose destination
    (536, 840, 562, 884),   # rear LED
    (590, 819, 659, 907),   # rear GO, gotransit.com and phone number
    (750, 742, 775, 767),   # accessibility
    (750, 953, 791, 984),   # yield
    (881, 810, 896, 920),   # bumper label
)


def repair(plane):
    for boxes, axis in ((SIDES, 1), (ENDS, 0)):
        for x0, y0, x1, y1 in boxes:
            region = plane[y0:y1, x0:x1]
            region[:] = np.flip(region, axis=axis).copy()


def build(src: Path, out: Path):
    name = "GOEnviro500"
    with Image.open(src / "MainTex.png") as tex:
        if tex.size != (1024, 1024):
            raise ValueError("expected the original 1024px Enviro atlas")
    report = tocs2.convert_texture_set(
        src / "MainTex.png", src / "XYSMap.png", src / "ACIMap.png",
        out, name, subtract_neutral_emissive=True)
    if not report["maps"].get("Emissive", {}).get("corrected"):
        raise ValueError("expected neutral ACI illumination")
    for slot in ("BaseColor", "Emissive", "MaskMap"):
        path = out / f"{name}_{slot}.png"
        with Image.open(path) as image:
            plane = np.array(image)
        if slot == "MaskMap":
            # CS1's binary specular mask is not CS2 gloss. Pure mirror
            # highlights obscured the rear window and badge in the end view.
            plane[..., 3] = np.minimum(plane[..., 3], 115)
        else:
            repair(plane)
        Image.fromarray(plane).save(path)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--src", type=Path, default=Path("out/recon/GO_Enviro_update/textures"))
    parser.add_argument("--out", type=Path, default=Path("ProjectFiles/GOEnviro500"))
    args = parser.parse_args()
    print(build(args.src, args.out))
