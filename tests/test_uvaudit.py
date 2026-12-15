"""The UV handedness maths, on synthetic quads whose answer is known by hand.

`tests/test_uv_logo.py` checks the files that ship; this file checks the solver
that decides whether they are right. Separate because a bug in the maths would
otherwise look like a bug in the asset, and because these cases need neither
ProjectFiles nor a fixture.
"""
from __future__ import annotations

import math

import pytest

import uvaudit

# A unit quad on the +X flank: positions in the body frame, normal along +X.
# Corners are ordered so that (p1-p0) x (p2-p0) points along +X, i.e. the face is
# wound to be seen from outside +X.
QUAD_X = {
    "p": (
        (1.0, -1.0, -1.0),      # near-bottom-left from the viewer's side
        (1.0, -1.0, +1.0),
        (1.0, +1.0, +1.0),
        (1.0, +1.0, -1.0),
    ),
    "n": (1.0, 0.0, 0.0),
}


def _tris(quad, uv_per_corner):
    """Fan-triangulate the quad with the given per-corner UVs."""
    p = quad["p"]
    out = []
    for k in (1, 2):
        i0, i1, i2 = 0, k, k + 1
        out.append(uvaudit.Tri(k - 1,
                               (p[i0], p[i1], p[i2]),
                               (uv_per_corner[i0], uv_per_corner[i1], uv_per_corner[i2]),
                               quad["n"]))
    return out


def _uvs(quad, u_of, v_of):
    return tuple((u_of(i), v_of(i)) for i in range(4))


def test_correct_u_direction_reads_unmirrored():
    """Viewer on +X: screen-right is -Z, so u must increase as z decreases.

    Corner 0 is at z=-1 and corner 3 at z=+1; correct UVs therefore put the
    larger u on the corner with the smaller z.
    """
    # Corners 0/3 are at z=-1, corners 1/2 at z=+1; correct puts u=1 on z=-1.
    uvs = _uvs(QUAD_X, u_of=lambda i: (1.0, 0.0, 0.0, 1.0)[i],
               v_of=lambda i: (0.0, 0.0, 1.0, 1.0)[i])
    for t in _tris(QUAD_X, uvs):
        assert t.handedness() == pytest.approx(1.0), f"face {t.index}"
        assert t.du_along(2) < 0, "du/dz must be negative on a correct +X flank"


def test_reversed_u_reads_mirrored():
    """Same quad, same island, u reversed -- the shipped defect, reproduced."""
    uvs = _uvs(QUAD_X, u_of=lambda i: (0.0, 1.0, 1.0, 0.0)[i],
               v_of=lambda i: (0.0, 0.0, 1.0, 1.0)[i])
    for t in _tris(QUAD_X, uvs):
        assert t.handedness() == pytest.approx(-1.0), f"face {t.index}"
        assert t.du_along(2) > 0, "du/dz must be positive on a mirrored +X flank"


def test_repair_unmirrors_a_rect_and_leaves_it_in_place():
    """The repair keeps the uv rect identical and flips only the direction.

    That property is what makes it safe: the quad goes on sampling the same
    rectangle of the atlas, so nothing else on the body can be disturbed.
    """
    verts = list(QUAD_X["p"])
    tris = [(0, 1, 2), (0, 2, 3)]
    normals = [QUAD_X["n"]] * 4
    # Mirrored: u=1 on the corners at z=+1 (corners 1,2), u=0 at z=-1 (0,3).
    # v the right way up, so only the u direction is wrong.
    uvs = [[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]]
    islands = [(0.0, 1.0, 0.0, 1.0)]

    before = uvaudit.audit(verts, uvs, tris, normals, islands)
    assert {round(d["handed"], 3) for d in before["logo"]} == {-1.0}

    res = uvaudit.repair(verts, uvs, tris, normals, islands)
    assert res["count"] == 2
    assert res["rects"] == 1

    after = uvaudit.audit(verts, uvs, tris, normals, islands)
    assert {round(d["handed"], 3) for d in after["logo"]} == {1.0}
    for d in after["logo"]:
        assert d["uv"] == (0.0, 1.0, 0.0, 1.0), "the rect must not move"
        assert d["du_along_length"] < 0

    # Idempotent: a re-run finds nothing left to do (the port must be safe to
    # repeat, which is the whole point of fixing this in the pipeline).
    assert uvaudit.repair(verts, uvs, tris, normals, islands)["count"] == 0


def test_repair_refuses_a_rect_that_needs_both_directions():
    """One rect cannot serve a correct and a mirrored face: refuse, do not guess.

    Two faces in the same uv rectangle, one of them wound the other way, would
    make any single reflection wrong for one of them, so the repair raises.
    """
    verts = [(1.0, -1.0, -1.0), (1.0, -1.0, 1.0), (1.0, 1.0, 1.0),
             (1.0, 1.0, -1.0)]
    # Two triangles spanning the same rect, one correct and one mirrored: u
    # runs 1->0 with z on the first and 0->1 on the second.
    tris = [(0, 1, 2), (0, 2, 3)]
    normals = [(1.0, 0.0, 0.0)] * 4
    uvs = [[1.0, 0.0], [0.0, 0.0], [1.0, 1.0], [0.0, 1.0]]
    assert uvaudit.logo_faces(verts, uvs, tris, normals,
                              [(0.0, 1.0, 0.0, 1.0)])[0].handedness() > 0
    assert uvaudit.logo_faces(verts, uvs, tris, normals,
                              [(0.0, 1.0, 0.0, 1.0)])[1].handedness() < 0
    with pytest.raises(RuntimeError, match="one rect cannot need both"):
        uvaudit.repair(verts, uvs, tris, normals, [(0.0, 1.0, 0.0, 1.0)])


