"""Audit UV handedness per face, and repair "mirrored decal island" faces.

Why this exists
---------------
A vehicle livery is painted onto a texture atlas. A quad that samples an island
carrying text or a badge only reads correctly when its UV basis matches the
viewing handedness: stand outside the mesh, look along the face normal, and the
texture must appear unmirrored. Get that wrong and the glyphs come out in mirror
image -- which is what happened to the MP36PH's GO logo on all three body assets.

The test
--------
For one triangle with positions p0,p1,p2, UVs t0,t1,t2 and outward normal n:

    dp/du, dp/dv   the affine map from UV space to the surface (2x2 solve)
    handed = sign( (dp/du x dp/dv) . n )

`handed > 0` means u runs screen-right and v screen-up when the surface is seen
from outside: the texture reads unmirrored. `handed < 0` means it is mirrored.
This is independent of winding order and of which end of the model is +Z.

The same fact, stated so it can be printed as one number: a viewer on the +X
flank looking along -X has screen-right = -Z, and on the -X flank screen-right =
+Z. So for a flank logo

    handed = +1  <=>  du/dz has the sign -side      (side = +1 on +X, -1 on -X)

which is what `tests/test_uv_logo.py` asserts.

Repair
------
`repair()` reverses u across every logo rect that the mesh samples backwards. It
works per *rect* (the rounded uv bounding box), not per face, because:

  * faces of one quad share corner slots, so reflecting face-by-face would move
    each shared corner twice and shear the quad;
  * reflecting every slot of the rect about the rect's u-centre maps the rect
    onto itself, so the faces keep sampling exactly the same rectangle of the
    atlas and only the direction they are traversed in reverses.

That last property is what makes the repair safe: nothing moves on the body, no
face leaves its island, and the operation is its own inverse (idempotent).

It raises if one rect holds both correct and mirrored faces, because a single
rect cannot legitimately need both and such a group has to be understood first.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

Vec3 = tuple[float, float, float]

#: UV rects of the logo islands, per asset, as (u0, u1, v0, v1) with v from the
#: BOTTOM of the image (the OBJ/Unity convention: v = 1 - row/height).
#:
#: Each entry is the union of the uv boxes of the faces that sample that island,
#: measured from the mesh; the comment gives the artwork it lands on in the
#: shipped atlas.
LOGO_ISLANDS: dict[str, list[tuple[float, float, float, float]]] = {
    # side livery band, atlas rows 666..936 x 268..917 (the "GO" emblem).
    # `GO_MP36PH` is the same mesh under the old underscore prefix; the name is
    # rejected by the importer but the folder is still on disk, and its UVs are
    # still repaired if anyone re-runs `ports/GO_MP36PH.rig.json`.
    "GOMP36PH": [(0.2230, 0.9864, 0.1593, 0.3188)],
    "GO_MP36PH": [(0.2230, 0.9864, 0.1593, 0.3188)],
    # side livery band, atlas rows 803..990 x 63..752
    "GOMP36PHCoach": [(0.1815, 0.6608, 0.0923, 0.1826)],
    "GOMP36PHBikeCoach": [(0.1815, 0.6608, 0.0923, 0.1826)],
    # the coach body's side band (the cab asset reuses the coach body), plus the
    # nose badge on both end panels: atlas rows 633..650 x 873..910 (the two green
    # discs reading "GO"), sampled by the faces whose uv box is 0.825..0.915 x
    # 0.3365..0.3903. Widened by 0.01 so float noise cannot exclude a face.
    "GOMP36PHCab": [(0.1815, 0.6608, 0.0923, 0.1826),
                    (0.8200, 0.9200, 0.3300, 0.4000)],
    # TTC T1: two full-width livery rows carrying the red car number "5151" and
    # the door arrow, sampled by both flanks (atlas rows 682..766 and 595..680).
    # These are the rects `rig_train.reflect_bands` reflects; they are NOT
    # `repair` islands -- a band is hundreds of 1-2 face tiles, and per-tile
    # repair mirrors each tile in place while leaving the tile ORDER reversed.
    "TTCT1Subway": [(0.0, 1.0, 0.0020, 0.1110), (0.0, 1.0, 0.1138, 0.2244)],
    "TTCT1SubwayCar": [(0.0, 1.0, 0.0020, 0.1110), (0.0, 1.0, 0.1138, 0.2244)],
}

#: Assets whose livery is BAKED INTO BODY PANELS, not laid out as a separate decal
#: island, so there is no rect to audit or repair and `repair()` cannot be run on
#: them at all. Name -> the reason it is exempt, in prose, and the reason MUST name
#: the evidence that stands in for the island entry.
#:
#: This mapping is deliberately NOT a skip list. A name belongs here only when the
#: mesh was measured and the measurement says the decal-island model does not
#: apply; the substitute evidence is a **reviewed render of both flanks**, which is
#: a stronger claim than "a rect exists" -- it is the picture, from both sides, and
#: it is the only check that catches lettering that reads backwards. An entry here
#: declares that obligation; it does not discharge it, and it cannot make an asset
#: pass. Anything whose livery IS an island belongs in LOGO_ISLANDS above, and the
#: two maps must stay disjoint.
BAKED_LIVERY: dict[str, str] = {
    "GOEnviro500": (
        "Two whole side panels carry the badges and lettering, not separate decal "
        "islands. The cap glyphs run along V. Rebuild from the source with "
        "atlasfix_enviro500.py, and review both flank references plus the ends."
    ),
    "TTCOrionVII": (
        "Baked red stripe across the door and window panels, no independent flank decal. "
        "The front destination and rear number have different UV axes; "
        "see tests/test_port_orion.py and tests/render-baselines/TTCOrionVII."
    ),
    "TTCNovaLFS": (
        "The stripe is baked into the two body panels using the CS1 variation mask. "
        "The end signs use different rotated islands; a whole-panel U reflection "
        "would move the doors. See novatex.py and the paired flank references."
    ),
    "GOMCID4505": (
        "the MCI D4505's GO livery is painted into the full flank panels, not into "
        "a decal island: the front-quarter panel is a single 63,615 cm2 quad pair "
        "sampling uv (0.1823, 0.7382, 0.2581, 0.3218), emblem included. Of the 395 "
        "flank rects, 187 are all-correct and 208 are sampled by BOTH sides of the "
        "body at once (face 672 at x=+129 handedness +0.99 and face 1408 at x=-129 "
        "handedness -0.99, same rect), which is the normal shape of a two-sided "
        "livery sharing one atlas island -- and `repair()` raises on it by design "
        "(\"one rect cannot need both\"). Nothing on this asset is repaired, so an "
        "island rect would describe a mechanism that is not there. Both flanks "
        "were reviewed; see tests/render-baselines/GOMCID4505."
    ),
}


@dataclass
class Tri:
    index: int
    p: tuple[Vec3, Vec3, Vec3]
    uv: tuple[tuple[float, float], tuple[float, float], tuple[float, float]]
    n: Vec3

    def area(self) -> float:
        a = _sub(self.p[1], self.p[0])
        b = _sub(self.p[2], self.p[0])
        return 0.5 * _norm(_cross(a, b))

    def uv_box(self) -> tuple[float, float, float, float]:
        """(umin, umax, vmin, vmax)."""
        us = [t[0] for t in self.uv]
        vs = [t[1] for t in self.uv]
        return min(us), max(us), min(vs), max(vs)

    def basis(self) -> tuple[Vec3, Vec3] | None:
        """dp/du and dp/dv, or None for a degenerate triangle."""
        du1 = self.uv[1][0] - self.uv[0][0]
        dv1 = self.uv[1][1] - self.uv[0][1]
        du2 = self.uv[2][0] - self.uv[0][0]
        dv2 = self.uv[2][1] - self.uv[0][1]
        det = du1 * dv2 - dv1 * du2
        if abs(det) < 1e-14:
            return None
        a = _sub(self.p[1], self.p[0])
        b = _sub(self.p[2], self.p[0])
        dpu = tuple((a[k] * dv2 - b[k] * dv1) / det for k in range(3))
        dpv = tuple((-a[k] * du2 + b[k] * du1) / det for k in range(3))
        return dpu, dpv

    def handedness(self) -> float | None:
        """+1 unmirrored, -1 mirrored, None if degenerate."""
        b = self.basis()
        if b is None or _norm(self.n) < 1e-12:
            return None
        dpu, dpv = b
        cr = _cross(dpu, dpv)
        nc = _norm(cr)
        if nc < 1e-15:
            return None
        return _dot(cr, _unit(self.n)) / nc

    def du_along(self, axis: int = 2) -> float:
        """d(u)/d(coordinate `axis`) -- the sign on the model's own axis."""
        b = self.basis()
        return b[0][axis] if b else 0.0

    def inside(self, island) -> bool:
        u0, u1, v0, v1 = island
        umin, umax, vmin, vmax = self.uv_box()
        return (u0 - 1e-6 <= umin and umax <= u1 + 1e-6
                and v0 - 1e-6 <= vmin and vmax <= v1 + 1e-6)


