"""The livery logo must not be mirrored on any exported body asset.

The GO emblem is text, so a UV island sampled with u reversed renders it
back-to-front. That is what shipped for months: every LOD of all four body
assets carried logo quads with handedness -1.0, so the emblem read "OG" with
both glyphs mirror-imaged -- and it was invisible to every check that only
looked at vertex positions, because no position was ever wrong.

What is asserted here needs no renderer, no Blender and no game: it reads the
FBX the Asset Importer reads and solves the UV basis of the logo faces. Two
independent statements of the same fact:

  handedness  the sign of (dp/du x dp/dv).n. Positive means the texture reads
              the right way round to a viewer outside the surface. This holds
              for any face on any axis, so it also covers the cab's nose badge.
  du/d(side)  on a flank face (normal along X, body axis Z) handedness +1 is
              equivalent to du/dz having the sign -normal.x: a viewer on +X has
              screen-right = -Z, one on -X has screen-right = +Z. This is the
              check that would have caught the defect in a diff of two numbers.

`tests/test_uvaudit.py` covers the maths itself on synthetic quads; this file
covers the files that ship.
"""
from __future__ import annotations

import os

import pytest

import uvaudit
from fbxbin import FbxFile

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")

#: Every exported body asset, and the LODs that carry the logo faces.
ASSETS = {
    "GOMP36PH": ["GOMP36PH.fbx", "GOMP36PH_LOD1.fbx", "GOMP36PH_LOD2.fbx"],
    "GOMP36PHCoach": ["GOMP36PHCoach.fbx", "GOMP36PHCoach_LOD1.fbx"],
    "GOMP36PHBikeCoach": ["GOMP36PHBikeCoach.fbx", "GOMP36PHBikeCoach_LOD1.fbx"],
    "GOMP36PHCab": ["GOMP36PHCab.fbx", "GOMP36PHCab_LOD1.fbx"],
}

#: Faces that carry the emblem itself, per asset, so the test fails if the logo
#: quads ever stop being found (an empty set would otherwise pass vacuously).
EXPECTED_LOGO_FACES = {
    "GOMP36PH": 4,          # f1766-1769: two triangles per flank
    "GOMP36PHCoach": 4,     # f1222-1225
    "GOMP36PHBikeCoach": 4,  # same mesh as the coach
    "GOMP36PHCab": 8,       # f1222-1225 side band + f106/107/112/113 nose badge
}


def _mesh(asset: str, filename: str):
    path = os.path.join(ROOT, "ProjectFiles", asset, filename)
    fbx = FbxFile.load(path)
    return fbx.corner_arrays()


@pytest.fixture(scope="module")
def audits():
    out = {}
    for asset, files in ASSETS.items():
        islands = uvaudit.LOGO_ISLANDS[asset]
        out[asset] = {}
        for filename in files:
            c = _mesh(asset, filename)
            out[asset][filename] = (
                uvaudit.audit(c["verts"], c["uvs"], c["tris"], c["normals"], islands),
                c,
            )
    return out


@pytest.mark.parametrize("asset", sorted(ASSETS))
def test_logo_faces_are_found_on_every_lod(audits, asset):
    """The island table must still match the mesh, on every LOD.

    A repair that silently stops matching would "pass" every handedness test by
    finding nothing, so the count is asserted first.
    """
    for filename in ASSETS[asset]:
        found = len(audits[asset][filename][0]["logo"])
        assert found == EXPECTED_LOGO_FACES[asset], (
            f"{asset}/{filename}: logo island {uvaudit.LOGO_ISLANDS[asset]} matches "
            f"{found} faces, expected {EXPECTED_LOGO_FACES[asset]}")


@pytest.mark.parametrize("asset", sorted(ASSETS))
def test_logo_faces_are_not_mirrored(audits, asset):
    """handedness > 0 on every logo face: the emblem reads the right way round."""
    for filename in ASSETS[asset]:
        for d in audits[asset][filename][0]["logo"]:
            assert d["handed"] is not None
            assert d["handed"] > 0.9, (
                f"{asset}/{filename} face {d['face']}: handedness {d['handed']:+.3f} "
                f"-- the logo samples its island mirrored")


