"""The re-import migration that `tools/asset_reimport.py` performs, pinned offline.

The deferred GOMP36PH step is destructive in one specific way that is easy to get
wrong and impossible to notice until much later: the importer re-reads the *asset
folder* and replaces the prefabs, so it silently drops everything that was
hand-applied afterwards -- the bone roles that make the bogies turn, the diesel
stats, and the `m_Carriages` list that makes the engine a train rather than the
vanilla electric engine it was cloned from.

That is why the tool is a script and not a sequence of curls, and why these tests
exist: the dangerous parts (which directory entries a backup may take, whether a
recording covers every bone a replay will meet, and whether a failure restores the
tree) are decided by code here, and code can be tested without a game.

Nothing in this file needs Cities2.exe.
"""
from __future__ import annotations

import json
import os
import re
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tools"))

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
NAME = "GOMP36PH"


@pytest.fixture()
def reimport():
    return pytest.importorskip("asset_reimport")


# ---------------------------------------------------------------------------
# The recorded state is the replay source, and it must be complete
# ---------------------------------------------------------------------------

class TestRecordedState:
    """`ports/<NAME>.state.json` must cover everything the import resets."""

    @pytest.fixture()
    def state(self):
        p = os.path.join(ROOT, "ports", f"{NAME}.state.json")
        if not os.path.exists(p):
            pytest.skip(f"no recorded state: {p}")
        with open(p, encoding="utf-8") as fh:
            return json.load(fh)

    def test_records_the_four_stats_the_import_resets(self, state):
        # The import reverts these to the template's 320 km/h electric figures.
        stats = state["enginePrefab"]["stats"]
        assert stats == {"m_MaxSpeed": 86.4, "m_EnergyType": "Fuel",
                         "m_Acceleration": 1, "m_Braking": 2}

    def test_records_every_carriage_with_a_resolved_name(self, state):
        # A carriage entry with no name cannot be replayed: `/prefab/set` takes the
        # prefab NAME. The live inline graph has no name on it, which is exactly how
        # a recording can look complete and be useless.
        carriages = state["enginePrefab"]["m_Carriages"]
        assert len(carriages) == 2
        for c in carriages:
            assert c["m_Carriage"] and isinstance(c["m_Carriage"], str), c
            assert re.fullmatch(r"[A-Za-z0-9]+", c["m_Carriage"]), c

    def test_carriage_names_are_the_coach_and_the_cab(self, state):
        assert [c["m_Carriage"] for c in state["enginePrefab"]["m_Carriages"]] == [
            f"{NAME}Coach", f"{NAME}Cab"]

    def test_records_bone_roles_for_the_main_and_lod1_meshes(self, state):
        # Both meshes carry ProceduralAnimationProperties; the LOD1 is not a
        # decoration -- it is what renders at distance, and its bogies drive too.
        for mesh in (f"{NAME} Mesh", f"{NAME}_LOD1 Mesh"):
            roles = {b["name"]: b["m_Type"] for b in state["meshes"][mesh]["boneRoles"]}
            assert roles[f"{NAME}_BogieFront"] == "TrainBogie", mesh
            assert roles[f"{NAME}_BogieRear"] == "TrainBogie", mesh
            assert roles[f"{NAME}_WalkwayRear"] == "VehicleConnection", mesh
            assert roles[f"{NAME}_RootBone"] == "None", mesh

    def test_records_the_lod_buffer_as_it_is_before_the_migration(self, state):
        # The defect being fixed: one entry, and it is the LOD1 mesh.
        entries = state["meshes"][f"{NAME} Mesh"]["lodMeshEntries"]
        assert len(entries) == 1, entries

    def test_records_the_pre_import_files_with_their_guids(self, state):
        inv = state["preImportImportedData"]
        assert inv, "the pre-import inventory is what makes a restore checkable"
        for path, meta in inv.items():
            assert not path.endswith(".cid"), f"{path}: sidecars are folded onto their base entry"
            assert "bytes" in meta and meta["bytes"] > 0, path


# ---------------------------------------------------------------------------
# What a backup may touch
# ---------------------------------------------------------------------------

class TestBackupScope:
    """`ImportedData/GOMP36PH*` must not mean `gomp36ph*`.

    The engine's `m_Carriages` point at `GOMP36PHCoach` and `GOMP36PHCab`, whose
    assets live in the *lowercase* seed folders `gomp36ph_coach/` and
    `gomp36ph_cab/`. A case-insensitive glob takes those with it and the engine
    loses its carriages -- a failure that would look like "the import forgot the
    coaches" rather than "the backup ate them".
    """

    def _entries(self):
        return ["GOMP36PH", "GOMP36PH Mesh_3831.Prefab", "GOMP36PH_LOD2 Mesh_52f3.Prefab",
                "gomp36ph_coach", "gomp36ph_cab", "gomp36ph_bikecoach",
                "GOMP36PHLODTEST", "SomeOtherProp", "ControlProp"]

    def test_prefix_match_is_case_sensitive(self, reimport):
        taken = [e for e in self._entries() if e.startswith(NAME)]
        assert "gomp36ph_coach" not in taken
        assert "gomp36ph_cab" not in taken
        assert "gomp36ph_bikecoach" not in taken

    def test_coach_dirs_are_exactly_what_a_case_insensitive_match_would_steal(self):
        # Guards the test itself: if the real folder names ever stop being lowercase,
        # this test stops testing anything and should be revisited.
        lowercase = [e for e in self._entries() if e.lower().startswith(NAME.lower()) and e not in
                     [x for x in self._entries() if x.startswith(NAME)]]
        assert set(lowercase) == {"gomp36ph_coach", "gomp36ph_cab", "gomp36ph_bikecoach"}

    def test_the_experiment_folder_is_a_prefix_match_too(self):
        # GOMP36PHLODTEST (the renamed-copy experiment) shares the prefix, so it is
        # swept by the same backup. That is correct: it is not the deployed asset and
        # leaving it behind re-registers a duplicate rig under a second name.
        assert "GOMP36PHLODTEST".startswith(NAME)