# ------------------------------------------------------------------ vector maths


def _sub(a, b):
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _dot(a, b):
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _cross(a, b):
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def _norm(a):
    return math.sqrt(_dot(a, a))


def _unit(a):
    n = _norm(a)
    return (a[0] / n, a[1] / n, a[2] / n) if n > 1e-15 else (0.0, 0.0, 0.0)


# ------------------------------------------------------------------------ public


def triangles(verts, uvs, tris, normals):
    for fi, t in enumerate(tris):
        if len(t) != 3:
            continue
        yield Tri(fi, (verts[t[0]], verts[t[1]], verts[t[2]]),
                  (uvs[t[0]], uvs[t[1]], uvs[t[2]]), normals[t[0]])


def logo_faces(verts, uvs, tris, normals, islands) -> list[Tri]:
    return [t for t in triangles(verts, uvs, tris, normals)
            if any(t.inside(i) for i in islands)]


def audit(verts, uvs, tris, normals, islands=None) -> dict:
    """Summarise handedness, overall and for the logo faces."""
    all_t = list(triangles(verts, uvs, tris, normals))
    out = {
        "tris": sum(1 for t in all_t if t.handedness() is not None),
        "unmirrored": 0,
        "mirrored": 0,
        "logo": [],
    }
    for t in all_t:
        h = t.handedness()
        if h is None:
            continue
        out["unmirrored" if h > 0.5 else "mirrored"] += 1
    if islands:
        for t in logo_faces(verts, uvs, tris, normals, islands):
            umin, umax, vmin, vmax = t.uv_box()
            out["logo"].append({
                "face": t.index,
                "normal": t.n,
                "handed": t.handedness(),
                "du_along_length": t.du_along(),
                "uv": (umin, umax, vmin, vmax),
                "area": t.area(),
            })
    return out


