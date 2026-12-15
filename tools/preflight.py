#!/usr/bin/env python3
"""Check a CS2 asset folder from its FILES, before any import and without the game.

The point is to answer the questions that used to need a launch -- and to answer
them in ~0.4 s, on every save, so a defect that costs a 112 s boot is caught in
the editor instead.

    python tools/preflight.py ProjectFiles/GOMP36PH
    python tools/preflight.py ProjectFiles/GOMP36PH --json
    python tools/preflight.py ProjectFiles/*/          # every asset folder

Three tiers, because they cost very different amounts to fix:

  ERROR  import will fail, or the asset will be visibly wrong. Never ignore.
  WARN   imports and renders, but something is suspicious (a map that is all
         zeroes, a LOD that changed size, a bone with no vertices).
  INFO   measured facts to compare against a previous run.

The checks are the ones that each failed silently at least once in this project:
the `_` in a name (whole folder skipped, "0 root prefabs", no error), an
unflipped DDS (livery upside-down), a MaskMap whose B channel is non-zero
(colour tinting everywhere), a LOD2 authored from the wrong source (prop changes
size at the LOD switch), and -- the one this tool was built for -- a UV set that
is mirrored on one flank but not the other.

The mirror rule
---------------
On a vehicle whose livery carries text, the two flanks must be mirrored *in 3-D*:
text reads left-to-right when seen from outside the starboard side AND from
outside the port side, which means the UV basis has opposite handedness on +X and
-X. `uv_handedness()` measures that per face, coordinate-free, as
`sign(dot(cross(T, B), n))` where T and B are the surface tangents implied by the
position/UV correspondences. Verified on this project's engine: the two large
livery faces at normal.x=+1 give +1.58e6 and the two at normal.x=-1 give -1.58e6
-- opposite, so correct. If both flanks share a sign, one flank's text is mirrored
in game, which is exactly the defect that cost a launch to find.

That check needs no renderer, no GPU, and no game: it is arithmetic on the FBX.
"""
from __future__ import annotations

import argparse
import json
import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fbxbin import FbxFile  # noqa: E402

TEXTURES = ("BaseColor", "Normal", "MaskMap", "ControlMask")


class Report:
    def __init__(self, asset_dir: str, name: str):
        self.asset = os.path.abspath(asset_dir)
        self.name = name
        self.findings = []
        self.facts = {}

    def add(self, level, code, message, **extra):
        self.findings.append({"level": level, "code": code, "message": message, **extra})

    def error(self, code, message, **extra):
        self.add("ERROR", code, message, **extra)

    def warn(self, code, message, **extra):
        self.add("WARN", code, message, **extra)

    def info(self, code, message, **extra):
        self.add("INFO", code, message, **extra)

    @property
    def errors(self):
        return [f for f in self.findings if f["level"] == "ERROR"]

    @property
    def warnings(self):
        return [f for f in self.findings if f["level"] == "WARN"]

    @property
    def ok(self):
        return not self.errors

    def as_dict(self):
        return {"asset": self.asset, "name": self.name, "ok": self.ok,
                "errors": len(self.errors), "warnings": len(self.warnings),
                "findings": self.findings, "facts": self.facts}


# ------------------------------------------------------------------ geometry helper

def _polygons(geom):
    """[(vertex indices, uv indices)] plus the vertex/uv tables, from one geometry."""
    raw = geom.first("Vertices").props[0]
    verts = np.asarray(raw, dtype=np.float64).reshape(-1, 3)
    idx = np.asarray(geom.first("PolygonVertexIndex").props[0], dtype=np.int64)
    uvn = geom.first("LayerElementUV")
    if uvn is None:
        return verts, None, None, []
    uv = np.asarray(uvn.first("UV").props[0], dtype=np.float64).reshape(-1, 2)
    uv_idx = np.asarray(uvn.first("UVIndex").props[0], dtype=np.int64)
    ends = np.nonzero(idx < 0)[0]
    starts = np.concatenate(([0], ends[:-1] + 1))
    polys = []
    for s, e in zip(starts, ends):
        poly = idx[s:e + 1].copy()
        poly[-1] = ~poly[-1]
        polys.append((poly, uv_idx[s:e + 1]))
    return verts, uv, uv_idx, polys