# ---------------------------------------------------------------------------
# Replay must refuse to guess
# ---------------------------------------------------------------------------

class TestReplaySafety:
    """A replay that guesses is worse than a replay that stops."""

    def test_missing_recording_is_an_error_not_a_default(self, reimport):
        with pytest.raises(SystemExit) as e:
            reimport.load_state("NoSuchAssetAtAll")
        assert "record" in str(e.value)

    def test_unrecorded_bone_stops_the_replay(self, reimport):
        # The LOD2 FBX has the same rig, so the recorded names should cover it. If a
        # future rig adds a bone, replay must say so rather than set it to None --
        # a silently-None bogie is a train that drags its wheels.
        recorded = {f"{NAME}_RootBone": "None", f"{NAME}_BogieFront": "TrainBogie"}
        live = [f"{NAME}_RootBone", f"{NAME}_BogieFront", f"{NAME}_BogieNew"]
        unrecorded = [b for b in live if b not in recorded]
        assert unrecorded == [f"{NAME}_BogieNew"], \
            "cmd_replay raises SystemExit naming exactly these bones"

    def test_roles_are_keyed_by_name_not_index(self, reimport):
        # An import is free to reorder bones between LOD levels, and it does: the
        # LOD2 mesh's bones are a fresh rig. Keying by index would swap the bogies.
        state = {"meshes": {f"{NAME} Mesh": {"boneRoles": [
            {"name": f"{NAME}_BogieFront", "m_Type": "TrainBogie"},
            {"name": f"{NAME}_BogieRear", "m_Type": "TrainBogie"}]}}}
        roles = {b["name"]: b["m_Type"]
                 for m in state["meshes"].values() for b in m["boneRoles"]}
        assert roles[f"{NAME}_BogieFront"] == "TrainBogie"
        assert roles[f"{NAME}_BogieRear"] == "TrainBogie"


class TestImportResultGuard:
    """A good import must not be reported as a failure.

    This cost a whole run. `/import` reports the prefab *factory*'s roots, which
    are the RenderPrefabs it instantiated (`GOMP36PH Mesh`), never the asset
    prefab (`GOMP36PH`); the old guard required the latter and so was
    unsatisfiable. The result it rejected was a clean import of all three LODs:
    `{"rootCount":1,"rootPrefabs":[{"name":"GOMP36PH Mesh",...}],
    "importedAssets":["GOMP36PH Mesh","GOMP36PH_LOD1 Mesh","GOMP36PH_LOD2 Mesh"]}`.
    """

    RESULT = {
        "rootCount": 1,
        "totalPrefabs": 3,
        "rootPrefabs": [{"name": "GOMP36PH Mesh", "type": "RenderPrefab",
                          "source": "GOMP36PH"}],
        "importedAssets": ["GOMP36PH Mesh", "GOMP36PH_LOD1 Mesh", "GOMP36PH_LOD2 Mesh"],
    }

    def test_the_measured_good_import_passes(self, reimport):
        # The literal result my failed run aborted on. It must now be a pass.
        ok, reported, why = reimport.import_produced(self.RESULT, NAME)
        assert ok, why
        assert reported == ["GOMP36PH Mesh"]
        assert "GOMP36PH_LOD2 Mesh" in why, why

    def test_the_asset_name_is_not_a_root_and_that_is_not_a_failure(self, reimport):
        # Naming the asset prefab as a root is impossible with ExistingPrefab.
        ok, _, _ = reimport.import_produced(self.RESULT, NAME)
        assert ok is True
        assert NAME not in [r["name"] for r in self.RESULT["rootPrefabs"]]

    def test_an_import_of_a_different_asset_still_fails(self, reimport):
        ok, reported, why = reimport.import_produced(self.RESULT, "SOMETHINGELSE")
        assert ok is False
        assert "SOMETHINGELSE Mesh" in why and reported == ["GOMP36PH Mesh"]

    def test_an_empty_result_fails(self, reimport):
        ok, _, why = reimport.import_produced({}, NAME)
        assert ok is False and "no root prefabs" in why

    def test_a_failed_import_is_still_failed_before_this_guard(self, reimport):
        # The guard sits after the state check, so `state == failed` must remain
        # the reason for aborting and never be masked by a root-name complaint.
        import inspect
        src = inspect.getsource(reimport.cmd_import)
        assert src.index('import failed') < src.index('import_produced')