@pytest.mark.parametrize("asset", sorted(ASSETS))
def test_flank_logo_runs_the_expected_way_along_the_body(audits, asset):
    """du/dz must oppose the side: negative on +X, positive on -X.

    This is the same fact as the handedness test for a flank face, written in
    the terms a mesh author would use, and it is the number that identifies the
    bug in a diff: before the repair the loco read +/-523.6 and the coach
    +/-931.5 with the signs swapped.
    """
    for filename in ASSETS[asset]:
        checked = 0
        for d in audits[asset][filename][0]["logo"]:
            if abs(d["normal"][0]) <= 0.7:
                continue                      # nose badge: normal is along Z
            want = -1 if d["normal"][0] > 0 else +1
            got = 1 if d["du_along_length"] > 0 else -1
            assert got == want, (
                f"{asset}/{filename} face {d['face']} (normal.x {d['normal'][0]:+.2f}): "
                f"du/dz {d['du_along_length']:+.2f} has the sign that reads mirrored")
            checked += 1
        assert checked == 4, (
            f"{asset}/{filename}: expected 4 flank logo faces, checked {checked}")


@pytest.mark.parametrize("asset", sorted(ASSETS))
def test_repair_is_a_no_op_on_the_exported_files(audits, asset):
    """Re-running the repair on the shipped FBX must change nothing.

    The repair is applied while rigging, so a shipped file that still needs it
    means the rig step did not run -- and one that the repair *alters* is a file
    whose UVs are not in the state the pipeline claims.
    """
    for filename in ASSETS[asset]:
        _audit, c = audits[asset][filename]
        result = uvaudit.repair(c["verts"], c["uvs"], c["tris"], c["normals"],
                                uvaudit.LOGO_ISLANDS[asset])
        assert result["count"] == 0, (
            f"{asset}/{filename}: {result['count']} logo faces still mirrored "
            f"(rects {result['rectsFlipped']})")


@pytest.mark.parametrize("asset", sorted(ASSETS))
def test_logo_uvs_stay_inside_the_island(asset):
    """The repair reflects u about the rect's own centre, so the rect must not move.

    Guards the property that makes the repair safe: the quads keep sampling
    exactly the same rectangle of the atlas, and only the direction reverses.
    """
    for filename in ASSETS[asset]:
        c = _mesh(asset, filename)
        before = uvaudit.logo_faces(c["verts"], c["uvs"], c["tris"], c["normals"],
                                    uvaudit.LOGO_ISLANDS[asset])
        boxes = {t.index: tuple(round(x, 6) for x in t.uv_box()) for t in before}
        uvaudit.repair(c["verts"], c["uvs"], c["tris"], c["normals"],
                       uvaudit.LOGO_ISLANDS[asset])
        after = uvaudit.logo_faces(c["verts"], c["uvs"], c["tris"], c["normals"],
                                   uvaudit.LOGO_ISLANDS[asset])
        assert {t.index for t in after} == set(boxes), (
            f"{asset}/{filename}: logo face set changed {sorted(boxes)} -> "
            f"{sorted(t.index for t in after)}")
        for t in after:
            assert tuple(round(x, 6) for x in t.uv_box()) == boxes[t.index], (
                f"{asset}/{filename} face {t.index}: uv rect moved "
                f"{boxes[t.index]} -> {tuple(round(x, 6) for x in t.uv_box())}")


@pytest.mark.parametrize("asset,magnitude", [
    ("GOMP36PH", 523.6),        # 4.0 m band over 0.7634 u, in cm
    ("GOMP36PHCoach", 931.5),   # 4.464 m band over 0.4793 u
    ("GOMP36PHBikeCoach", 931.5),
    ("GOMP36PHCab", 931.5),     # the cab body reuses the coach mesh
])
def test_du_dz_magnitude_matches_the_quoted_numbers(audits, asset, magnitude):
    """pin |du/dz| on the flank quads to the figures WORKFLOWS.md quotes.

    The magnitude is (band length in cm) / (band width in u), so it is a
    property of the asset, not of the repair: the repair only flips the sign.
    A change here means the island table or the mesh scale moved, and the
    numbers in the doc went stale with it.
    """
    for filename in ASSETS[asset]:
        for d in audits[asset][filename][0]["logo"]:
            if abs(d["normal"][0]) <= 0.7:
                continue
            assert abs(d["du_along_length"]) == pytest.approx(magnitude, rel=0.01), (
                f"{asset}/{filename} face {d['face']}: |du/dz| "
                f"{abs(d['du_along_length']):.1f}, doc says {magnitude}")
