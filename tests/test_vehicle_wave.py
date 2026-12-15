"""Cross-check the six authored vehicles, reviewed LODs and cold-load receipts.

Nothing in here queries a running game. A saved receipt is dated evidence of
one boot, not proof the folder currently installed on this PC still matches.
"""
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

import atlasfix_enviro500
from fbxbin import FbxFile
import iterate
import logo_mirror
import preflight
import render
import vehicle_state

ROOT = Path(__file__).resolve().parents[1]
PORTS = ROOT / "ports"
PROJECT = ROOT / "ProjectFiles"
# Capacity is per vehicle, not per consist. LOD1 digests are the actual reviewed
# corners in docs/results/vehicle-lod1.jpg; don't hash the FBX export timestamp.
T1 = "8e3a1337acddacb679ed981f054c479dd0c1297b392ab46051d1d5ce3276c303"
ASSETS = {
    "TTCT1SubwayCar": ("SubwayCar01", 66, T1),
    "TTCT1Subway": ("SubwayEngine01", 66, T1),
    "TTCOrionVII": ("Bus03", 40, "28d59a346343d9e4f05f47e12b35843ae17956e073c8474cfedd6b872bcde570"),
    "GOMCID4505": ("Bus03", 50, "28cc906a1c8dfce77c1f1b4c5d2a2fffa4d9ec6e68ea521678e88df0bf7a8eba"),
    "TTCNovaLFS": ("Bus03", 120, "eff15399a9cf44db29d1ffe4edab3946233a5aad83b4ceebc1a4c7ddb2d1a8f6"),
    "GOEnviro500": ("Bus03", 110, "a76ac5c47e4e298f6e7b4f56749afb86e4e0292f02320cfd483616ab22c32d26"),
}


def readback(name):
    receipt = json.loads((PORTS / f"{name}.verify.json").read_text(encoding="utf-8"))
    assert receipt["subject"] == name and receipt["ok"] and not receipt["errors"]
    return receipt["facts"]


@pytest.mark.parametrize("name", ASSETS)
def test_deployed_roles_capacity_and_geometry(name):
    template, capacity, expected_corners = ASSETS[name]
    state = vehicle_state.load_state(name)
    assert state["template"] == template and state["preset"] == "ExistingPrefab"
    assert vehicle_state.preflight(state, name).ok
    facts = readback(name)
    assert facts["lodEntries"] == 1
    live = facts["live"]["derived"]
    pt = live["PublicTransportVehicleData"]
    assert pt["m_TransportType"] == ("Bus" if template == "Bus03" else "Subway")
    assert pt["m_PurposeMask"] == "TransportLine"
    assert pt["m_PassengerCapacity"] == capacity == state["fields"]["PublicTransport.m_PassengerCapacity"]
    family = "CarData" if template == "Bus03" else "TrainData"
    assert live[family + ".m_MaxSpeed"] == state["fields"]["m_MaxSpeed"] / 3.6
    assert live[family + ".m_EnergyType"] == state["fields"]["m_EnergyType"]

    for level, stem in [("LOD0", name), ("LOD1", name + "_LOD1")]:
        fbx = FbxFile.load(PROJECT / name / (stem + ".fbx"))
        assert [fbx.obj_name(m) for m in fbx.models("Mesh")] == [stem]
        geom, = fbx.geometries()
        used = {i if i >= 0 else ~i for i in geom.first("PolygonVertexIndex").props[0]}
        assert used == set(range(len(fbx.vertices()))), "remove loose vertices before import"
        roles = facts["bones"][level]
        assert set(roles) == set(state["boneRoles"]) == set(fbx.bones())
        for bone, count, rigid in fbx.skin_clusters():
            assert count and rigid
            assert (roles[bone] == 0) == (state["boneRoles"][bone] == "None")
        corners = fbx.corner_arrays()
        assert 3 * len(corners["tris"]) == facts["geometry"][level]["m_IndexCount"]
        if level == "LOD1":
            digest = hashlib.sha256()
            for component in ("verts", "uvs", "normals"):
                digest.update(np.asarray(corners[component], dtype="<f4").tobytes())
            assert digest.hexdigest() == expected_corners, "rerender --lod 1 and review the change"


