#!/usr/bin/env python3
"""Decide whether a rendered GO emblem is mirrored, by comparing two masks.

Why this exists, and why it is not `uvaudit`
--------------------------------------------
`tools/uvaudit.py` answers the question *at the source*: it solves the UV basis
of the logo faces in the FBX and reports handedness. That is the right check for
an authored asset, but it cannot read a photograph of the running game, and it
cannot tell an operator "this picture shows a mirrored logo" -- it only says
what a specific file's UVs would do.

This tool answers the question *at the image*: render (or read) the emblem, cut
it into a binary glyph mask, normalise it to a square, and score it against the
atlas artwork both as-is and reflected. Whichever scores higher wins.

    UNFLIPPED   the observed mask matches the artwork; the emblem reads "GO"
    REFLECTED   it matches the artwork reflected; it reads "OG" backwards
    UNCERTAIN   the margin is too small to call, and the tool says so

The UNCERTAIN arm is the point. A handedness sign is a yes/no derived from
geometry and can only be computed when the geometry is known; a photograph can
be blurred, occluded, or crop a door instead of the emblem. A classifier that
forces an answer on such an input is a classifier that will one day certify a
mirrored logo as correct. So the verdict is refused whenever the two scores are
close, and whenever the mask is too small or too featureless to carry the
information.

Measured on this asset family (`out/logo-lane/mirror-report.json`):

    committed coach / engine, either flank   unflipped +0.99 vs reflected +0.32..0.65
    the same meshes before the UV repair     the two scores swap exactly
    random noise                             margin 0.02  -> UNCERTAIN
    a solid square                           margin 0.00  -> UNCERTAIN

So the negative control is not "the test passes" -- it is that feeding the
*pre-repair* mesh through the same code flips the verdict, and that feeding it
noise does not produce a verdict at all.

Usage
-----
    # classify every flank of every asset family member, offline
    python tools/logo_mirror.py --assets ProjectFiles/GOMP36PH ProjectFiles/GOMP36PHCoach

    # classify a photograph or screenshot of the emblem
    python tools/logo_mirror.py --image shot.png --crop 479,213,659,290 \\
        --template ProjectFiles/GOMP36PHCoach

Exit code is 0 for UNFLIPPED, 2 for REFLECTED, 3 for any UNCERTAIN -- a caller
that wants to gate on this must treat 3 as a failure, never as a pass.

Which flank is which
--------------------
The emblem is painted to read correctly for a viewer standing outside the body,
on *either* side -- that is how real liveries work, and it is what `uvaudit`'s
handedness criterion encodes. So the expected answer for a correct asset is
UNFLIPPED from both the `right` and the `left` view, and the mirror control is a
mesh whose UVs are reversed, not merely the opposite view.
"""
from __future__ import annotations

import argparse
import contextlib
import json
import os
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import uvaudit                       # noqa: E402
from fbxbin import FbxFile           # noqa: E402
import preview as P                  # noqa: E402

#: The artwork is green on a light band; these are the tolerances that separate
#: the two on a rendered frame and on a screenshot of the running game.
GREEN_DG = 10          # g must exceed r by this much
GREEN_DB = 6           # ... and b by this much
LIGHT_L = 135          # the livery band's luminance floor
LIGHT_SAT = 45         # ... and its saturation ceiling

#: A mask smaller than this has too few glyph pixels to orient; the emblem on
#: these bodies renders at a few thousand pixels, so this is a wide floor.
MIN_INK = 40
#: Below this |score difference| the two hypotheses are indistinguishable.
MIN_MARGIN = 0.10
#: Normalised template/mask edge length, and the blur applied at resample.
#: Measured (`--sweep` style comparison over grid x blur): the verdict is correct
#: at every combination tried, but the margin depends on both -- grid 64 with a
#: 2 px blur narrows it to 0.071, which is below MIN_MARGIN and would make a
#: genuinely mirrored, slightly soft photo unclassifiable. Grid 192 with a 1 px
#: blur holds 0.152, so that is the choice: the tightest resolution the cheap
#: numpy resampler needs, plus enough blur to not depend on pixel-perfect edges.
GRID = 192
BLUR = 1


# --------------------------------------------------------------------------
# masks