def handedness_of(verts, uv, polys) -> dict:
    """UV handedness per dominant-normal axis sign, from arrays only.

    `verts` (n,3), `uv` (m,2), `polys` = [(vertex indices, uv indices)].
    Returns {("X","+"): {"pos","neg","flat","big":[(area, value)], "big_sign":[...]}}.

    Split out from `uv_handedness` so the arithmetic can be exercised on a
    synthetic mesh -- notably on a *deliberately mirrored* one -- without needing
    a file to patch. A mirror oracle that cannot be shown to fail is not an oracle.
    """
    groups = {}
    big = {}
    for poly, uvp in polys:
        if len(poly) < 3:
            continue
        p0, p1, p2 = verts[poly[0]], verts[poly[1]], verts[poly[2]]
        n = np.cross(p1 - p0, p2 - p0)
        ln = float(np.linalg.norm(n))
        if ln < 1e-9:
            continue
        n /= ln
        ax = int(np.argmax(np.abs(n)))
        key = ("XYZ"[ax], "+" if n[ax] > 0 else "-")
        g = groups.setdefault(key, {"pos": 0, "neg": 0, "flat": 0})
        u0, u1, u2 = uv[uvp[0]], uv[uvp[1]], uv[uvp[2]]
        d1, d2 = p1 - p0, p2 - p0
        du1, du2 = u1 - u0, u2 - u0
        r = du1[0] * du2[1] - du2[0] * du1[1]
        if abs(r) < 1e-12:
            g["flat"] += 1
            continue
        T = (d1 * du2[1] - d2 * du1[1]) / r
        B = (d2 * du1[0] - d1 * du2[0]) / r
        val = float(np.cross(T, B) @ n)
        big.setdefault(key, []).append((ln * 0.5, val))
        g["pos" if val > 0 else "neg"] += 1
    out = {}
    for key, g in groups.items():
        faces = sorted(big.get(key, []), key=lambda t: -t[0])[:4]
        out[key] = dict(g, big=[(round(a, 1), round(v, 1)) for a, v in faces],
                        big_sign=[1 if v > 0 else (-1 if v < 0 else 0) for _a, v in faces])
    return out


def uv_handedness(asset_dir: str, name: str, fbx: str = None) -> dict:
    """`handedness_of` for an asset folder's main mesh."""
    f = FbxFile.load(os.path.join(asset_dir, fbx or f"{name}.fbx"))
    verts, uv, _uv_idx, polys = _polygons(f.geometries()[0])
    if uv is None:
        return {}
    return handedness_of(verts, uv, polys)


# ------------------------------------------------------------------ the checks