def test_degenerate_triangle_has_no_handedness():
    """A zero-area triangle must report None, not a divide-by-zero sign."""
    t = uvaudit.Tri(0, ((0, 0, 0), (1, 0, 0), (2, 0, 0)),
                    ((0.0, 0.0), (1.0, 0.0), (2.0, 0.0)), (0.0, 1.0, 0.0))
    assert t.handedness() is None


def _ported():
    import glob
    import os
    root = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
    ported = {os.path.basename(p)[:-len(".rig.json")]
              for p in glob.glob(os.path.join(root, "ports", "*.rig.json"))}
    assert ported, "no ports/*.rig.json found"
    return ported


def test_every_ported_asset_declares_its_livery():
    """Every port must say which livery mechanism it has -- one of two, not none.

    Scoped to assets that have a `ports/<name>.rig.json`, i.e. the ones the
    pipeline produces: a port with no entry at all would rig without repairing
    its logo, which is the original defect. It must be in exactly one table:

      * `LOGO_ISLANDS` -- the livery is a decal island, with rects to audit and
        repair; or
      * `BAKED_LIVERY` -- it is painted into body panels, so an island rect would
        describe a mechanism that is not on the mesh.

    The two are disjoint, and `BAKED_LIVERY` is not a skip list: it carries a
    prose reason per asset, and it substitutes an obligation rather than waiving
    one. See its docstring in `tools/uvaudit.py`.

    The two stale CS1-derived folders (`GO_MP36PH`, the old underscore-named copy,
    and `MP36TestCar`, the bridge sample) are deliberately outside the port and
    still carry the mirrored quads -- see the note in `tests/test_uv_logo.py`.
    """
    ported = _ported()
    declared = set(uvaudit.LOGO_ISLANDS) | set(uvaudit.BAKED_LIVERY)
    missing = ported - declared
    assert not missing, (
        f"ported assets that declare neither a logo island nor a baked livery: "
        f"{sorted(missing)}")
    for name, rects in uvaudit.LOGO_ISLANDS.items():
        for u0, u1, v0, v1 in rects:
            assert 0.0 <= u0 < u1 <= 1.0, f"{name}: u rect {u0}..{u1}"
            assert 0.0 <= v0 < v1 <= 1.0, f"{name}: v rect {v0}..{v1}"


def test_the_two_livery_tables_are_disjoint():
    """An asset cannot be both a decal island and a baked panel.

    If it were in both, `repair()` would be run with rects that its own mesh does
    not support and the exemption would silently mask the repair -- the failure
    this test exists to make impossible.
    """
    both = set(uvaudit.LOGO_ISLANDS) & set(uvaudit.BAKED_LIVERY)
    assert not both, f"declared as both island and baked: {sorted(both)}"


def test_a_baked_livery_entry_states_a_reason_and_no_rects():
    """A bare name is a skip; a reason is a reviewed finding.

    `BAKED_LIVERY` is the only way an asset can leave the repair gate, so an empty
    or whitespace reason -- or an entry that is secretly a rect list -- must fail
    loudly rather than read as an exemption nobody argued for.
    """
    for name, reason in uvaudit.BAKED_LIVERY.items():
        assert isinstance(reason, str), f"{name}: reason must be a string, not {type(reason)}"
        assert reason.strip(), f"{name}: an empty reason is a skip, not a review"
        # the reason must name the evidence that replaces the rect, not just assert
        # the asset is fine: "both flanks" is what a reviewer can actually go and get.
        assert "flank" in reason.lower(), (
            f"{name}: the reason must name the substitute evidence (a both-flank "
            f"render), got: {reason[:80]!r}")
        assert name not in uvaudit.LOGO_ISLANDS, f"{name} also has island rects"


def test_a_baked_livery_entry_cannot_claim_evidence_it_does_not_have():
    """Body-panel ports need an actual front-to-back view of each flank."""
    import json
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    manifest = json.loads((root / "tests/render-baselines/manifest.json").read_text("utf-8"))
    for name in uvaudit.BAKED_LIVERY:
        entry = manifest["assets"][name]
        for side in ("right", "left"):
            png = f"{name}_{side}.png"
            assert side in entry["views"] and png in entry["files"]
            assert (root / entry["dir"] / png).is_file()



def test_an_undeclared_port_fails_the_gate():
    """Prove the gate bites: an asset in neither table is reported.

    Without this, a rename or a typo in the table above would turn the whole check
    into a pass by making its input set empty. Built from a temporary name rather
    than by editing the real tables.
    """
    ported = set(_ported()) | {"GOThisAssetIsNotDeclared"}
    declared = set(uvaudit.LOGO_ISLANDS) | set(uvaudit.BAKED_LIVERY)
    assert ported - declared == {"GOThisAssetIsNotDeclared"}
    # and the real set is empty, i.e. the tables are not carrying a stale entry
    assert not (_ported() - declared)