def green_mask(rgb: np.ndarray) -> np.ndarray:
    """Pixels that are unambiguously the livery's green, not body paint."""
    a = np.asarray(rgb).astype(int)
    r, g, b = a[..., 0], a[..., 1], a[..., 2]
    return (g > r + GREEN_DG) & (g > b + GREEN_DB)


def light_band_mask(rgb: np.ndarray) -> np.ndarray | None:
    """The pale livery band the emblem sits on, as rows where it dominates.

    Returns a full-frame boolean of those rows, or None when no band is found --
    which is the honest answer for a crop that missed the body entirely.
    """
    a = np.asarray(rgb).astype(int)
    lum = a @ np.array([0.299, 0.587, 0.114])
    sat = a.max(axis=-1) - a.min(axis=-1)
    light = (lum > LIGHT_L) & (sat < LIGHT_SAT)
    rows = np.nonzero(light.mean(axis=1) > 0.35)[0]
    if len(rows) == 0:
        return None
    band = np.zeros(a.shape[:2], dtype=bool)
    band[rows.min():rows.max() + 1, :] = True
    return band


def glyph_mask(rgb: np.ndarray) -> np.ndarray | None:
    """Green glyphs inside the pale band: the emblem, and nothing else.

    Green *outside* the band is body paint and is dropped; dropping it is what
    makes the mask the emblem rather than a silhouette of the whole vehicle. If
    the band cannot be found the green mask is returned unscoped, so a close crop
    of the emblem alone still works.
    """
    green = green_mask(rgb)
    band = light_band_mask(rgb)
    if band is None:
        return green if green.sum() >= MIN_INK else None
    scoped = green & band
    return scoped if scoped.sum() >= MIN_INK else (green if green.sum() >= MIN_INK else None)