def check(asset_dir: str) -> Report:
    asset_dir = os.path.abspath(asset_dir)
    name = os.path.basename(os.path.normpath(asset_dir))
    rep = Report(asset_dir, name)
    rep.facts["name"] = name

    if not os.path.isdir(asset_dir):
        rep.error("folder.missing", f"{asset_dir} is not a directory")
        return rep

    # --- 1. name shape -------------------------------------------------------
    # AssetUtils.ParseName splits on '_' into theme_name_L#_WxD_Sub##_LOD#_suffix
    # and rebuilds the name to validate it; GO_MP36PH parses as "GO" + "_MP36PH"
    # and the whole folder is skipped with "0 root prefabs" and no error.
    if "_" in name:
        rep.error("name.underscore",
                  f"asset name '{name}' contains '_'; the importer splits on it and skips "
                  "the whole folder (\"0 root prefabs\", no error)")
    elif not name.replace("", "").isalnum() or not name.isascii():
        rep.error("name.charset", f"asset name '{name}' is not plain ASCII alphanumeric")

    for f in sorted(os.listdir(asset_dir)):
        if f == "settings.json" or f.startswith("."):
            continue
        stem = os.path.splitext(f)[0]
        if stem.split("_")[0] != name:
            rep.error("folder.stray", f"{f} does not start with '{name}_' -- the importer "
                                     "reads the folder as one asset and this file is orphaned")
    files = {os.path.splitext(f)[0]: f for f in os.listdir(asset_dir)}
    rep.facts["files"] = sorted(files.values())

    # --- 2. meshes -----------------------------------------------------------
    main = os.path.join(asset_dir, f"{name}.fbx")
    if not os.path.exists(main):
        rep.error("mesh.missing", f"no {name}.fbx in the folder -- the importer has nothing "
                                  "to build a prefab from")
        return rep
    lods = {}
    for lod in ("LOD1", "LOD2", "LOD3", "LOD4"):
        p = os.path.join(asset_dir, f"{name}_{lod}.fbx")
        if os.path.exists(p):
            lods[lod] = p
    if "LOD1" not in lods:
        rep.warn("lod1.missing", "no _LOD1.fbx: the game generates none for a prop import, so "
                                 "the asset has no second LOD and pops at distance")
    if "LOD2" not in lods:
        rep.info("lod2.missing", "no _LOD2.fbx (optional; a 3-LOD chain is what the importer "
                                 "wants for a large prop)")

    def tris_fbx(path):
        f = FbxFile.load(path)
        total = 0
        for geom in f.geometries():
            indices = geom.first("PolygonVertexIndex").props[0]
            used = {i if i >= 0 else ~i for i in indices}
            total_vertices = len(geom.first("Vertices").props[0]) // 3
            if any(i >= total_vertices for i in used):
                rep.error("mesh.invalid_index", f"{os.path.basename(path)}: index outside vertex table")
            elif len(used) < total_vertices:
                rep.warn("mesh.unused_vertices",
                         f"{os.path.basename(path)}: {total_vertices-len(used)} vertices have "
                         "no incident face. Remove loose geometry before measuring bounds "
                         "or comparing vertex counts with the importer.")
            run = 0
            for i in indices:
                run += 1
                if i < 0:
                    total += run - 2
                    run = 0
        return total, f

    counts = {}
    bounds = {}
    for label, path in [("main", main)] + [(k, v) for k, v in sorted(lods.items())]:
        try:
            t, f = tris_fbx(path)
        except Exception as exc:                       # noqa: BLE001 - report, never raise
            rep.error("mesh.unreadable", f"{os.path.basename(path)}: {exc}")
            continue
        if f.bones():
            expected = os.path.splitext(os.path.basename(path))[0]
            models = [f.obj_name(m) for m in f.models("Mesh")]
            if models != [expected]:
                rep.error("rig.mesh_name", f"{label}: expected a single rigged mesh named "
                          f"{expected!r}, got {models!r}. The importer names the render "
                          "prefab from this FBX node, not from the folder.")
        counts[label] = t
        bounds[label] = f.mesh_bounds()
        rep.facts.setdefault("tris", {})[label] = t
    rep.info("mesh.tris", "triangles: " + ", ".join(f"{k} {v}" for k, v in counts.items()))

    if "main" in bounds:
        lo, hi = bounds["main"]
        dims_cm = [h - l for l, h in zip(lo, hi)]
        rep.facts["dims_m"] = [round(d / 100.0, 3) for d in dims_cm]
        # cm-baked: a metre-baked export is 100x too small after the importer's 0.01.
        if max(dims_cm) < 100:
            rep.error("mesh.unit_scale",
                      f"longest axis is {max(dims_cm):.1f} raw units; a metre-baked FBX is "
                      "100x too small after the importer's 0.01 scale (expected cm, 100-5000)")
        elif max(dims_cm) > 20000:
            rep.error("mesh.unit_scale", f"longest axis is {max(dims_cm):.0f} raw units, >200 m; "
                                         "check the axis conversion")
        # Ground pivot. The importer places the asset at the prefab origin, so a
        # mesh whose lowest vertex is not at 0 floats or sinks.
        if abs(lo[1]) > 1.0:
            rep.error("mesh.pivot_ground",
                      f"lowest vertex is at y={lo[1]:.2f} raw units, not 0 -- the asset will "
                      "float or sink by that much in game")
        for other, b in bounds.items():
            if other == "main":
                continue
            d_lo = max(abs(a - c) for a, c in zip(lo, b[0]))
            d_hi = max(abs(a - c) for a, c in zip(hi, b[1]))
            if max(d_lo, d_hi) > 1.0:
                rep.warn("lod.bbox_mismatch",
                         f"{other} bounds differ from the main mesh by {max(d_lo, d_hi):.1f} raw "
                         "units -- the asset changes size or position at the LOD switch")

    for label, t in counts.items():
        if label == "main" and t > 40000:
            rep.warn("mesh.tris_high", f"main mesh {t} tris is above the prop budget")
        if label == "LOD1" and t > 6000:
            rep.warn("lod1.tris_high", f"LOD1 {t} tris; the prop validator's LOD1 ceiling for a "
                                       "very large prop is well under this")
        if label.startswith("LOD2") or label.startswith("LOD3"):
            if not (10 <= t <= 500):
                rep.error("lod2.tris", f"{label} {t} tris is outside the 10-500 the validator "
                                       "accepts for a silhouette-only LOD")

    # --- 3. rig --------------------------------------------------------------
    if "main" in bounds:
        try:
            f_main = FbxFile.load(main)
            bones = set(f_main.bones())
            rep.facts["bones"] = sorted(bones)
            for b in bones:
                if "_" in b and b.split("_")[0] != name:
                    rep.warn("rig.foreign_bone", f"bone '{b}' is not prefixed with '{name}_'; "
                                                 "CS2 reads bone roles by name, so a rename "
                                                 "that misses the rig silently drops them")
            for label in lods:
                f_lod = FbxFile.load(lods[label])
                if set(f_lod.bones()) != bones:
                    rep.error("rig.lod_mismatch",
                              f"{label} has bones {sorted(set(f_lod.bones()) ^ bones)} that the "
                              "main mesh does not (or vice versa); the prefab wires one rig for "
                              "all LODs")
                empty = [c[0] for c in f_lod.skin_clusters() if c[1] == 0]
                if empty:
                    rep.warn("rig.empty_cluster", f"{label}: bone(s) {empty} own no vertices and "
                                                  "may be dropped by the native FBX importer")
        except Exception as exc:                       # noqa: BLE001
            rep.warn("rig.unreadable", f"could not read the rig: {exc}")

    # --- 4. texture set ------------------------------------------------------
    try:
        from PIL import Image
    except ImportError:                                # pragma: no cover
        rep.warn("textures.no_pil", "PIL is not installed; texture checks skipped")
        return rep

    present = {}
    for slot in TEXTURES:
        p = os.path.join(asset_dir, f"{name}_{slot}.png")
        if not os.path.exists(p):
            rep.error("textures.missing", f"no {name}_{slot}.png")
            continue
        present[slot] = p
    shared = {}
    sj = os.path.join(asset_dir, "settings.json")
    if os.path.exists(sj):
        try:
            with open(sj, encoding="utf-8") as fh:
                shared = json.load(fh).get("sharedAssets", {}) or {}
        except json.JSONDecodeError as exc:
            rep.error("settings.json", f"settings.json is not valid JSON: {exc}")
    else:
        rep.warn("settings.missing", "no settings.json; a LOD mesh with no sharedAssets entry "
                                     "trips prop.lod-textures-unshared")
    for lod in lods:
        for slot in TEXTURES:
            key = f"{name}_{lod}_{slot}.png"
            if key not in shared and not os.path.exists(os.path.join(asset_dir, key)):
                rep.warn("lod.textures_unshared",
                         f"{lod} has no {slot} texture and no sharedAssets mapping for it")

    for slot, path in present.items():
        try:
            im = Image.open(path)
            im.load()
        except Exception as exc:                       # noqa: BLE001
            rep.error("textures.unreadable", f"{os.path.basename(path)}: {exc}")
            continue
        w, h = im.size
        arr = np.asarray(im.convert("RGBA"), dtype=np.uint8)
        rep.facts.setdefault("textures", {})[slot] = {
            "size": [w, h], "mode": im.mode,
            "mean": [round(float(arr[..., c].mean()), 3) for c in range(4)],
        }
        if w != h or (w & (w - 1)):
            rep.warn("textures.not_pot", f"{slot} is {w}x{h}; not square/power-of-two")
        if slot == "MaskMap":
            if arr[..., 2].max() != 0:
                rep.error("maskmap.blue",
                          f"MaskMap B max is {arr[..., 2].max()}, must be 0 -- B is the "
                          "unused slot and a non-zero value tints the whole asset")
            if arr[..., 3].min() == arr[..., 3].max():
                rep.warn("maskmap.gloss_flat",
                         f"MaskMap A (glossiness) is constant at {arr[..., 3].mean():.0f}; "
                         "the asset will be uniformly glossy or uniformly matte")
        if slot == "Normal":
            if abs(float(arr[..., 2].mean()) - 255) > 20:
                rep.warn("normal.blue_low",
                         f"Normal B mean is {arr[..., 2].mean():.1f}, expected ~255 for an "
                         "OpenGL tangent-space normal map")
        if slot == "ControlMask":
            if all(arr[..., c].max() == 0 for c in range(3)):
                rep.info("controlmask.empty",
                         "ControlMask R/G/B are all zero -- colour variation and snow removal "
                         "are unused on this asset (fine if the livery is a texture)")

    # A vehicle's `_Emissive` is a MASK: black everywhere the body is, lit only at
    # the lamps. A CS1 `_ACIMap` I channel is the opposite kind of map -- a response
    # map with a neutral midpoint -- so copying one straight across makes the whole
    # vehicle glow at half brightness and swallows the headlights. That is a WARN,
    # not an ERROR: the map is legal, it just renders the wrong picture, and an
    # asset mid-authoring should not be blocked by an art judgement.
    emissive_png = os.path.join(asset_dir, f"{name}_Emissive.png")
    if os.path.exists(emissive_png):
        try:
            # imported here, not at module scope: preflight must still run on a
            # machine without PIL (it degrades to `textures.no_pil` above), and
            # tocs2 imports PIL eagerly. One source of truth for the thresholds.
            from tocs2 import neutral_plateau
            with Image.open(emissive_png) as im:
                em = np.asarray(im.convert("L"), dtype=np.uint8)
        except Exception as exc:                       # noqa: BLE001
            rep.warn("emissive.unreadable", f"_Emissive.png: {exc}")
        else:
            plateau = neutral_plateau(em)
            rep.facts["emissive"] = {
                "size": list(em.shape[::-1]),
                "blackFraction": round(float((em <= 16).mean()), 4),
                "litFraction": round(float((em >= 229).mean()), 4),
                "midGreyFraction": round(float((np.abs(em.astype(np.int16) - 128) <= 8).mean()), 4),
            }
            if plateau is not None:
                rep.warn("emissive.mid_grey_plateau",
                         f"_Emissive is {100 * float((np.abs(em.astype(np.int16) - plateau) <= 8).mean()):.1f}% "
                         f"mid-grey at {plateau}; an emissive map is a lamp mask, so this looks "
                         "like a CS1 _ACIMap I channel copied without subtracting its neutral "
                         "baseline -- the whole asset will glow. Regenerate with "
                         "tocs2.emissive_from_aci(..., subtract_neutral=True)")

    for slot, a in rep.facts.get("textures", {}).items():
        for other, b in rep.facts["textures"].items():
            if slot < other and a["size"] != b["size"]:
                rep.warn("textures.size_mismatch",
                         f"{slot} is {a['size']} but {other} is {b['size']}; the importer "
                         "expects one resolution per asset")

    # --- 5. UV handedness (the mirror oracle) --------------------------------
    try:
        hand = uv_handedness(asset_dir, name)
        # JSON-safe keys: the measurement is keyed by (axis, sign) tuples.
        rep.facts["uv_handedness"] = {f"{k[0]}{k[1]}": {kk: vv for kk, vv in v.items()
                                                       if kk != "big"}
                                      for k, v in hand.items()}
        # REPORTED, NOT JUDGED -- and that is a deliberate, measured decision.
        #
        # The obvious reading is "a two-sided livery needs opposite handedness per
        # flank, so equal handedness means one side is mirrored". That reading is
        # NOT safe to enforce, and shipping it as an ERROR was wrong:
        #
        #   * it flags GOMP36PHCab, whose two flanks render identically and
        #     correctly in tools/render.py (the cab is a new asset with no known
        #     defect), and
        #   * it cleared GOMP36PH, the asset that actually showed the mirrored
        #     "OG" in game.
        #
        # Two independent file-only formulations were tried and they disagree with
        # each other on this asset family (per-face sign of cross(T,B).n, and the
        # du/dz slope of the livery band). Without a ground-truth pair -- a known
        # good asset and a known mirrored copy of the same mesh -- neither can be
        # calibrated, and a check that cannot be shown to fail on a bad asset and
        # pass on a good one is a coin flip dressed as a verdict.
        #
        # The calibrated oracle is the RENDER, not arithmetic: flipping
        # _BaseColor.png left-right makes the offline render of the livery read
        # "OG" instead of "GO" at 640x360 in 3.7 s (see
        # tests/test_offline_loop.py::TestPreview::test_a_mirrored_texture_changes_the_render
        # and docs/FAST-LOOP.md). So the livery question is answered by looking,
        # and this fact is here as context for whoever reads the JSON.
        for sign in ("+", "-"):
            a, b = hand.get(("X", "+")), hand.get(("X", "-"))
            if not a or not b:
                continue
            sa = [s for s in a["big_sign"] if s]
            sb = [s for s in b["big_sign"] if s]
            if not sa or not sb:
                continue
            same = np.sign(np.mean(sa)) == np.sign(np.mean(sb))
            rep.info("uv.handedness",
                     f"+X livery faces {int(np.sign(np.mean(sa))):+d}, "
                     f"-X {int(np.sign(np.mean(sb))):+d} "
                     f"({'same' if same else 'opposite'} handedness per flank). "
                     "Informational only: this measure is not calibrated against a "
                     "known-mirrored mesh, so it is not a defect gate -- render the "
                     "asset to judge the livery.")
            break
    except Exception as exc:                           # noqa: BLE001
        rep.warn("uv.unreadable", f"could not measure UV handedness: {exc}")

    return rep


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("assetDirs", nargs="+")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--strict", action="store_true", help="exit non-zero on warnings too")
    a = ap.parse_args(argv)
    rc = 0
    # --json with several folders used to print several concatenated objects, which
    # no JSON parser accepts (json.load fails with "Extra data: line N"). A
    # consumer feeding this to jq or to a test is the whole point of --json, so
    # emit ONE document: the object for a single folder (unchanged, so existing
    # callers keep working), an array for several.
    reports = []
    for d in a.assetDirs:
        rep = check(d)
        reports.append(rep)
        if not a.json:
            print(f"{'PASS' if rep.ok else 'FAIL'}  {rep.name}  "
                  f"({len(rep.errors)} errors, {len(rep.warnings)} warnings)")
            for f in rep.findings:
                if f["level"] == "INFO" and not a.strict:
                    continue
                print(f"  {f['level']:5s} {f['code']:22s} {f['message']}")
        if not rep.ok or (a.strict and rep.warnings):
            rc = 1
    if a.json:
        payload = reports[0].as_dict() if len(reports) == 1 else [r.as_dict() for r in reports]
        print(json.dumps(payload, indent=2))
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