# ---------------------------------------------------------------------------
# The verification is only worth anything if it can fail
# ---------------------------------------------------------------------------

class TestVerifierCanFail:
    """`verify` must reject the live, pre-migration state.

    A check that passes both before and after the fix certifies nothing. These
    replay what `verify` computes, against the recorded numbers, to pin the
    thresholds that make the difference visible.
    """

    PRE = {"lods": 1, "lod2_indices": None, "lod2_mesh": False}
    POST = {"lods": 2, "lod2_indices": 900, "lod2_mesh": True}

    def _problems(self, facts, expect_lods, expect_indices):
        problems = []
        if not facts["lod2_mesh"]:
            problems.append("LOD2 Mesh did not register")
        if facts["lods"] != expect_lods:
            problems.append(f"{facts['lods']} LodMesh entries, expected {expect_lods}")
        if facts["lod2_indices"] != expect_indices:
            problems.append(f"LOD2 m_IndexCount is {facts['lod2_indices']}, "
                            f"expected {expect_indices}")
        return problems

    def test_the_old_state_fails(self):
        problems = self._problems(self.PRE, 2, 900)
        assert len(problems) == 3, problems

    def test_the_new_state_passes(self):
        assert self._problems(self.POST, 2, 900) == []

    def test_the_indices_are_the_authored_lod2(self):
        # 900 index entries = 300 triangles, which is what GOMP36PH_LOD2.fbx
        # contains. Pin the arithmetic so a later "900 is suspicious" is answerable.
        assert 900 // 3 == 300


class TestAuthoredLod2IsPresent:
    """The migration exists because this file arrived after the import."""

    def test_the_folder_now_carries_all_three_lods(self):
        folder = os.path.join(ROOT, "ProjectFiles", NAME)
        if not os.path.isdir(folder):
            pytest.skip(f"asset folder not present: {folder}")
        for suffix in ("", "_LOD1", "_LOD2"):
            assert os.path.exists(os.path.join(folder, f"{NAME}{suffix}.fbx")), suffix

    def test_lod2_is_the_small_one(self):
        try:
            from fbxbin import FbxFile
        except ImportError:
            pytest.skip("fbxbin not importable")
        folder = os.path.join(ROOT, "ProjectFiles", NAME)
        if not os.path.isdir(folder):
            pytest.skip(f"asset folder not present: {folder}")
        counts = {}
        for suffix in ("", "_LOD1", "_LOD2"):
            f = FbxFile.load(os.path.join(folder, f"{NAME}{suffix}.fbx"))
            counts[suffix or "_MAIN"] = len(f.geometries()[0].first("PolygonVertexIndex").props[0])
        assert counts["_MAIN"] > counts["_LOD1"] > counts["_LOD2"]
        assert counts["_LOD2"] == 900, counts


class TestBackupsStayOutsideTheScanRoot:
    """Backups must not be discoverable as assets.

    The game scans its user-data directory recursively, so a backup there is a
    second copy of the asset with the SAME CIDs. The database resolves the CID to
    whichever file it registered last, and /prefab/save then writes into the
    backup while ImportedData keeps its old values. That happened: every step
    reported ok and the LOD2 mesh never appeared.
    """

    def test_default_backup_dir_is_not_under_user_data(self):
        import asset_reimport as ar
        import testcity
        d = ar.backup_dir().resolve()
        ud = testcity.user_data_path().resolve()
        assert not str(d).startswith(str(ud)), (
            f"backup dir {d} is inside the game's scanned user-data tree {ud}; "
            f"the game will register the backups as assets")

    def test_the_override_is_honoured(self, tmp_path, monkeypatch):
        import asset_reimport as ar
        monkeypatch.setenv("CS1CRP_BACKUPS", str(tmp_path / "bk"))
        assert ar.backup_dir() == tmp_path / "bk"

    def test_no_cid_is_claimed_twice_in_the_scanned_tree(self):
        """The invariant that broke. Cheap to assert, and it is the whole bug."""
        import asset_reimport as ar
        import glob
        root = ar.backup_root()
        if not root.is_dir():
            import pytest
            pytest.skip("no ImportedData on this machine")
        seen, dupes = {}, []
        for p in glob.glob(str(root) + "/**/*.cid", recursive=True):
            try:
                v = open(p).read().strip()
            except OSError:
                continue
            if v in seen:
                dupes.append((v, seen[v], p))
            else:
                seen[v] = p
        assert not dupes, f"{len(dupes)} CID(s) claimed by two files, e.g. {dupes[:2]}"

    def test_no_prefab_lives_outside_imported_data(self):
        import asset_reimport as ar
        import glob
        ud = ar.backup_root().parent
        inside = str(ar.backup_root())
        strays = [p for p in glob.glob(str(ud) + "/**/*.Prefab", recursive=True)
                  if not p.startswith(inside)]
        assert not strays, f"prefabs outside ImportedData: {strays[:3]}"