def normalise(mask: np.ndarray, grid: int = GRID) -> np.ndarray | None:
    """Tight-crop the mask to its glyph bounding box, pad square, resample.

    Padding to a square *before* resampling keeps the glyph aspect ratio: the
    emblem is roughly 2:1, so squeezing it into a square would destroy exactly
    the left/right difference the comparison depends on.
    """
    from PIL import Image
    ys, xs = np.nonzero(mask)
    if len(ys) < MIN_INK:
        return None
    sub = mask[ys.min():ys.max() + 1, xs.min():xs.max() + 1]
    h, w = sub.shape
    side = max(h, w)
    square = np.zeros((side, side), dtype=bool)
    square[(side - h) // 2:(side - h) // 2 + h, (side - w) // 2:(side - w) // 2 + w] = sub
    img = Image.fromarray(square.astype(np.uint8) * 255).resize((grid, grid), Image.BILINEAR)
    if BLUR:
        from PIL import ImageFilter
        img = img.filter(ImageFilter.GaussianBlur(BLUR))
    return np.asarray(img).astype(float) / 255.0


def template_mask(asset_dir: str, name: str, island, grid: int = GRID):
    """The emblem as authored in the atlas, as a normalised mask.

    This is the "unflipped" reference. It is cut from `<name>_BaseColor.png`,
    i.e. the artwork the faces sample -- not from a render -- so the reference
    and the observation are independent of each other.
    """
    from PIL import Image
    tex = Image.open(os.path.join(asset_dir, f"{name}_BaseColor.png")).convert("RGB")
    w, h = tex.size
    u0, u1, v0, v1 = island
    crop = tex.crop((int(u0 * w), int((1 - v1) * h), int(u1 * w), int((1 - v0) * h)))
    return normalise(green_mask(np.asarray(crop)), grid), crop


# --------------------------------------------------------------------------
# comparison


def ncc(a: np.ndarray, b: np.ndarray) -> float:
    """Normalised cross-correlation: 1 identical, 0 unrelated, -1 inverted."""
    a = a - a.mean()
    b = b - b.mean()
    denom = float(np.sqrt((a * a).sum() * (b * b).sum()))
    return float((a * b).sum() / denom) if denom > 1e-12 else 0.0


def classify(observed, template, margin: float = MIN_MARGIN) -> dict:
    """Score the observation against the artwork, as-is and reflected.

    Returns {"verdict": "unflipped"|"reflected"|"uncertain", "unflipped": s,
    "reflected": s, "margin": s, "why": str}. Never raises and never guesses:
    every degenerate input lands on "uncertain" with a reason.
    """
    if observed is None or template is None:
        return {"verdict": "uncertain", "unflipped": None, "reflected": None,
                "margin": 0.0, "why": "no usable glyph mask"}
    if template.std() < 1e-6:
        return {"verdict": "uncertain", "unflipped": None, "reflected": None,
                "margin": 0.0, "why": "the atlas island has no glyph in it"}
    if observed.std() < 1e-6:
        return {"verdict": "uncertain", "unflipped": None, "reflected": None,
                "margin": 0.0, "why": "the observed mask is featureless"}
    un = ncc(observed, template)
    re = ncc(observed, template[:, ::-1].copy())
    gap = abs(un - re)
    if gap < margin:
        return {"verdict": "uncertain", "unflipped": un, "reflected": re, "margin": gap,
                "why": f"the two hypotheses differ by only {gap:.3f} (< {margin})"}
    return {"verdict": "unflipped" if un > re else "reflected",
            "unflipped": un, "reflected": re, "margin": gap,
            "why": "higher correlation wins"}


# --------------------------------------------------------------------------
# Template-free structural orientation
#
# The NCC test above compares an observation against artwork cut from the SAME
# atlas. That makes it blind to one whole class of defect, measured on this
# project (parent run 20261214-171511): flip only the logo rectangle in
# `GOMP36PH_BaseColor.png` and leave the mesh alone, and the template flips WITH
# the observation, so unflipped-vs-reflected still reads clean. Worse, the
# whole-asset diff stage missed it too -- global worst mean 0.418 against a 0.5
# threshold, because two ~90x120 px glyphs are a fraction of a percent of a
# full-flank render. A mean-difference gate is an area average and a livery is
# small area.
#
# So orientation is also decided from the OBSERVATION ALONE, with no reference:
# the emblem is two lobes, and what distinguishes them is which axis their gap
# runs on. Read correctly, the left lobe carries a VERTICAL slot (the "G" bar and
# its aperture) and the right lobe a HORIZONTAL one (the divided "O"). Reflected,
# those roles swap. That test cannot be fooled by a flipped atlas, because it
# never consults the atlas. It fails closed: if the lobes do not segment, or
# either is featureless, the answer is UNCERTAIN rather than a guess.


def lobes(mask: np.ndarray):
    """Split a two-lobe glyph at the widest empty column gap, or return None."""
    cols = mask.any(axis=0)
    idx = np.nonzero(cols)[0]
    if len(idx) == 0:
        return None
    inner = ~cols[idx.min():idx.max() + 1]
    best, at, run = 0, 0, 0
    for i, empty in enumerate(inner):
        run = run + 1 if empty else 0
        if run > best:
            best, at = run, i - run + 1
    if best < 2:                       # the lobes touch: not separable
        return None
    cut = idx.min() + at + best // 2
    left, right = mask[:, :cut], mask[:, cut:]
    if left.sum() < MIN_INK or right.sum() < MIN_INK:
        return None
    return left, right


def slit_scores(mask: np.ndarray):
    """(vertical-slot, horizontal-slot) emptiness of each lobe's centre line.

    Each is the fraction of the lobe's extent where the central 3 px band is
    empty. A lobe carrying a slot across its middle scores high on the axis the
    slot crosses; a solid lobe scores low on both.
    """
    ys, xs = np.nonzero(mask)
    if len(ys) < MIN_INK:
        return None
    sub = mask[ys.min():ys.max() + 1, xs.min():xs.max() + 1]
    h, w = sub.shape
    if h < 8 or w < 8:
        return None
    vert = sub[:, max(w // 2 - 1, 0):w // 2 + 2].mean(axis=1)     # per row
    horz = sub[max(h // 2 - 1, 0):h // 2 + 2, :].mean(axis=0)     # per col
    return float((vert < 0.25).mean()), float((horz < 0.25).mean())


#: How much clearer one axis has to be than the other, per lobe, to call it.
#: Measured on this family: a correct emblem scores about +0.4 on the left lobe
#: and +0.75 on the right; the mirrored one lands at the same magnitudes with the
#: sign inverted; a squashed or featureless lobe stays within +/-0.12. 0.15 sits
#: between with margin in both directions.
SLIT_MARGIN = 0.15


def structural(mask: np.ndarray, margin: float = SLIT_MARGIN) -> dict:
    """Orient the emblem with NO reference artwork at all.

    Returns {"verdict", "score", "left", "right", "why"} where score is positive
    when the left lobe carries the vertical slot (correct). Independent of the
    atlas, so an atlas-only flip -- which defeats the NCC test -- is caught here.
    """
    parts = lobes(mask)
    if parts is None:
        return {"verdict": "uncertain", "score": None, "why": "the emblem did not segment into two lobes"}
    ls, rs = slit_scores(parts[0]), slit_scores(parts[1])
    if ls is None or rs is None:
        return {"verdict": "uncertain", "score": None, "why": "a lobe is too small or featureless"}
    left_v = ls[0] - ls[1]        # + : the LEFT lobe's slot runs vertically
    right_h = rs[1] - rs[0]       # + : the RIGHT lobe's slot runs horizontally
    score = (left_v + right_h) / 2.0
    why = f"left slot {left_v:+.3f} (v-h), right slot {right_h:+.3f} (h-v)"
    if score > margin:
        return {"verdict": "unflipped", "score": score, "left": left_v, "right": right_h, "why": why}
    if score < -margin:
        return {"verdict": "reflected", "score": score, "left": left_v, "right": right_h, "why": why}
    return {"verdict": "uncertain", "score": score, "left": left_v, "right": right_h,
            "why": why + f" -- |{score:+.3f}| < {margin}"}


# --------------------------------------------------------------------------
# rendering the emblem out of the mesh


@contextlib.contextmanager
def staged_asset(asset_dir: str, name: str, fbx: str):
    """A temporary asset folder whose body is `fbx`, with the real textures.

    `preview._load` reads `<asset_dir>/<name>.fbx` and nothing else -- it takes
    no path override -- so "render this other FBX" has to be expressed as "this
    other asset folder". That is also the honest framing: a negative control is
    a different body sampling the same atlas, which is exactly what the
    pre-repair mesh was.

    Yields the staged directory; the caller uses it as a drop-in asset_dir.
    """
    import shutil
    import tempfile
    tmp = tempfile.mkdtemp(prefix="logo-mirror-")
    try:
        dst = os.path.join(tmp, name)
        os.makedirs(dst)
        for f in os.listdir(asset_dir):
            if f.endswith((".png", ".json")):
                shutil.copy(os.path.join(asset_dir, f), dst)
        shutil.copy(fbx, os.path.join(dst, f"{name}.fbx"))
        yield dst
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def emblem_render(asset_dir: str, name: str, island, view: str = "right",
                  width: int = 512, height: int = 192):
    """Rasterise *only the logo faces* from one view, z-buffered.

    Only the logo faces, because a render of the whole body buries a 2:1 emblem
    under windows, doors and handrails -- measured: a mask cut from the full
    flank crop scored 0.008 against the artwork and could not be oriented at all.
    Z-buffered, because from a flank view the *far* flank's emblem projects onto
    the same pixels; without a depth test both sides bled together and every
    score came out ambiguous.

    Returns (rgb float array, coverage bool array).
    """
    from PIL import Image
    az, el = P.VIEWS[view]
    eye, right, up = P._basis(az, el)
    tris, uvs, _ = P._load(asset_dir, name)
    corners = FbxFile.load(os.path.join(asset_dir, f"{name}.fbx")).corner_arrays()
    faces = [t.index for t in uvaudit.logo_faces(corners["verts"], corners["uvs"],
                                                 corners["tris"], corners["normals"],
                                                 [island])]
    if not faces:
        return None, None
    tex = np.asarray(Image.open(os.path.join(asset_dir, f"{name}_BaseColor.png"))
                     .convert("RGB"), dtype=np.uint8)
    th, tw = tex.shape[:2]
    sel, suv = tris[faces], uvs[faces]

    sx = sel @ right
    sy = -(sel @ up)
    scale = min(width * 0.95 / max(sx.max() - sx.min(), 1e-6),
                height * 0.95 / max(sy.max() - sy.min(), 1e-6))
    px = sx * scale + (width / 2 - (sx.min() + sx.max()) / 2 * scale)
    py = sy * scale + (height / 2 - (sy.min() + sy.max()) / 2 * scale)
    depth = sel @ eye

    img = np.full((height, width, 3), 255.0)
    cov = np.zeros((height, width), dtype=bool)
    zbuf = np.full((height, width), -np.inf)

    for i in range(len(sel)):
        x0, y0, x1, y1, x2, y2 = (px[i, 0], py[i, 0], px[i, 1], py[i, 1], px[i, 2], py[i, 2])
        minx = int(max(0, np.floor(min(x0, x1, x2))))
        maxx = int(min(width - 1, np.ceil(max(x0, x1, x2))))
        miny = int(max(0, np.floor(min(y0, y1, y2))))
        maxy = int(min(height - 1, np.ceil(max(y0, y1, y2))))
        if minx > maxx or miny > maxy:
            continue
        den = (y1 - y2) * (x0 - x2) + (x2 - x1) * (y0 - y2)
        if abs(den) < 1e-12:
            continue
        ys, xs = np.mgrid[miny:maxy + 1, minx:maxx + 1]
        xs, ys = xs + 0.5, ys + 0.5
        l0 = ((y1 - y2) * (xs - x2) + (x2 - x1) * (ys - y2)) / den
        l1 = ((y2 - y0) * (xs - x2) + (x0 - x2) * (ys - y2)) / den
        l2 = 1.0 - l0 - l1
        inside = (l0 >= -1e-9) & (l1 >= -1e-9) & (l2 >= -1e-9)
        if not inside.any():
            continue
        z = l0 * depth[i, 0] + l1 * depth[i, 1] + l2 * depth[i, 2]
        win = zbuf[miny:maxy + 1, minx:maxx + 1]
        take = inside & (z > win)
        if not take.any():
            continue
        u = l0 * suv[i, 0, 0] + l1 * suv[i, 1, 0] + l2 * suv[i, 2, 0]
        v = l0 * suv[i, 0, 1] + l1 * suv[i, 1, 1] + l2 * suv[i, 2, 1]
        tx = np.clip((u * (tw - 1)).astype(np.int64), 0, tw - 1)
        ty = np.clip(((1.0 - v) * (th - 1)).astype(np.int64), 0, th - 1)
        img[miny:maxy + 1, minx:maxx + 1][take] = tex[ty[take], tx[take]]
        win[take] = z[take]
        sub_cov = cov[miny:maxy + 1, minx:maxx + 1]
        sub_cov[take] = True
    return img, cov


def classify_asset(asset_dir: str, name: str, view: str, island=None,
                   fbx: str | None = None, margin: float = MIN_MARGIN) -> dict:
    """Render one flank of one asset and classify its emblem."""
    islands = uvaudit.LOGO_ISLANDS.get(name)
    island = island or (islands[0] if islands else None)
    if island is None:
        return {"verdict": "uncertain", "why": f"{name} has no logo island on record"}
    templ, _ = template_mask(asset_dir, name, island)
    staged = staged_asset(asset_dir, name, fbx) if fbx else None
    body = staged.__enter__() if staged else asset_dir
    try:
        img, cov = emblem_render(body, name, island, view)
    finally:
        if staged:
            staged.__exit__(None, None, None)
    if img is None:
        return {"verdict": "uncertain", "why": "no logo faces in the mesh"}
    if not cov.any():
        return {"verdict": "uncertain", "why": "the logo faces rendered no pixels"}
    return classify_image(img, templ, margin=margin)


def classify_image(rgb: np.ndarray, template: np.ndarray | None = None,
                   margin: float = MIN_MARGIN) -> dict:
    """Classify an arbitrary picture (a screenshot, a crop).

    Both arms are reported. `verdict` comes from the template-free structural
    test when it can decide, because that one survives an atlas-only flip; the
    NCC result is reported alongside as `template_verdict` so a disagreement is
    visible instead of being resolved by whichever ran last. If the structural
    test refuses, the NCC verdict stands -- but an atlas flip is exactly the case
    where NCC says unflipped while structural says reflected, and
    `disagree` flags it.
    """
    mask = glyph_mask(rgb)
    out = classify(normalise(mask) if mask is not None else None, template, margin=margin)
    out["template_verdict"] = out["verdict"]
    out["ink"] = int(mask.sum()) if mask is not None else 0
    st = structural(mask) if mask is not None else {"verdict": "uncertain", "why": "no glyph mask"}
    out["structural"] = st
    if st["verdict"] != "uncertain":
        out["verdict"] = st["verdict"]
    out["disagree"] = bool(st["verdict"] != "uncertain"
                           and out["template_verdict"] != "uncertain"
                           and st["verdict"] != out["template_verdict"])
    return out


# --------------------------------------------------------------------------
# CLI

def _report_line(label: str, r: dict) -> str:
    st = r.get("structural") or {}
    struct = st.get("score")
    struct_s = "n/a" if struct is None else f"{struct:+.3f}"
    tail = ""
    if r.get("disagree"):
        # The one case worth shouting about: the atlas-only flip. Template and
        # observation agree with each other and are both wrong; the template-free
        # test is the one that saw it.
        tail = (f"   <-- DISAGREE: template-free says {st.get('verdict')}, "
                f"atlas-template says {r.get('template_verdict')}")
    if r.get("unflipped") is None:
        return (f"  {label:34s} {r['verdict'].upper():10s} structural {struct_s}  "
                f"({st.get('why') or r.get('why')}){tail}")
    return (f"  {label:34s} {r['verdict'].upper():10s} "
            f"structural {struct_s}  ncc un {r['unflipped']:+.3f} re {r['reflected']:+.3f} "
            f"margin {r['margin']:.3f}  ink {r.get('ink', 0)}{tail}")


def _rc(verdict: str, disagree: bool = False) -> int:
    """Exit code for a verdict. A disagreement is a failure even if it reads clean.

    `disagree` means the template-free test and the atlas-template test reached
    different answers -- which is precisely the atlas-only flip, where the
    template agrees with the observation because both came from the flipped
    atlas. Returning 0 there would certify the one defect this tool exists to
    find, so it is mapped to the REFLECTED code.
    """
    if disagree:
        return 2
    return 0 if verdict == "unflipped" else (2 if verdict == "reflected" else 3)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--assets", nargs="*", default=[],
                    help="asset folders to render and classify, e.g. ProjectFiles/GOMP36PHCoach")
    ap.add_argument("--views", default="right,left", help="views to render (comma separated)")
    ap.add_argument("--image", help="a picture to classify instead of rendering")
    ap.add_argument("--crop", help="x0,y0,x1,y1 to cut from --image before classifying")
    ap.add_argument("--template", default="ProjectFiles/GOMP36PHCoach",
                    help="asset folder whose atlas supplies the reference artwork")
    ap.add_argument("--name", help="asset name for --template (default: folder basename)")
    ap.add_argument("--json-out", help="write the full report here")
    ap.add_argument("--margin", type=float, default=MIN_MARGIN)
    args = ap.parse_args(argv)

    from PIL import Image
    report: dict = {"assets": {}, "image": None}
    worst = 0

    if args.assets:
        for asset_dir in args.assets:
            name = os.path.basename(os.path.normpath(asset_dir))
            report["assets"][name] = {}
            print(f"{name}:")
            for view in args.views.split(","):
                r = classify_asset(asset_dir, name, view.strip(), margin=args.margin)
                report["assets"][name][view.strip()] = r
                print(_report_line(view.strip(), r))
                worst = max(worst, _rc(r["verdict"], r.get("disagree", False)))

    if args.image:
        tname = args.name or os.path.basename(os.path.normpath(args.template))
        islands = uvaudit.LOGO_ISLANDS.get(tname)
        if not islands:
            raise SystemExit(f"{tname} has no logo island on record")
        templ, _ = template_mask(args.template, tname, islands[0])
        im = Image.open(args.image).convert("RGB")
        if args.crop:
            try:
                x0, y0, x1, y1 = (int(v) for v in args.crop.split(","))
            except ValueError:
                raise SystemExit("--crop expects four integers: x0,y0,x1,y1")
            im = im.crop((x0, y0, x1, y1))
        r = classify_image(np.asarray(im), templ, margin=args.margin)
        report["image"] = {"path": args.image, "crop": args.crop, **r}
        print(f"{args.image}:")
        print(_report_line("observed picture", r))
        worst = max(worst, _rc(r["verdict"], r.get("disagree", False)))

    if args.json_out:
        os.makedirs(os.path.dirname(os.path.abspath(args.json_out)), exist_ok=True)
        with open(args.json_out, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(report, indent=1) + "\n")
        print(f"report -> {args.json_out}")
    return worst


if __name__ == "__main__":
    raise SystemExit(main())