def repair(verts, uvs, tris, normals, islands) -> dict:
    """Reverse u across each logo rect that the mesh samples mirrored.

    Works per rect, not per face: see the module docstring. Raises if a rect
    holds both correct and mirrored faces, or if reflecting it would fail to
    unmirror a face or would move that face off its own rect.

    Returns {"flipped": [face indexes], "count": n, "face": [{face, before,
    after, rect, u_mid}], "rects": n, "rectsFlipped": [[u0,u1,v0,v1], ...]}.
    Idempotent.
    """
    touched: list[dict] = []
    rects: dict[tuple, list[Tri]] = {}
    for t in logo_faces(verts, uvs, tris, normals, islands):
        key = tuple(round(x, 6) for x in t.uv_box())
        rects.setdefault(key, []).append(t)

    flipped_rects = []
    for key, faces in sorted(rects.items()):
        signs = [h for h in (f.handedness() for f in faces) if h is not None]
        if not signs:
            continue
        if any(h > 0 for h in signs) and any(h < 0 for h in signs):
            raise RuntimeError(
                f"uv rect {key}: {sum(h > 0 for h in signs)} faces read correctly and "
                f"{sum(h < 0 for h in signs)} are mirrored; one rect cannot need both")
        if all(h > 0 for h in signs):
            continue
        umin, umax = key[0], key[1]
        mid = (umin + umax) / 2.0
        slots = sorted({vi for f in faces for vi in tris[f.index]})
        for si in slots:
            uu, vv = uvs[si]
            uvs[si] = (2.0 * mid - uu, vv)
        for f in faces:
            idx = tris[f.index]
            moved = Tri(f.index, f.p, (uvs[idx[0]], uvs[idx[1]], uvs[idx[2]]), f.n)
            check = moved.handedness()
            if check is None or check < 0:
                raise RuntimeError(
                    f"face {f.index}: rect reflection did not unmirror (handedness {check})")
            moved_box = tuple(round(x, 6) for x in moved.uv_box())
            if moved_box != key:
                raise RuntimeError(
                    f"face {f.index}: reflection moved the rect {key} -> {moved_box}")
            touched.append({"face": f.index, "before": f.handedness(),
                            "after": check, "rect": list(key), "u_mid": mid})
        flipped_rects.append(list(key))

    return {"flipped": [r["face"] for r in touched], "count": len(touched),
            "face": touched, "rects": len(flipped_rects),
            "rectsFlipped": flipped_rects}