def test_offline_verify_does_not_overwrite_the_live_receipt(tmp_path, monkeypatch):
    name = "GOEnviro500"
    monkeypatch.setattr(vehicle_state, "REPO", str(tmp_path))
    ports = tmp_path / "ports"
    ports.mkdir()
    monkeypatch.setattr(vehicle_state, "PORTS", str(ports))
    state = f"{name}.state.json"
    (ports / state).write_bytes((PORTS / state).read_bytes())
    live = ports / f"{name}.verify.json"
    live.write_bytes(b"saved live receipt")
    monkeypatch.setattr(vehicle_state, "verify_deployed", lambda *args: vehicle_state.Report(name))
    assert vehicle_state.main(["verify", "--name", name, "--imported", str(tmp_path)]) == 0
    assert (tmp_path / "out" / "vehicle-state" / live.name).is_file()
    assert live.read_bytes() == b"saved live receipt"


def test_t1_five_real_trailers_not_an_extra_engine():
    head = readback("TTCT1Subway")
    trailer = readback("TTCT1SubwayCar")["live"]["entity"]
    assert not head["fields"]["m_AddReversedEndCarriage"]
    rows = head["live"]["ecs"]
    assert [row["m_Direction"] for row in rows] == ["Reversed", "Default"] * 2 + ["Reversed"]
    assert all(row["m_Prefab"]["Index"] == trailer and row["m_Count"] == {"x": 1, "y": 1}
               for row in rows)


def test_enviro_panels_use_different_axes_and_do_not_move_the_doors():
    yy, xx = np.indices((1024, 1024))
    plane = xx + 1024 * yy
    source = plane.copy()
    atlasfix_enviro500.repair(plane)
    assert np.array_equal(plane[185:242, 74:184], source[185:242, 74:184][:, ::-1])
    assert np.array_equal(plane[819:919, 43:90], source[819:919, 43:90][::-1])
    assert np.array_equal(plane[:510, 310:410], source[:510, 310:410])
    atlasfix_enviro500.repair(plane)
    assert np.array_equal(plane, source)


def test_preflight_detects_bad_node_name_and_loose_point(monkeypatch):
    # Recreate the Group_032 failure without importing a broken bus. A loose
    # point at an existing corner changes neither silhouette nor bounds.
    root = PROJECT / "TTCOrionVII"
    main = FbxFile.load(root / "TTCOrionVII.fbx")
    load = FbxFile.load
    verts = main.geometries()[0].first("Vertices")
    verts.props[0] = list(verts.props[0]) + list(verts.props[0][:3])
    monkeypatch.setattr(main, "obj_name", lambda model: "Group_032")
    monkeypatch.setattr(FbxFile, "load", staticmethod(
        lambda path: main if Path(path).stem == root.name else load(path)))
    report = preflight.check(str(root))
    assert any(f["code"] == "rig.mesh_name" for f in report.errors)
    assert any(f["code"] == "mesh.unused_vertices" for f in report.warnings)


def test_missing_lod_never_renders_the_main_mesh(tmp_path):
    with pytest.raises(RuntimeError, match="missing TTCNovaLFS_LOD2"):
        render.render(str(PROJECT / "TTCNovaLFS"), str(tmp_path), lod=2)


@pytest.mark.parametrize("views,error", [(["right"], "incomplete"), (["left", "left"], "incomplete"),
                                        (["right", "left"], "stale")])
def test_partial_blender_run_cannot_reuse_previous_pngs(tmp_path, monkeypatch, views, error):
    asset = "TTCNovaLFS_LOD1"
    lines = []
    for view in views:
        old = tmp_path / f"{asset}_{view}.png"
        old.write_bytes(b"old data")
        lines.append("VIEW " + json.dumps(dict(name=view, file=str(old), mesh=asset + ".fbx")))
    result = SimpleNamespace(returncode=0, stdout="\n".join(lines))
    monkeypatch.setattr(render.subprocess, "run", lambda *a, **kw: result)
    with pytest.raises(RuntimeError, match=error):
        render.render(str(PROJECT / "TTCNovaLFS"), str(tmp_path), "right,left", blender="stub", lod=1)


@pytest.mark.parametrize("problem", ["prefabcheck", "emblem", "uncertain"])
def test_required_check_must_actually_run(monkeypatch, problem):
    def unreadable(*args, **kwargs):
        raise OSError("unreadable test fixture")

    ok = SimpleNamespace(ok=True, errors=[], warnings=[], as_dict=lambda: {})
    monkeypatch.setattr(iterate.prefabcheck, "check",
                        unreadable if problem == "prefabcheck" else lambda *a, **k: ok)
    monkeypatch.setattr(logo_mirror, "classify_asset", unreadable if problem == "emblem" else
                        lambda *a: dict(verdict="uncertain", structural=dict(verdict="uncertain")))
    result = iterate.iterate(str(PROJECT / "GOMP36PH"), require_deployed=True, do_render=False)
    assert not result["ok"]
    assert result["stages"]["prefabcheck" if problem == "prefabcheck" else "emblem"]["ok"] is False
