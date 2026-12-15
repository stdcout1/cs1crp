#!/usr/bin/env python3
"""Render the livery logo on both flanks of a ported vehicle -- the acceptance shot.

Why this exists
---------------
The MP36PH shipped with its "GO" emblem mirrored on every body asset. The defect
is in UV space (see tools/uvaudit.py for the mechanism and the repair), so the
thing that has to be looked at is *what the texture does on the faces*, not what
a build log says. This renders that, offline, in under a second per asset.

It uses `tools/preview.py`, the numpy rasteriser, so there is no Blender launch
and no game. What is rendered is the FBX in `ProjectFiles/`, i.e. the file the
Asset Importer reads -- not a re-authored copy.

    python tools/logo_render.py ProjectFiles/GOMP36PHCoach ProjectFiles/GOMP36PH \
        --out out/logo

Writes, per asset, `<name>_right.png` and `<name>_left.png` (the flank as seen
from starboard and from port) plus `<name>_strip.png`: the two logo bands stacked
under the atlas island they sample, so the answer can be read at a glance --
the strip reads "GO GO" when the fix holds and "OG GO" / "OG OG" when it does not.
An asset whose logo table carries a second island (the cab's nose badge) also
gets `<name>_nose_strip.png` from the `nose` view.

`--check` also prints, per flank, the sign of du/d along the body and the UV
handedness of the logo faces, read out of the same FBX.
"""
from __future__ import annotations

import argparse
import os
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import uvaudit                      # noqa: E402
from fbxbin import FbxFile          # noqa: E402
from preview import preview         # noqa: E402


def logo_band(img, *, band=(0.30, 0.62), centre=(0.0, 1.0)):
    """Crop the band of `img` where the logo lives.

    The emblem sits below the windows and above the skirt on every one of these
    bodies, so a fixed fraction of the frame height finds it; the horizontal
    window is only narrowed for the nose view, where the badge is small in the
    middle of a wide, mostly empty frame.
    """
    h, w = img.shape[:2]
    y0, y1 = int(h * band[0]), int(h * band[1])
    x0, x1 = int(w * centre[0]), int(w * centre[1])
    return img[y0:y1, x0:x1]


def atlas_island(asset_dir, name, island):
    """The atlas rectangle the logo faces sample, as an image crop."""
    from PIL import Image
    tex = Image.open(os.path.join(asset_dir, f"{name}_BaseColor.png")).convert("RGB")
    w, h = tex.size
    u0, u1, v0, v1 = island
    return tex.crop((int(u0 * w), int((1 - v1) * h), int(u1 * w), int((1 - v0) * h)))


def _stack(tiles, pad=8):
    """Stack images vertically on a neutral backing -- the comparison sheet."""
    from PIL import Image
    width = max(t.width for t in tiles)
    out = Image.new("RGB",
                    (width, sum(t.height for t in tiles) + pad * (len(tiles) - 1)),
                    (24, 24, 24))
    y = 0
    for t in tiles:
        out.paste(t, (0, y))
        y += t.height + pad
    return out


def scale_to_width(im, width):
    if im.width == width:
        return im
    height = max(1, round(im.height * width / im.width))
    return im.resize((width, height))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("assets", nargs="+", help="asset folders, e.g. ProjectFiles/GOMP36PH")
    ap.add_argument("--out", default="out/logo", help="output directory")
    ap.add_argument("--width", type=int, default=1600, help="render width per flank")
    ap.add_argument("--check", action="store_true", help="also print the UV numbers")
    args = ap.parse_args(argv)

    from PIL import Image

    os.makedirs(args.out, exist_ok=True)
    rc = 0
    for asset_dir in args.assets:
        name = os.path.basename(os.path.normpath(asset_dir))
        islands = uvaudit.LOGO_ISLANDS.get(name)
        if not islands:
            print(f"{name}: no logo island on record in uvaudit.LOGO_ISLANDS")
            rc = 1
            continue

        # ``right`` is the flank seen with the nose to the right of frame
        # (starboard); ``left`` is the other one. See preview.VIEWS.
        flank = {}
        for view in ("right", "left"):
            img = preview(asset_dir, view, args.width, args.width // 3)
            flank[view] = logo_band(img)
            Image.fromarray(flank[view]).save(
                os.path.join(args.out, f"{name}_{view}.png"))

        # A second island means the asset carries a badge on an end panel, which
        # a flank view cannot show, so it gets its own strip from the nose.
        if len(islands) > 1:
            # A nose view fits the body's HEIGHT to the frame, so a letterbox
            # render makes the badge a few dozen pixels wide. A square frame
            # instead buys resolution where the badge is.
            side = args.width // 2
            nose = logo_band(preview(asset_dir, "nose", side, side),
                             band=(0.05, 0.30), centre=(0.36, 0.64))
            Image.fromarray(nose).save(os.path.join(args.out, f"{name}_nose.png"))
            badge = atlas_island(asset_dir, name, islands[1])
            nose_tiles = [scale_to_width(badge.convert("RGB"), nose.shape[1]),
                          Image.fromarray(nose)]
            strip = _stack(nose_tiles)
            path = os.path.join(args.out, f"{name}_nose_strip.png")
            strip.save(path)
            print(f"{name}: nose badge island + nose view -> {path}")

        atl = atlas_island(asset_dir, name, islands[0])
        tiles = [scale_to_width(atl.convert("RGB"), flank["right"].shape[1])]
        tiles.append(Image.fromarray(flank["right"]))
        tiles.append(Image.fromarray(flank["left"]))

        strip = os.path.join(args.out, f"{name}_strip.png")
        _stack(tiles).save(strip)
        print(f"{name}: atlas island + starboard flank + port flank -> {strip}")

        if args.check:
            fbx = FbxFile.load(os.path.join(asset_dir, f"{name}.fbx"))
            c = fbx.corner_arrays()
            audited = uvaudit.audit(c["verts"], c["uvs"], c["tris"], c["normals"], islands)
            for d in audited["logo"]:
                side = "+X" if d["normal"][0] > 0 else "-X"
                print(f"  face {d['face']:4d} side {side} normal "
                      f"({d['normal'][0]:+.2f},{d['normal'][1]:+.2f},{d['normal'][2]:+.2f}) "
                      f"handed {d['handed']:+.3f} du/dz {d['du_along_length']:+8.2f} "
                      f"uv {d['uv'][0]:.4f}..{d['uv'][1]:.4f}")
                # Handedness is the universal criterion: positive means the
                # texture reads unmirrored to a viewer outside the surface.
                # du/dz only carries the same information on a flank face (body
                # axis Z, normal along X); on the cab nose the normal is along Z,
                # so there du/dz is ~0 by construction and says nothing.
                if abs(d["normal"][0]) > 0.7:
                    want = -1 if d["normal"][0] > 0 else +1
                    got = 1 if d["du_along_length"] > 0 else -1
                    if got != want:
                        print(f"    MIRRORED: du/dz should have sign {want:+d}")
                        rc = 2
                if d["handed"] is not None and d["handed"] < 0:
                    print("    MIRRORED: handedness negative")
                    rc = 2
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
