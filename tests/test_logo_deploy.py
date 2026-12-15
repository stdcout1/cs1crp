"""`tools/logo_deploy.py`: exact-name ownership, and a restore that survives a kill.

Why this file exists
--------------------
Re-importing one member of the GO family destroys hand-applied prefab work (bone
roles, engine stats, the `m_Carriages` list). The engine's `asset_reimport.py`
already protects that by backing the deployment up before importing. It cannot be
used for the coaches, and the reason is a trap worth a test of its own:

`GOMP36PH` is a **prefix** of `GOMP36PHCoach`, `GOMP36PHCab` and
`GOMP36PHBikeCoach`. A `startswith` sweep on the engine's name therefore steals
the members' deployments. The engine's own `m_Carriages` point straight at those
prefab identities (verified live: the engine prefab's `m_Carriage`
`$fstrref:"CID:e7f302ba4329039870e9562ab77926c7"` IS
`gomp36ph_coach/GOMP36PHCoach/GOMP36PHCoach_02cb762f….Prefab.cid`), so the damage
presents as "the import forgot the carriages" rather than "the backup ate them".

This file pins, offline and on synthetic trees:

  * ownership is decided by exact name plus a separator -- never `startswith`;
  * a directory holding a foreign file is refused, not moved;
  * the import seed is read back from the deployment, never derived;
  * the journal is on disk *before* the first move, so a kill mid-backup leaves
    a restorable record;
  * `restore` is idempotent, puts everything back, and deletes nothing;
  * `plan` mutates nothing, so it is the artifact a reviewer approves.

Nothing here needs Cities2.exe or the real `ImportedData` directory.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tools"))


@pytest.fixture()
def deploy():
    return pytest.importorskip("logo_deploy")


# ---------------------------------------------------------------------------
# Hermetic process checks
#
# `game_running()` shells out to the Windows process table. A test that calls it
# for real has two failure modes and both are bad: it fails when the operator
# happens to have the game open (which is most of the time in this repo), and it
# silently passes for the wrong reason when the machine is idle. So the default
# for every test in this file is "provably stopped", and a test that cares about
# the refusal overrides it explicitly. The real implementation is exercised
# directly by TestGameRunningParsesTheProcessTable, which mocks the subprocess.


@pytest.fixture(autouse=True)
def stopped_game(monkeypatch):
    deploy = pytest.importorskip("logo_deploy")
    # Keep the real implementation reachable: TestGameRunningParsesTheProcessTable
    # asserts on it, and an autouse stub that hides it would leave the fail-closed
    # precondition untested.
    if not hasattr(deploy, "_real_game_running"):
        deploy._real_game_running = deploy.game_running
    monkeypatch.setattr(deploy, "game_running", lambda: (False, ""))


@pytest.fixture()
def real_game_running(deploy, monkeypatch):
    """Undo the autouse stub for one test, so the real process check runs."""
    monkeypatch.setattr(deploy, "game_running", deploy._real_game_running)
    return deploy._real_game_running


# ---------------------------------------------------------------------------
# A synthetic ImportedData tree, in both deployment shapes


@pytest.fixture()
def tree(deploy, tmp_path, monkeypatch):
    """ImportedData for the whole family, in both on-disk shapes.

    Engine: flat -- `ImportedData/GOMP36PH/` (prefabs) plus loose
            `ImportedData/GOMP36PH_<hash>.Geometry` files.
    Coach:  seeded -- `ImportedData/gomp36ph_coach/` holding the loose data AND
            a `GOMP36PHCoach/` subdirectory of prefabs.
    """
    root = tmp_path / "ImportedData"
    (root / "GOMP36PH").mkdir(parents=True)
    for f in ("GOMP36PH Mesh_aaa.Prefab", "GOMP36PH_bbb.Prefab"):
        (root / "GOMP36PH" / f).write_text("{}")
    for f in ("GOMP36PH_111.Geometry", "GOMP36PH_111.Geometry.cid",
              "GOMP36PH_222.Texture", "GOMP36PH_222.Texture.cid"):
        (root / f).write_text("x")

    for seed, name in (("gomp36ph_coach", "GOMP36PHCoach"),
                       ("gomp36ph_cab", "GOMP36PHCab"),
                       ("gomp36ph_bikecoach", "GOMP36PHBikeCoach")):
        d = root / seed
        (d / name).mkdir(parents=True)
        (d / name / f"{name} Mesh_ccc.Prefab").write_text("{}")
        (d / f"{name}_333.Geometry").write_text("x")
        (d / f"{name}_444.Texture").write_text("x")

    monkeypatch.setenv("CS1CRP_IMPORTED", str(root))
    monkeypatch.setenv("CS1CRP_BACKUPS", str(tmp_path / "backups"))
    return root


# ---------------------------------------------------------------------------
# Exact-name ownership


class TestGameRunningParsesTheProcessTable:
    """The one place the real `game_running()` runs, with the process table mocked.

    Everything else is autouse-stopped, so this is what keeps the fail-closed
    precondition from being a stub that always says "stopped".
    """

    def test_a_live_process_is_reported_as_running(self, real_game_running, monkeypatch):
        import testcity
        monkeypatch.setattr(testcity, "status", lambda: {"process": True})
        assert real_game_running() == (True, "")

    def test_no_process_is_reported_as_stopped(self, real_game_running, monkeypatch):
        import testcity
        monkeypatch.setattr(testcity, "status", lambda: {"process": False})
        assert real_game_running() == (False, "")

    def test_a_failed_status_is_not_silently_stopped(self, real_game_running,
                                                    monkeypatch):
        # "(False, <note>)" is still a refusal -- `require_game_stopped` treats a
        # note as "cannot prove", so this must not become a clean False/"".
        import testcity

        def boom():
            raise RuntimeError("no process table")
        monkeypatch.setattr(testcity, "status", boom)
        live, note = real_game_running()
        assert live is False and "no process table" in note

    def test_a_status_without_the_key_is_treated_as_stopped(self, real_game_running,
                                                          monkeypatch):
        # `status()` returning a partial dict is a reporting shape, not evidence.
        # Asserted so the behaviour is a decision rather than an accident: the
        # dict has no "process" key, so nothing claims the game is up.
        import testcity
        monkeypatch.setattr(testcity, "status", lambda: {})
        assert real_game_running() == (False, "")


class TestExactNameOwnership:
    def test_the_engine_plan_does_not_take_any_coach(self, deploy, tree):
        # THE trap. A prefix sweep would take all three members here.
        owner = deploy.resolve_owner("GOMP36PH", tree)
        taken = {e["path"] for e in owner["entries"]}
        for member, seed in (("GOMP36PHCoach", "gomp36ph_coach"),
                             ("GOMP36PHCab", "gomp36ph_cab"),
                             ("GOMP36PHBikeCoach", "gomp36ph_bikecoach")):
            assert seed not in taken, f"the engine sweep would take {member}"
            assert member not in taken

    def test_the_engine_plan_takes_its_own_dir_and_loose_files(self, deploy, tree):
        owner = deploy.resolve_owner("GOMP36PH", tree)
        taken = {e["path"] for e in owner["entries"]}
        assert "GOMP36PH" in taken
        assert "GOMP36PH_111.Geometry" in taken
        assert "GOMP36PH_222.Texture.cid" in taken

    @pytest.mark.parametrize("name,seed", [
        ("GOMP36PHCoach", "gomp36ph_coach"),
        ("GOMP36PHCab", "gomp36ph_cab"),
        ("GOMP36PHBikeCoach", "gomp36ph_bikecoach"),
    ])
    def test_a_coach_plan_takes_only_its_own_seed(self, deploy, tree, name, seed):
        owner = deploy.resolve_owner(name, tree)
        assert [e["path"] for e in owner["entries"]] == [seed], (
            "a coach plan must take exactly its own seed directory and nothing else")

    def test_a_longer_name_is_not_owned_by_its_prefix(self, deploy):
        # The pure predicate, tested directly: same rule, no filesystem needed.
        assert deploy._belongs("GOMP36PH_111.Geometry", "GOMP36PH")
        assert deploy._belongs("GOMP36PH Mesh_x.Prefab", "GOMP36PH")
        assert deploy._belongs("GOMP36PH_111.Geometry.cid", "GOMP36PH")
        assert not deploy._belongs("GOMP36PHCoach_333.Geometry", "GOMP36PH")
        assert not deploy._belongs("GOMP36PHCoach", "GOMP36PH")
        assert not deploy._belongs("GOMP36PHX_111.Geometry", "GOMP36PH")
        assert not deploy._belongs("GOMP36PH", "GOMP36PH")

    def test_a_shared_directory_is_refused_rather_than_moved(self, deploy, tree):
        # If a seed directory holds a file that is not provably the member's, the
        # tool must stop: moving it could take another asset's data with it.
        (tree / "gomp36ph_coach" / "GOMP36PHCab_999.Geometry").write_text("x")
        with pytest.raises(deploy.OwnershipError) as ei:
            deploy.resolve_owner("GOMP36PHCoach", tree)
        assert "GOMP36PHCab_999.Geometry" in str(ei.value)

    def test_a_missing_root_is_an_ownership_error_not_a_silent_empty(self, deploy, tmp_path):
        with pytest.raises(deploy.OwnershipError):
            deploy.resolve_owner("GOMP36PHCoach", tmp_path / "nope")


# ---------------------------------------------------------------------------
# The seed is read back, never derived


class TestSeedReadBack:
    def test_a_seeded_member_reports_its_seed(self, deploy, tree):
        assert deploy.seed_of(deploy.resolve_owner("GOMP36PHCoach", tree)) == "gomp36ph_coach"

    def test_a_flat_member_reports_no_seed(self, deploy, tree):
        # The engine is deployed flat, so passing a seed for it would fork it.
        assert deploy.seed_of(deploy.resolve_owner("GOMP36PH", tree)) is None

    def test_identity_notes_name_the_prefix_risk(self, deploy, tree):
        notes = " ".join(deploy.identity_check("GOMP36PH",
                                               deploy.resolve_owner("GOMP36PH", tree)))
        assert "prefix" in notes.lower()
        assert "GOMP36PHCoach" in notes

    def test_plan_carries_the_seed_it_would_reuse(self, deploy, tree):
        p = deploy.plan("GOMP36PHCoach")
        assert p["seed"] == "gomp36ph_coach"


# ---------------------------------------------------------------------------
# plan is the reviewable artifact, so it must not mutate anything


class TestPlanIsPure:
    def test_plan_writes_nothing(self, deploy, tree, tmp_path):
        before = sorted(str(p.relative_to(tmp_path)) for p in tmp_path.rglob("*"))
        deploy.plan("GOMP36PHCoach")
        after = sorted(str(p.relative_to(tmp_path)) for p in tmp_path.rglob("*"))
        assert before == after

    def test_plan_lists_the_moves_it_would_make(self, deploy, tree):
        p = deploy.plan("GOMP36PHCoach")
        assert len(p["moves"]) == 1
        m = p["moves"][0]
        assert m["kind"] == "dir"
        assert m["fileCount"] == 3            # 1 prefab + Geometry + Texture
        assert p["ownedFileCount"] == 3

    def test_plan_names_the_untouched_members(self, deploy, tree):
        # A reviewer needs to see, in the artifact, what is NOT being touched.
        p = deploy.plan("GOMP36PH")
        assert set(p["untouched"]) == {"GOMP36PHCoach", "GOMP36PHCab", "GOMP36PHBikeCoach"}


# ---------------------------------------------------------------------------
# Restorable, including mid-run


class TestBackupAndRestore:
    def test_backup_moves_only_the_named_member(self, deploy, tree):
        deploy.main(["backup", "--name", "GOMP36PHCoach", "--yes"])
        assert not (tree / "gomp36ph_coach").exists()
        # ... and the other members, including the prefix-related engine, survive.
        assert (tree / "GOMP36PH").is_dir()
        assert (tree / "gomp36ph_cab").is_dir()
        assert (tree / "gomp36ph_bikecoach").is_dir()

    def test_backup_writes_the_journal_before_the_first_move(self, deploy, tree, tmp_path,
                                                             monkeypatch):
        # Simulate a kill: fail on the FIRST move and assert the journal already
        # existed with the pending move recorded, so restore can finish the job.
        import shutil as sh
        real_move = sh.move

        def die_on_first(src, dst, *a, **k):
            raise KeyboardInterrupt("power loss")
        monkeypatch.setattr(deploy.shutil, "move", die_on_first)
        with pytest.raises(KeyboardInterrupt):
            deploy.main(["backup", "--name", "GOMP36PHCoach", "--yes"])
        monkeypatch.setattr(deploy.shutil, "move", real_move)
        j = json.loads(deploy.journal_path("GOMP36PHCoach").read_text())
        assert j["asset"] == "GOMP36PHCoach"
        assert j["state"] == "moving"
        assert len(j["moves"]) == 1            # the move it was about to make

    def test_restore_after_a_mid_run_kill(self, deploy, tree, monkeypatch, tmp_path):
        # The engine is the multi-entry member (a directory plus 4 loose files),
        # so this is the shape in which a kill can land *between* moves. The coach
        # seeds are one move each, which is why they cannot exercise this.
        before = {str(p.relative_to(tree)): p.read_text()
                  for p in tree.rglob("*") if p.is_file()}
        assert len(deploy.plan("GOMP36PH")["moves"]) > 1
        real_move = deploy.shutil.move
        calls = {"n": 0}

        def die_after_one(src, dst, *a, **k):
            calls["n"] += 1
            if calls["n"] > 1:
                raise KeyboardInterrupt("power loss")
            return real_move(src, dst)
        monkeypatch.setattr(deploy.shutil, "move", die_after_one)
        with pytest.raises(KeyboardInterrupt):
            deploy.main(["backup", "--name", "GOMP36PH", "--yes"])
        monkeypatch.setattr(deploy.shutil, "move", real_move)
        # Mid-run: some entries are in the backup, some are still live.
        j = json.loads(deploy.journal_path("GOMP36PH").read_text())
        assert j["state"] == "moving" and len(j["done"]) == 1
        deploy.main(["restore", "--name", "GOMP36PH", "--yes"])
        after = {str(p.relative_to(tree)): p.read_text()
                 for p in tree.rglob("*") if p.is_file()}
        assert after == before, "a kill mid-backup left the tree incomplete"

    def test_restore_round_trips_the_whole_tree(self, deploy, tree):
        before = {str(p.relative_to(tree)): p.read_text()
                  for p in tree.rglob("*") if p.is_file()}
        deploy.main(["backup", "--name", "GOMP36PHCoach", "--yes"])
        deploy.main(["restore", "--name", "GOMP36PHCoach", "--yes"])
        after = {str(p.relative_to(tree)): p.read_text()
                 for p in tree.rglob("*") if p.is_file()}
        assert after == before

    def test_restore_is_idempotent(self, deploy, tree, tmp_path):
        # Running it twice must not lose or duplicate anything -- this is the
        # property that makes it safe to re-run after an ambiguous crash.
        deploy.main(["backup", "--name", "GOMP36PHCoach", "--yes"])
        deploy.main(["restore", "--name", "GOMP36PHCoach", "--yes"])
        once = sorted(str(p.relative_to(tmp_path)) for p in tmp_path.rglob("*"))
        deploy.main(["restore", "--name", "GOMP36PHCoach", "--yes"])
        twice = sorted(str(p.relative_to(tmp_path)) for p in tmp_path.rglob("*"))
        assert once == twice

    def test_restore_does_not_delete_a_superseded_live_file(self, deploy, tree, tmp_path):
        # `restore` must be safe when the game has already re-imported something.
        # A live file the backup also holds is moved ASIDE, never removed.
        deploy.main(["backup", "--name", "GOMP36PHCoach", "--yes"])
        live = tree / "gomp36ph_coach" / "GOMP36PHCoach_333.Geometry"
        live.parent.mkdir(parents=True, exist_ok=True)   # the game re-created the seed
        live.write_text("NEW IMPORT")                 # simulated re-import output
        deploy.main(["restore", "--name", "GOMP36PHCoach", "--yes"])
        assert live.read_text() == "x"                 # the backup is back
        # The whole seed directory was superseded, so the live file now sits
        # nested inside it -- and still exists, with its content intact.
        aside = [p for p in (tmp_path / "backups").glob("GOMP36PHCoach-*-superseded/**/*")
                 if p.is_file()]
        assert aside, "the superseded tree was discarded instead of moved aside"
        assert any(p.read_text() == "NEW IMPORT" for p in aside), (
            "the superseded live file must survive as evidence, never be deleted")

    def test_restore_without_a_journal_says_so(self, deploy, tree):
        with pytest.raises(SystemExit) as ei:
            deploy.main(["restore", "--name", "GOMP36PHCoach", "--yes"])
        assert "no journal" in str(ei.value)

    def test_no_action_without_yes(self, deploy, tree):
        # Every mutation is gated; a bare invocation is a dry run.
        deploy.main(["backup", "--name", "GOMP36PHCoach"])
        assert (tree / "gomp36ph_coach").is_dir()


# ---------------------------------------------------------------------------
# A plan for a member with nothing on disk is refused, not attempted


def test_plan_refuses_a_member_with_no_deployment(deploy, tmp_path, monkeypatch):
    empty = tmp_path / "ImportedData"
    empty.mkdir()
    monkeypatch.setenv("CS1CRP_IMPORTED", str(empty))
    monkeypatch.setenv("CS1CRP_BACKUPS", str(tmp_path / "backups"))
    assert deploy.main(["plan", "--name", "GOMP36PHCoach"]) == 1


# ---------------------------------------------------------------------------
# The live linkage that makes the whole cache-worth-it


LIVE = os.path.join(os.environ.get("LOCALLOW", os.path.expanduser(
    r"~\AppData\LocalLow\Colossal Order\Cities Skylines II")), "ImportedData")


#: Set by an isolated run (`CS1CRP_IMPORTED` points at a temp tree so nothing can
#: touch the real deployment). The live class must then skip: it is an assertion
#: *about this machine's deployment*, and pretending a temp tree is one would
#: turn "the coaches are separately deployed" into a tautology over its own fixture.
ISOLATED = bool(os.environ.get("CS1CRP_IMPORTED"))


@pytest.mark.skipif(not os.path.isdir(LIVE) or ISOLATED,
                    reason="no live ImportedData on this machine, or an isolated run")
class TestLiveAttribution:
    """Distinguishes the engine from an actual coach in the real deployment.

    The brief's central hypothesis is that the mirrored close-up is of a COACH on
    stale geometry, not the engine whose UVs were repaired. That turns on one
    fact: are the two bodies separately deployed, and does the engine reference
    the coach by the coach's own CID? Both are readable offline, read-only.

    The suite skips when the game is not installed; the assertions are about the
    deployment, not about a launch.
    """

    def test_the_engine_carriage_cid_is_the_coach_prefab_cid(self, deploy):
        import glob
        import re
        engine_prefabs = glob.glob(os.path.join(LIVE, "GOMP36PH", "*_*.Prefab"))
        if not engine_prefabs:
            pytest.skip("engine not deployed here")
        text = "".join(open(f, encoding="utf-8", errors="replace").read()
                       for f in engine_prefabs)
        coach_cids = {}
        for cid_file in glob.glob(os.path.join(LIVE, "gomp36ph_coach", "**", "*.Prefab.cid"),
                                  recursive=True):
            coach_cids[open(cid_file, encoding="utf-8").read().strip()] = cid_file
        referenced = set(re.findall(r'"CID:([0-9a-f]{32})"', text))
        shared = referenced & set(coach_cids)
        assert shared, (
            "the engine prefab references no coach prefab CID, so a coach re-import "
            "cannot fork the engine's consist -- the reasoning in logo_deploy's "
            "docstring would be wrong and must be re-checked")

    def test_the_four_members_are_separately_deployed(self, deploy):
        # Read `LIVE` directly, not `imported_root()`: this class asserts about
        # the machine's real deployment, so it must name the path it means rather
        # than inherit whatever override the environment happens to carry.
        #
        # ABSENT IS NOT A PASS. The family can be missing from `ImportedData`
        # because a live import cycle is mid-backup (which is exactly the state
        # this file was written in), so a missing member skips with a reason that
        # says so rather than failing a lane that owns no live access -- and
        # rather than passing, which would make the class decorative.
        missing = [n for n in deploy.FAMILY if not deploy.resolve_owner(n, LIVE)["entries"]]
        if missing:
            pytest.skip(f"not a verdict: {missing} absent from {LIVE} -- a live "
                        f"import cycle is probably mid-backup; re-run when deployed")
        for name in deploy.FAMILY:
            owner = deploy.resolve_owner(name, LIVE)
            assert owner["entries"], f"{name} has no deployment to plan against"
        seeds = {n: deploy.seed_of(deploy.resolve_owner(n, LIVE)) for n in deploy.FAMILY}
        assert seeds["GOMP36PH"] is None, "the engine is deployed flat"
        for coach in ("GOMP36PHCoach", "GOMP36PHCab", "GOMP36PHBikeCoach"):
            assert seeds[coach], f"{coach} must sit under an import seed, not flat"
        assert len(set(owner["root"] for owner in [deploy.resolve_owner(n, LIVE)
                                                   for n in deploy.FAMILY])) == 1


# ---------------------------------------------------------------------------
# The import request is read from the journal, never re-derived


class TestImportRequest:
    """The bug this class pins, reported by the parent lane.

    `cmd_import` used to call `plan()` a second time *after* `backup` had already
    moved the member out of `ImportedData`. `plan()` re-reads the deployment, so
    the second call found no seed directory and passed `seed: None`. For a coach
    that deploys under a fresh identity while the engine's `m_Carriages` still
    point at the old prefab CIDs -- the train loses its coaches, and every step
    reports success. The seed must come out of the journal the backup wrote
    before it moved anything.
    """

    def test_the_seed_comes_from_the_journal_not_from_a_second_plan(self, deploy, tree):
        deploy.main(["backup", "--name", "GOMP36PHCoach", "--yes"])
        # The deployment is gone now; a re-derived plan would see no seed at all.
        assert not (tree / "gomp36ph_coach").exists()
        assert deploy.plan("GOMP36PHCoach")["seed"] is None, (
            "precondition: after the backup a fresh plan cannot see the seed, which "
            "is exactly the bug")
        req = deploy.import_request("GOMP36PHCoach")
        assert req["seed"] == "gomp36ph_coach"

    def test_the_engine_import_request_carries_no_seed_but_says_so(self, deploy, tree):
        deploy.main(["backup", "--name", "GOMP36PH", "--yes"])
        req = deploy.import_request("GOMP36PH")
        # Flat deployment: None is the correct seed, and it must be *recorded*
        # as None rather than being the absence of a decision.
        assert req["seed"] is None
        assert "seed" in json.loads(deploy.journal_path("GOMP36PH").read_text())

    def test_a_different_seed_is_refused(self, deploy, tree, capsys):
        deploy.main(["backup", "--name", "GOMP36PHCoach", "--yes"])
        with pytest.raises(SystemExit) as ei:
            deploy.main(["import", "--name", "GOMP36PHCoach", "--seed", "something_else"])
        assert "contradicts the journal" in str(ei.value)

    def test_import_without_a_journal_is_refused(self, deploy, tree):
        with pytest.raises(SystemExit) as ei:
            deploy.main(["import", "--name", "GOMP36PHCoach"])
        assert "no journal" in str(ei.value)

    def test_import_refuses_while_the_entries_have_reappeared(self, deploy, tree,
                                                              monkeypatch):
        # The game restarts and re-writes its own seed directory. The journal no
        # longer describes the tree, so importing over it would destroy whatever
        # the game just wrote.
        deploy.main(["backup", "--name", "GOMP36PHCoach", "--yes"])
        (tree / "gomp36ph_coach").mkdir(parents=True)
        (tree / "gomp36ph_coach" / "GOMP36PHCoach_999.Geometry").write_text("live now")
        with pytest.raises(SystemExit) as ei:
            deploy.main(["import", "--name", "GOMP36PHCoach"])
        assert "present again" in str(ei.value)

    def test_import_refuses_when_the_backup_is_incomplete(self, deploy, tree):
        deploy.main(["backup", "--name", "GOMP36PHCoach", "--yes"])
        j = json.loads(deploy.journal_path("GOMP36PHCoach").read_text())
        for m in j["moves"]:
            p = deploy.Path(m["to"])
            if p.exists():
                p.unlink() if p.is_file() else None
        import shutil as sh
        for m in j["moves"]:
            p = deploy.Path(m["to"])
            if p.exists():
                sh.rmtree(p, ignore_errors=True)
        with pytest.raises(SystemExit) as ei:
            deploy.main(["import", "--name", "GOMP36PHCoach"])
        assert "backup is incomplete" in str(ei.value)

    def test_the_request_can_be_generated_while_the_game_is_running(self, deploy, tree,
                                                                   monkeypatch):
        # Generating the request is a pure read of the journal plus one file
        # write, and the import that consumes it needs the game RUNNING. So this
        # must work in the up state -- the opposite of every mutating verb here.
        # (It once required "stopped", which made the request ungeneratable at
        # the only moment it is useful.)
        deploy.main(["backup", "--name", "GOMP36PHCoach", "--yes"])
        monkeypatch.setattr(deploy, "game_running", lambda: (True, ""))
        assert deploy.main(["import", "--name", "GOMP36PHCoach"]) == 0
        out = deploy.journal_path("GOMP36PHCoach").with_name(
            "GOMP36PHCoach-import-request.json")
        assert json.loads(out.read_text())["seed"] == "gomp36ph_coach"

    def test_the_request_does_not_need_a_process_check_at_all(self, deploy, tree,
                                                             monkeypatch):
        # Even an UNKNOWN process state must not block a file write that the game
        # never reads. If this ever starts refusing, the precondition has crept
        # back onto a step that does not mutate the deployment.
        deploy.main(["backup", "--name", "GOMP36PHCoach", "--yes"])
        monkeypatch.setattr(deploy, "game_running",
                            lambda: (False, "cannot determine (status failed: no ps)"))
        assert deploy.main(["import", "--name", "GOMP36PHCoach"]) == 0

    def test_import_refuses_a_folder_outside_project_files(self, deploy, tree, monkeypatch):
        deploy.main(["backup", "--name", "GOMP36PHCoach", "--yes"])
        monkeypatch.setattr(deploy, "game_running", lambda: (False, ""))
        j = json.loads(deploy.journal_path("GOMP36PHCoach").read_text())
        j["assetFolder"] = str(deploy.REPO / "docs")
        deploy.journal_path("GOMP36PHCoach").write_text(json.dumps(j))
        with pytest.raises(SystemExit) as ei:
            deploy.main(["import", "--name", "GOMP36PHCoach"])
        assert "outside" in str(ei.value)

    def test_import_default_writes_the_request_and_posts_nothing(self, deploy, tree,
                                                                 monkeypatch):
        deploy.main(["backup", "--name", "GOMP36PHCoach", "--yes"])
        monkeypatch.setattr(deploy, "game_running", lambda: (False, ""))
        called = []
        import asset_reimport as ar
        monkeypatch.setattr(ar, "post", lambda *a, **k: called.append(a) or {"ok": False})
        assert deploy.main(["import", "--name", "GOMP36PHCoach"]) == 0
        assert called == [], "the default path must not touch the bridge"
        out = deploy.journal_path("GOMP36PHCoach").with_name(
            "GOMP36PHCoach-import-request.json")
        assert out.exists()
        req = json.loads(out.read_text())
        assert req["seed"] == "gomp36ph_coach"
        assert req["assetFolder"].endswith("GOMP36PHCoach")

    def test_backup_records_the_seed_before_moving(self, deploy, tree, monkeypatch):
        # The journal is the only place the seed survives once the files move, so
        # it must be in the journal written *before* the first move.
        real_move = deploy.shutil.move

        def check_first(src, dst, *a, **k):
            j = json.loads(deploy.journal_path("GOMP36PHCoach").read_text())
            assert "seed" in j, "the seed must be journaled before the first move"
            return real_move(src, dst)
        monkeypatch.setattr(deploy.shutil, "move", check_first)
        deploy.main(["backup", "--name", "GOMP36PHCoach", "--yes"])


class TestDeployDoc:
    """`docs/LOGO-DEPLOY.md` is referenced by `logo_deploy.py:51`; keep it true.

    A doc that a tool points at and that does not exist is the smallest possible
    broken promise, and it is invisible: nothing fails, the reader just gives up.
    These pin the claims in it that are mechanically checkable, so the doc cannot
    drift away from the code it describes.
    """

    REPO = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

    def test_the_doc_exists_where_the_tool_points(self):
        doc = os.path.join(self.REPO, "docs", "LOGO-DEPLOY.md")
        assert os.path.isfile(doc), "logo_deploy.py names docs/LOGO-DEPLOY.md"
        src = open(os.path.join(self.REPO, "tools", "logo_deploy.py"), encoding="utf-8").read()
        assert "docs/LOGO-DEPLOY.md" in src

    def test_the_seed_table_names_the_real_deployed_seeds(self):
        # The doc's table is the map from member to deployment directory, and it
        # is the thing that was wrong everywhere else (prefabcheck looked members
        # up by asset name). Every pair must be one the resolver agrees with.
        import logo_deploy
        text = open(os.path.join(self.REPO, "docs", "LOGO-DEPLOY.md"), encoding="utf-8").read()
        assert logo_deploy.FAMILY == ("GOMP36PH", "GOMP36PHCoach",
                                     "GOMP36PHCab", "GOMP36PHBikeCoach")
        for member in logo_deploy.FAMILY:
            assert f"`{member}`" in text, f"{member} missing from the seed table"
        for seed in ("gomp36ph_coach", "gomp36ph_cab", "gomp36ph_bikecoach"):
            assert f"`{seed}`" in text, f"seed {seed} missing from the seed table"

    def test_the_doc_shows_every_verb_the_cli_has(self):
        import logo_deploy
        text = open(os.path.join(self.REPO, "docs", "LOGO-DEPLOY.md"), encoding="utf-8").read()
        for verb in ("plan", "backup", "import", "restore"):
            assert f"logo_deploy.py {verb}" in text, f"{verb} not documented"

    def test_the_doc_does_not_promise_a_command_that_does_not_exist(self):
        # Every `tools/<x>.py` the doc invokes has to be on disk. This is the
        # cheap guard against documenting a tool the way it was meant to be.
        import re
        text = open(os.path.join(self.REPO, "docs", "LOGO-DEPLOY.md"), encoding="utf-8").read()
        for m in set(re.findall(r"tools/([a-z_]+)\.py", text)):
            assert os.path.isfile(os.path.join(self.REPO, "tools", f"{m}.py")), m


class TestMutatingStepsRequireAStoppedGame:
    """Every write needs the game stopped, not just the import.

    An import is the step that most obviously needs it, but a backup under a
    running game races the autosave and the game re-creates the seed directory it
    holds open, so the journal describes a tree that changes underneath the
    moves. A restore writes into a live tree. All three were reachable without
    the check when only `cmd_import` had it.
    """

    def test_backup_refuses_while_the_game_is_running(self, deploy, tree, monkeypatch):
        monkeypatch.setattr(deploy, "game_running", lambda: (True, ""))
        with pytest.raises(SystemExit) as ei:
            deploy.main(["backup", "--name", "GOMP36PHCoach", "--yes"])
        assert "refusing to backup" in str(ei.value)
        assert (tree / "gomp36ph_coach").is_dir(), "nothing may have moved"

    def test_backup_refuses_when_it_cannot_prove_the_game_is_stopped(self, deploy, tree,
                                                                    monkeypatch):
        monkeypatch.setattr(deploy, "game_running",
                            lambda: (False, "cannot determine (status failed: no ps)"))
        with pytest.raises(SystemExit) as ei:
            deploy.main(["backup", "--name", "GOMP36PHCoach", "--yes"])
        assert "cannot prove" in str(ei.value)
        assert (tree / "gomp36ph_coach").is_dir(), "nothing may have moved"

    def test_restore_refuses_while_the_game_is_running(self, deploy, tree, monkeypatch):
        monkeypatch.setattr(deploy, "game_running", lambda: (False, ""))
        deploy.main(["backup", "--name", "GOMP36PHCoach", "--yes"])
        monkeypatch.setattr(deploy, "game_running", lambda: (True, ""))
        with pytest.raises(SystemExit) as ei:
            deploy.main(["restore", "--name", "GOMP36PHCoach", "--yes"])
        assert "refusing to restore" in str(ei.value)
        assert not (tree / "gomp36ph_coach").exists(), "nothing may have moved"

    def test_restore_refuses_when_it_cannot_prove_the_game_is_stopped(self, deploy, tree,
                                                                     monkeypatch):
        monkeypatch.setattr(deploy, "game_running", lambda: (False, ""))
        deploy.main(["backup", "--name", "GOMP36PHCoach", "--yes"])
        monkeypatch.setattr(deploy, "game_running", lambda: (False, "no process table"))
        with pytest.raises(SystemExit) as ei:
            deploy.main(["restore", "--name", "GOMP36PHCoach", "--yes"])
        assert "cannot prove" in str(ei.value)


class TestJournalIsNotClobbered:
    """A journal is the only record of where a member's files went."""

    def test_an_unfinished_backup_blocks_a_second_one(self, deploy, tree, monkeypatch):
        monkeypatch.setattr(deploy, "game_running", lambda: (False, ""))
        deploy.main(["backup", "--name", "GOMP36PHCoach", "--yes"])
        jp = deploy.journal_path("GOMP36PHCoach")
        j = json.loads(jp.read_text())
        j["state"] = "moving"                   # as if the run had been killed
        jp.write_text(json.dumps(j))
        with pytest.raises(SystemExit) as ei:
            deploy.main(["backup", "--name", "GOMP36PHCoach", "--yes"])
        assert "UNFINISHED" in str(ei.value)
        assert "restore" in str(ei.value), "it must say how to get out"

    def test_a_journal_for_another_asset_is_refused(self, deploy, tree, monkeypatch):
        monkeypatch.setattr(deploy, "game_running", lambda: (False, ""))
        deploy.main(["backup", "--name", "GOMP36PHCoach", "--yes"])
        jp = deploy.journal_path("GOMP36PHCoach")
        j = json.loads(jp.read_text())
        j["asset"] = "GOMP36PHCab"
        jp.write_text(json.dumps(j))
        with pytest.raises(SystemExit) as ei:
            deploy.main(["backup", "--name", "GOMP36PHCoach", "--yes"])
        assert "records asset" in str(ei.value)

    def test_a_journal_for_another_deployment_root_is_refused(self, deploy, tree,
                                                              monkeypatch):
        monkeypatch.setattr(deploy, "game_running", lambda: (False, ""))
        deploy.main(["backup", "--name", "GOMP36PHCoach", "--yes"])
        jp = deploy.journal_path("GOMP36PHCoach")
        j = json.loads(jp.read_text())
        j["root"] = str(tree / "elsewhere")
        jp.write_text(json.dumps(j))
        with pytest.raises(SystemExit) as ei:
            deploy.main(["backup", "--name", "GOMP36PHCoach", "--yes"])
        assert "deployment root" in str(ei.value)

    def test_an_unreadable_journal_is_refused_not_overwritten(self, deploy, tree,
                                                              monkeypatch):
        monkeypatch.setattr(deploy, "game_running", lambda: (False, ""))
        jp = deploy.journal_path("GOMP36PHCoach")
        jp.parent.mkdir(parents=True, exist_ok=True)
        jp.write_text("{ this is not json")
        with pytest.raises(SystemExit) as ei:
            deploy.main(["backup", "--name", "GOMP36PHCoach", "--yes"])
        assert "unreadable" in str(ei.value)
        assert jp.read_text() == "{ this is not json", "must not have been overwritten"

    def test_a_completed_journal_may_be_replaced(self, deploy, tree, monkeypatch):
        # The guard must not be a wall: after a normal backup+restore a fresh
        # backup is legitimate, or the tool is single-use.
        monkeypatch.setattr(deploy, "game_running", lambda: (False, ""))
        deploy.main(["backup", "--name", "GOMP36PHCoach", "--yes"])
        deploy.main(["restore", "--name", "GOMP36PHCoach", "--yes"])
        deploy.main(["backup", "--name", "GOMP36PHCoach", "--yes"])
        j = json.loads(deploy.journal_path("GOMP36PHCoach").read_text())
        assert j["state"] == "backed-up"


class TestRestoreProvesWhatItWrites:
    def test_a_backup_dir_outside_the_tool_root_is_refused(self, deploy, tree,
                                                           monkeypatch):
        # Pointing backupDir at ImportedData is how a "restore" becomes a
        # duplicate of the live tree.
        monkeypatch.setattr(deploy, "game_running", lambda: (False, ""))
        deploy.main(["backup", "--name", "GOMP36PHCoach", "--yes"])
        jp = deploy.journal_path("GOMP36PHCoach")
        j = json.loads(jp.read_text())
        j["backupDir"] = str(tree / "somewhere-else")
        jp.write_text(json.dumps(j))
        with pytest.raises(SystemExit) as ei:
            deploy.main(["restore", "--name", "GOMP36PHCoach", "--yes"])
        assert "not under" in str(ei.value)

    def test_a_restore_entry_the_member_does_not_own_is_refused(self, deploy, tree,
                                                                monkeypatch):
        # A stale or hand-edited journal must not write a neighbour's file back
        # into this member's deployment.
        monkeypatch.setattr(deploy, "game_running", lambda: (False, ""))
        deploy.main(["backup", "--name", "GOMP36PHCoach", "--yes"])
        jp = deploy.journal_path("GOMP36PHCoach")
        j = json.loads(jp.read_text())
        j["moves"].append({"from": str(tree / "GOMP36PHCab_999.Geometry"),
                           "to": str(deploy.Path(j["backupDir"]) / "GOMP36PHCab_999.Geometry"),
                           "kind": "file", "fileCount": 0})
        jp.write_text(json.dumps(j))
        with pytest.raises(SystemExit) as ei:
            deploy.main(["restore", "--name", "GOMP36PHCoach", "--yes"])
        assert "neither" in str(ei.value)

    def test_a_journal_for_another_asset_cannot_be_restored(self, deploy, tree,
                                                            monkeypatch):
        monkeypatch.setattr(deploy, "game_running", lambda: (False, ""))
        deploy.main(["backup", "--name", "GOMP36PHCoach", "--yes"])
        jp = deploy.journal_path("GOMP36PHCoach")
        j = json.loads(jp.read_text())
        j["asset"] = "GOMP36PH"
        jp.write_text(json.dumps(j))
        with pytest.raises(SystemExit) as ei:
            deploy.main(["restore", "--name", "GOMP36PHCoach", "--yes"])
        assert "records asset" in str(ei.value)


class TestTemplatePerMember:
    """The engine and the coaches are different prefab classes.

    `/prefab/set` changes fields on the object that exists, never its class, so
    importing a member against the wrong template can only be undone by another
    import. The template is therefore chosen from the member and never defaulted.
    """

    def test_the_engine_uses_the_engine_template(self, deploy):
        assert deploy.template_for("GOMP36PH") == "NA_TrainPassengerEngine01"

    @pytest.mark.parametrize("name", ["GOMP36PHCoach", "GOMP36PHCab",
                                     "GOMP36PHBikeCoach"])
    def test_every_coach_uses_the_car_template(self, deploy, name):
        assert deploy.template_for(name) == "NA_TrainPassengerCar01"

    def test_the_import_request_carries_the_members_template(self, deploy, tree,
                                                             monkeypatch):
        monkeypatch.setattr(deploy, "game_running", lambda: (False, ""))
        deploy.main(["backup", "--name", "GOMP36PH", "--yes"])
        deploy.main(["import", "--name", "GOMP36PH"])
        out = deploy.journal_path("GOMP36PH").with_name("GOMP36PH-import-request.json")
        assert json.loads(out.read_text())["template"] == "NA_TrainPassengerEngine01"

    def test_a_coach_request_never_gets_the_engine_template(self, deploy, tree,
                                                            monkeypatch):
        monkeypatch.setattr(deploy, "game_running", lambda: (False, ""))
        deploy.main(["backup", "--name", "GOMP36PHCoach", "--yes"])
        deploy.main(["import", "--name", "GOMP36PHCoach"])
        out = deploy.journal_path("GOMP36PHCoach").with_name(
            "GOMP36PHCoach-import-request.json")
        assert json.loads(out.read_text())["template"] == "NA_TrainPassengerCar01"

    def test_an_explicitly_wrong_template_is_refused(self, deploy, tree, monkeypatch):
        monkeypatch.setattr(deploy, "game_running", lambda: (False, ""))
        deploy.main(["backup", "--name", "GOMP36PH", "--yes"])
        with pytest.raises(SystemExit) as ei:
            deploy.main(["import", "--name", "GOMP36PH",
                         "--template", "NA_TrainPassengerCar01"])
        assert "different prefab class" in str(ei.value)

    def test_service_car_template_would_be_refused_for_a_coach(self, deploy, tree,
                                                               monkeypatch):
        # Not every NA_TrainPassengerCar01-adjacent name is right either; the
        # check is equality against this member's template, not "is a car".
        monkeypatch.setattr(deploy, "game_running", lambda: (False, ""))
        deploy.main(["backup", "--name", "GOMP36PHCoach", "--yes"])
        with pytest.raises(SystemExit) as ei:
            deploy.main(["import", "--name", "GOMP36PHCoach",
                         "--template", "NA_TrainPassengerEngine01"])
        assert "different prefab class" in str(ei.value)


class TestNoRawHttpPath:
    """An import needs the game stopped, and a stopped game has no bridge.

    So a `--post` flag can only ever be used with the precondition removed. It
    was removed rather than left as an unused option, because two contradictory
    switch sets in one tool is how the unsafe one gets used by mistake.
    """

    def test_the_cli_has_no_post_flag(self, deploy):
        with pytest.raises(SystemExit):
            deploy.main(["import", "--name", "GOMP36PHCoach", "--post"])

    def test_no_post_or_job_polling_code_remains(self, deploy):
        src = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..",
                                "tools", "logo_deploy.py"), encoding="utf-8").read()
        for forbidden in ('ar.post("/import"', '"/job/', "args.post", "args.timeout"):
            assert forbidden not in src, f"raw bridge path still present: {forbidden}"

    def test_the_tool_does_not_import_the_bridge_helpers(self, deploy):
        src = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..",
                                "tools", "logo_deploy.py"), encoding="utf-8").read()
        assert "asset_reimport as ar" not in src


class TestDocMatchesTheHardenedCli:
    """The doc's safety claims must be the ones the code makes."""

    def test_the_doc_does_not_offer_a_post_flag(self):
        text = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..",
                                 "docs", "LOGO-DEPLOY.md"), encoding="utf-8").read()
        assert "--post" not in text, (
            "the doc still offers a flag the CLI removed; an import needs the game "
            "stopped and a stopped game has no bridge")
        assert "does not drive" in text

    def test_the_doc_says_the_import_itself_is_not_offline(self):
        text = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..",
                                 "docs", "LOGO-DEPLOY.md"), encoding="utf-8").read()
        assert "The import itself is not offline" in text, (
            "the doc must not imply the whole cycle is offline; the importer is "
            "in-process and needs the game running")
        for step, state in (("backup", "stopped"), ("restore", "stopped")):
            assert f"| `{step}`" in text and state in text

    def test_the_doc_names_every_mutating_step_the_stop_guard_covers(self):
        text = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..",
                                 "docs", "LOGO-DEPLOY.md"), encoding="utf-8").read()
        for verb in ("backup", "import", "restore"):
            assert f"`{verb}`" in text

    def test_the_doc_states_both_templates(self):
        text = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..",
                                 "docs", "LOGO-DEPLOY.md"), encoding="utf-8").read()
        assert "NA_TrainPassengerEngine01" in text
        assert "NA_TrainPassengerCar01" in text


# ---------------------------------------------------------------------------
# A realistic tree: the deployment lives INSIDE user data, as it really does
#
# The synthetic tree above puts ImportedData in a temp dir, which cannot catch a
# rule that confuses "inside the scanned tree" with "the deployment root". That
# confusion was a real bug: `require_restorable` rejected `imported_root()`, and
# `imported_root()` is ALWAYS `<userdata>/ImportedData`, so no restore could ever
# run. These tests root everything under a fake CSII_USERDATAPATH.


@pytest.fixture()
def userdata(tmp_path, monkeypatch):
    """A fake `CSII_USERDATAPATH` with ImportedData and a Saves tree under it."""
    ud = tmp_path / "userdata"
    imported = ud / "ImportedData"
    for seed, name in (("gomp36ph_coach", "GOMP36PHCoach"),
                       ("gomp36ph_cab", "GOMP36PHCab")):
        d = imported / seed
        (d / name).mkdir(parents=True)
        (d / name / f"{name} Mesh_ccc.Prefab").write_text("{}")
        (d / f"{name}_333.Geometry").write_text("x")
    (imported / "GOMP36PH").mkdir(parents=True)
    (imported / "GOMP36PH" / "GOMP36PH Mesh_aaa.Prefab").write_text("{}")
    for f in ("GOMP36PH_111.Geometry", "GOMP36PH_111.Geometry.cid"):
        (imported / f).write_text("x")
    (ud / "Saves" / "00000000000000001" / "DemoCity").mkdir(parents=True)
    monkeypatch.setenv("CSII_USERDATAPATH", str(ud))
    monkeypatch.setenv("CS1CRP_IMPORTED", str(imported))
    monkeypatch.setenv("CS1CRP_BACKUPS", str(tmp_path / "backups"))
    return ud


class TestRestoreInsideARealUserDataTree:
    """A restore has to work when ImportedData is inside user data -- it always is."""

    def test_the_deployment_root_is_inside_user_data(self, deploy, userdata):
        # The premise of the bug, asserted so it cannot be quietly "fixed" by
        # moving the deployment somewhere the rule happens to accept.
        assert userdata.resolve() in deploy.imported_root().resolve().parents

    def test_a_coach_backup_and_restore_round_trips(self, deploy, userdata,
                                                    monkeypatch):
        monkeypatch.setattr(deploy, "game_running", lambda: (False, ""))
        before = sorted(p.name for p in (userdata / "ImportedData" / "gomp36ph_coach").rglob("*"))
        assert deploy.main(["backup", "--name", "GOMP36PHCoach", "--yes"]) == 0
        assert not (userdata / "ImportedData" / "gomp36ph_coach").exists()
        assert deploy.main(["restore", "--name", "GOMP36PHCoach", "--yes"]) == 0
        after = sorted(p.name for p in (userdata / "ImportedData" / "gomp36ph_coach").rglob("*"))
        assert after == before, "the coach deployment must come back byte-for-byte named"

    def test_an_engine_backup_and_restore_round_trips(self, deploy, userdata,
                                                      monkeypatch):
        monkeypatch.setattr(deploy, "game_running", lambda: (False, ""))
        imp = userdata / "ImportedData"
        before = sorted(p.name for p in imp.iterdir() if p.name.startswith("GOMP36PH"))
        assert deploy.main(["backup", "--name", "GOMP36PH", "--yes"]) == 0
        assert not (imp / "GOMP36PH").exists()
        assert not (imp / "GOMP36PH_111.Geometry").exists()
        assert deploy.main(["restore", "--name", "GOMP36PH", "--yes"]) == 0
        after = sorted(p.name for p in imp.iterdir() if p.name.startswith("GOMP36PH"))
        assert after == before

    def test_the_backup_itself_is_never_inside_user_data(self, deploy, userdata,
                                                         monkeypatch):
        monkeypatch.setattr(deploy, "game_running", lambda: (False, ""))
        deploy.main(["backup", "--name", "GOMP36PHCoach", "--yes"])
        dest = deploy.Path(json.loads(
            deploy.journal_path("GOMP36PHCoach").read_text())["backupDir"])
        assert userdata.resolve() not in dest.resolve().parents

    def test_a_backup_root_inside_user_data_is_refused(self, deploy, userdata,
                                                       monkeypatch):
        # The duplicate-asset bug: a copy of the asset inside the scanned tree.
        monkeypatch.setenv("CS1CRP_BACKUPS", str(userdata / "ImportedData" / "backups"))
        monkeypatch.setattr(deploy, "game_running", lambda: (False, ""))
        with pytest.raises(SystemExit) as ei:
            deploy.main(["backup", "--name", "GOMP36PHCoach", "--yes"])
        assert "user-data" in str(ei.value)
        assert (userdata / "ImportedData" / "gomp36ph_coach").is_dir(), "nothing moved"

    def test_restore_refuses_a_backup_dir_inside_user_data(self, deploy, userdata,
                                                           monkeypatch):
        monkeypatch.setattr(deploy, "game_running", lambda: (False, ""))
        deploy.main(["backup", "--name", "GOMP36PHCoach", "--yes"])
        jp = deploy.journal_path("GOMP36PHCoach")
        j = json.loads(jp.read_text())
        j["backupDir"] = str(userdata / "ImportedData" / "sneaky")
        jp.write_text(json.dumps(j))
        with pytest.raises(SystemExit) as ei:
            deploy.main(["restore", "--name", "GOMP36PHCoach", "--yes"])
        assert "user-data" in str(ei.value) or "not under" in str(ei.value)

    def test_restore_refuses_a_nested_restore_source(self, deploy, userdata,
                                                     monkeypatch):
        # A journal entry two levels deep would write into a directory that is
        # not a deployment entry at all.
        monkeypatch.setattr(deploy, "game_running", lambda: (False, ""))
        deploy.main(["backup", "--name", "GOMP36PHCoach", "--yes"])
        jp = deploy.journal_path("GOMP36PHCoach")
        j = json.loads(jp.read_text())
        j["moves"][0]["from"] = str(userdata / "ImportedData" / "a" / "b" / "gomp36ph_coach")
        jp.write_text(json.dumps(j))
        with pytest.raises(SystemExit) as ei:
            deploy.main(["restore", "--name", "GOMP36PHCoach", "--yes"])
        assert "DIRECT child" in str(ei.value)

    def test_restore_refuses_a_renaming_move(self, deploy, userdata, monkeypatch):
        monkeypatch.setattr(deploy, "game_running", lambda: (False, ""))
        deploy.main(["backup", "--name", "GOMP36PHCoach", "--yes"])
        jp = deploy.journal_path("GOMP36PHCoach")
        j = json.loads(jp.read_text())
        j["moves"][0]["to"] = str(deploy.Path(j["backupDir"]) / "renamed_on_the_way")
        jp.write_text(json.dumps(j))
        with pytest.raises(SystemExit) as ei:
            deploy.main(["restore", "--name", "GOMP36PHCoach", "--yes"])
        assert "rename" in str(ei.value)

    def test_a_bare_save_looking_name_is_NOT_a_refusal(self, deploy):
        # Deliberate removal: a seed is ImportedData/<seed>, which has no path
        # relationship to Saves/<steamid>/<city>. A seed literally named after a
        # save writes nothing near a city, so refusing it was theatre -- and the
        # check cost a read of the operator's saves directory to perform.
        assert deploy._seed_is_plausible("00000000000000001") is None
        assert deploy._seed_is_plausible("DemoCity") is None

    def test_a_seed_that_disagrees_with_the_journals_own_moves_is_refused(self, deploy,
                                                                         userdata):
        # The journal is the only record of where the files went, so a seed that
        # does not name the directory its own moves archive is internally
        # inconsistent -- and it cannot be repaired by guessing which half is
        # right. `gomp36ph_cab` is a perfectly plausible single component; what
        # makes it wrong here is that the moves carry `gomp36ph_coach`.
        deploy.main(["backup", "--name", "GOMP36PHCoach", "--yes"])
        jp = deploy.journal_path("GOMP36PHCoach")
        j = json.loads(jp.read_text())
        j["seed"] = "gomp36ph_cab"
        jp.write_text(json.dumps(j))
        with pytest.raises(SystemExit) as ei:
            deploy.main(["restore", "--name", "GOMP36PHCoach", "--yes"])
        assert "the seed and the archived entries disagree" in str(ei.value)

    def test_a_journal_archiving_a_siblings_seed_is_refused(self, deploy, userdata):
        # The case where the seed field and the directory names agree with each
        # other and are both wrong: the backup holds GOMP36PHCab, and this
        # journal claims GOMP36PHCoach. Restoring it would put another train's
        # files into this member's deployment.
        deploy.main(["backup", "--name", "GOMP36PHCoach", "--yes"])
        jp = deploy.journal_path("GOMP36PHCoach")
        j = json.loads(jp.read_text())
        # Make it a real sibling backup: the archive actually holds the cab.
        for m in j["moves"]:
            if m["kind"] == "dir":
                src, dst = Path(m["from"]), Path(m["to"])
                m["from"] = str(src.parent / "gomp36ph_cab")
                m["to"] = str(dst.parent / "gomp36ph_cab")
                if dst.exists():
                    dst.rename(dst.parent / "gomp36ph_cab")
        for f in list(Path(j["backupDir"]).rglob("*")):
            if f.is_file() and "Coach" in f.name:
                f.rename(f.with_name(f.name.replace("GOMP36PHCoach", "GOMP36PHCab")))
        j["seed"] = "gomp36ph_cab"
        jp.write_text(json.dumps(j))
        with pytest.raises(SystemExit) as ei:
            deploy.main(["restore", "--name", "GOMP36PHCoach", "--yes"])
        assert "another train's files" in str(ei.value)

    def test_a_seed_directory_holding_no_file_named_for_this_member_is_refused(
            self, deploy, userdata):
        # The content check on its own: the moves are consistent (one dir, seed
        # matches), but the directory holds nothing named for this member.
        d = deploy.backup_root() / "a-coach-backup" / "gomp36ph_coach"
        d.mkdir(parents=True, exist_ok=True)
        (d / "GOMP36PHCab_333.Geometry").write_text("x")
        why = deploy._seed_ownership("gomp36ph_coach", d.parent, "GOMP36PHCoach")
        assert why and "belongs to GOMP36PHCab" in why

    def test_a_seed_directory_holding_this_members_files_is_accepted(self, deploy):
        d = deploy.backup_root() / "ok" / "gomp36ph_coach"
        d.mkdir(parents=True, exist_ok=True)
        (d / "GOMP36PHCoach_333.Geometry").write_text("x")
        assert deploy._seed_ownership("gomp36ph_coach", d.parent, "GOMP36PHCoach") is None

    def test_a_seed_with_a_path_separator_is_refused(self, deploy, userdata,
                                                     monkeypatch):
        monkeypatch.setattr(deploy, "game_running", lambda: (False, ""))
        deploy.main(["backup", "--name", "GOMP36PHCoach", "--yes"])
        jp = deploy.journal_path("GOMP36PHCoach")
        j = json.loads(jp.read_text())
        j["seed"] = "../escape"
        jp.write_text(json.dumps(j))
        with pytest.raises(SystemExit) as ei:
            deploy.main(["restore", "--name", "GOMP36PHCoach", "--yes"])
        assert "path component" in str(ei.value)

    def test_an_arbitrary_but_harmless_seed_is_accepted(self, deploy):
        # The check must not be a whitelist: a seed is just an import-grouping
        # string, so any single plausible path component is legal. Tested on the
        # predicate rather than end-to-end, because a journal whose seed is
        # rewritten no longer matches the directory names in its own moves -- and
        # refusing THAT is correct behaviour, proven by the two tests above.
        assert deploy._seed_is_plausible("some-future-seed_2") is None
        assert deploy._seed_is_plausible("gomp36ph_coach") is None
        assert deploy._seed_is_plausible("a") is None


class TestFileCountsAreHonest:
    """A under-counted backup is the thing a reader trusts to say it is complete."""

    def test_a_journal_with_stale_counts_still_restores_every_entry(self, deploy,
                                                                   userdata):
        # A journal written by the OLD code records ownedFileCount 8 (it could not
        # count loose files). That number must never gate a restore: the entries
        # are in `moves`, and gating on a stale count would leave a real backup
        # unrestorable -- the worst possible outcome, because the deployment is
        # already gone by then.
        deploy.main(["backup", "--name", "GOMP36PH", "--yes"])
        jp = deploy.journal_path("GOMP36PH")
        j = json.loads(jp.read_text())
        j["ownedFileCount"] = 8                     # what the old code wrote
        for m in j["moves"]:
            m["fileCount"] = 0                      # and what it wrote per entry
        jp.write_text(json.dumps(j))
        dbefore = len(list(Path(j["backupDir"]).rglob("*")))
        assert deploy.main(["restore", "--name", "GOMP36PH", "--yes"]) == 0
        after = len(list((userdata / "ImportedData").rglob("*")))
        assert after >= dbefore, (
            "every backed-up entry must come back regardless of the counts the "
            f"journal records; {dbefore} archived, {after} deployed")
        assert (userdata / "ImportedData" / "GOMP36PH_111.Geometry").exists()
        assert (userdata / "ImportedData" / "GOMP36PH_111.Geometry.cid").exists()

    def test_the_engine_files_are_counted_across_the_moves_not_by_the_moves(self,
                                                                          deploy, userdata):
        # Files, not moves: the engine's journal has 21 moves and the backup holds
        # 28 files, because a directory move carries its contents with it. The set
        # is derived by ENUMERATING, never by reading the journal's own `fileCount`
        # fields -- an older build wrote 0 for every loose file.
        deploy.main(["backup", "--name", "GOMP36PH", "--yes"])
        j = json.loads(deploy.journal_path("GOMP36PH").read_text())
        moves_that_carry_files = [m for m in j["moves"] if m["kind"] == "dir"]
        assert moves_that_carry_files, "precondition: the engine has a directory"
        planned = deploy.planned_files(j, Path(j["backupDir"]))
        on_disk = [f for f in Path(j["backupDir"]).rglob("*") if f.is_file()]
        assert len(planned) == len(on_disk), (
            f"every file in the backup must be accounted for by a move; "
            f"{len(planned)} planned, {len(on_disk)} on disk")

    def test_a_file_the_journal_does_not_list_refuses_the_whole_restore(self, deploy,
                                                                      userdata):
        # THE reversal. The previous build restored such files ("restored unlisted
        # ...") on the theory that a stranded file is a lost file. That is the wrong
        # trade: a file nobody recorded could be another member's texture or a
        # leftover from an abandoned run, and moving it into the deployment on a
        # guess is worse than leaving it inert in the backup. Refused BEFORE any
        # move, so both roots are untouched rather than half-restored.
        deploy.main(["backup", "--name", "GOMP36PH", "--yes"])
        jp = deploy.journal_path("GOMP36PH")
        j = json.loads(jp.read_text())
        keep = [m for m in j["moves"] if not m["from"].endswith(".cid")]
        assert len(keep) < len(j["moves"]), "precondition: some entries are dropped"
        j["moves"] = keep
        jp.write_text(json.dumps(j))

        backup = Path(j["backupDir"])
        deployed = userdata / "ImportedData"
        before_backup = sorted(str(p.relative_to(backup)) for p in backup.rglob("*"))
        before_deploy = sorted(str(p.relative_to(deployed)) for p in deployed.rglob("*"))

        with pytest.raises(SystemExit) as ei:
            deploy.main(["restore", "--name", "GOMP36PH", "--yes"])
        assert "do not account for" in str(ei.value)
        assert "GOMP36PH_111.Geometry.cid" in str(ei.value), (
            "the refusal must name the file it could not account for")
        assert "Nothing was moved" in str(ei.value)

        assert sorted(str(p.relative_to(backup)) for p in backup.rglob("*")) == \
            before_backup, "the backup must be untouched"
        assert sorted(str(p.relative_to(deployed)) for p in deployed.rglob("*")) == \
            before_deploy, "the deployment must be untouched"

    def test_a_mixed_backup_is_refused_by_the_content_check(self, deploy, userdata):
        # One file of this member and one of a sibling: the old "return at the first
        # good file" version accepted this. Nothing of it may be restored.
        deploy.main(["backup", "--name", "GOMP36PH", "--yes"])
        j = json.loads(deploy.journal_path("GOMP36PH").read_text())
        (Path(j["backupDir"]) / "GOMP36PHCab_999.Geometry").write_text("x")
        deployed = userdata / "ImportedData"
        before = sorted(str(p.relative_to(deployed)) for p in deployed.rglob("*"))
        with pytest.raises(SystemExit) as ei:
            deploy.main(["restore", "--name", "GOMP36PH", "--yes"])
        assert "GOMP36PHCab_999.Geometry" in str(ei.value), (
            "the refusal must name the foreign file, not just count it")
        assert "belongs to GOMP36PHCab, not GOMP36PH" in str(ei.value), (
            "and it must name the member the file actually belongs to")
        assert sorted(str(p.relative_to(deployed)) for p in deployed.rglob("*")) == before

    def test_a_file_named_for_no_member_is_refused_too(self, deploy, userdata):
        # Not a sibling -- just unnameable. A backup nobody can account for is not
        # restored on a guess, even when no OTHER train claims the file.
        deploy.main(["backup", "--name", "GOMP36PH", "--yes"])
        j = json.loads(deploy.journal_path("GOMP36PH").read_text())
        (Path(j["backupDir"]) / "something-else_999.Geometry").write_text("x")
        deployed = userdata / "ImportedData"
        before = sorted(str(p.relative_to(deployed)) for p in deployed.rglob("*"))
        with pytest.raises(SystemExit) as ei:
            deploy.main(["restore", "--name", "GOMP36PH", "--yes"])
        assert "something-else_999.Geometry" in str(ei.value)
        assert "not named for GOMP36PH" in str(ei.value)
        assert sorted(str(p.relative_to(deployed)) for p in deployed.rglob("*")) == before

    def test_a_backup_containing_a_link_is_refused(self, deploy, userdata,
                                                   monkeypatch):
        # A link in the backup could point at the operator's saves. Refused rather
        # than resolved, before any move. The probe is stubbed because creating a
        # symlink needs elevation on Windows -- a test that skips on the machine the
        # tool runs on is a test that never runs, so the DECISION is what is pinned
        # here and the OS behaviour is pinned by the test below.
        deploy.main(["backup", "--name", "GOMP36PH", "--yes"])
        j = json.loads(deploy.journal_path("GOMP36PH").read_text())
        d = Path(j["backupDir"])
        real = deploy._links_under
        monkeypatch.setattr(deploy, "_links_under",
                            lambda root: ["GOMP36PH_sneaky.Geometry"]
                            if Path(root) == d else real(root))
        deployed = userdata / "ImportedData"
        before = sorted(str(p.relative_to(deployed)) for p in deployed.rglob("*"))
        with pytest.raises(SystemExit) as ei:
            deploy.main(["restore", "--name", "GOMP36PH", "--yes"])
        assert "contains a link" in str(ei.value)
        assert sorted(str(p.relative_to(deployed)) for p in deployed.rglob("*")) == before

    def test_the_link_probe_asks_the_os_about_every_entry(self, deploy, tmp_path,
                                                          monkeypatch):
        # The enumerator's own contract, without needing a symlink: it visits the
        # root and every entry below it and reports what `_is_link` says. Asked
        # rather than assumed, so a monkeypatched OS answer flows through.
        (tmp_path / "sub").mkdir()
        (tmp_path / "sub" / "real.txt").write_text("x")
        assert deploy._links_under(tmp_path) == []
        monkeypatch.setattr(deploy, "_is_link",
                            lambda p: Path(p).name == "real.txt")
        assert deploy._links_under(tmp_path) == ["sub/real.txt"], (
            "reported with forward slashes so it can be grepped in a review")

    def test_the_link_probe_sees_a_real_link_when_the_os_allows_one(self, deploy,
                                                                   tmp_path):
        (tmp_path / "sub").mkdir()
        (tmp_path / "sub" / "real.txt").write_text("x")
        try:
            os.symlink(str(tmp_path), str(tmp_path / "sub" / "link"))
        except (OSError, NotImplementedError, AttributeError):
            pytest.skip("this OS needs elevation for a symlink; the decision is "
                        "pinned by the two tests above")
        assert deploy._links_under(tmp_path) == ["sub/link"]

    def test_restore_does_not_read_the_counts_at_all(self, deploy):
        # Read the source rather than trusting a test above to cover every path: a
        # count that starts gating anything is a count that can refuse a real
        # restore. Scoped to cmd_restore's own body -- `planned_files` names the
        # stale fields on purpose, and documenting them is not reading them.
        src = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..",
                                "tools", "logo_deploy.py"), encoding="utf-8").read()
        body = src[src.index("def cmd_restore"):src.index("def _seed_is_plausible")]
        assert "ownedFileCount" not in body and "fileCount" not in body, (
            "cmd_restore must not consult the file counts; they are metadata for a "
            "human reader, and a stale one would block a real restore")

    def test_twenty_one_moves_carry_twenty_eight_engine_files(self, deploy, tmp_path):
        # The parent's exact arithmetic, from a synthetic engine-shaped journal --
        # no live read. The real engine deploys 21 top-level entries (1 directory
        # holding 8 prefabs + 20 loose files) and the backup holds 28 files. A
        # journal only ever counts MOVES, so anything that trusts a move count or a
        # recorded fileCount under-reports by 7 and would strand files.
        backup = tmp_path / "b"
        (backup / "GOMP36PH").mkdir(parents=True)
        for i in range(8):
            (backup / "GOMP36PH" / f"GOMP36PH Mesh{i}_abc.Prefab").write_text("x")
        for i in range(20):
            (backup / f"GOMP36PH_{i:03d}.Geometry").write_text("x")
        moves = ([{"from": str(tmp_path / "d" / "GOMP36PH"),
                   "to": str(backup / "GOMP36PH"), "kind": "dir"}]
                 + [{"from": str(tmp_path / "d" / f"GOMP36PH_{i:03d}.Geometry"),
                     "to": str(backup / f"GOMP36PH_{i:03d}.Geometry"), "kind": "file"}
                    for i in range(20)])
        j = {"asset": "GOMP36PH", "moves": moves, "seed": None}
        assert len(j["moves"]) == 21
        planned = deploy.planned_files(j, backup)
        assert len(planned) == 28, (
            f"21 moves carry 28 files (8 in the directory + 20 loose), got "
            f"{len(planned)}")
        on_disk = [f for f in backup.rglob("*") if f.is_file()]
        assert len(on_disk) == 28
        assert set(planned) == {str(f.relative_to(backup)) for f in on_disk}
        # and the precheck passes on a complete, all-own 28-file backup
        assert deploy.require_nothing_unlisted("GOMP36PH", j, backup) == 28

    def test_the_engine_counts_its_loose_files(self, deploy, userdata):
        p = deploy.plan("GOMP36PH")
        loose = sum(1 for m in p["moves"] if m["kind"] == "file")
        assert loose > 0, "the engine deploys loose files at the top level"
        in_dir = sum(1 for m in p["moves"] if m["kind"] == "dir")
        assert in_dir == 1, "precondition: the engine has one flat directory"
        assert p["ownedFileCount"] == 1 + loose, (
            "the fixture's directory holds exactly 1 prefab + every loose file; got "
            f"{p['ownedFileCount']} for {loose} loose files")

    def test_every_file_move_counts_itself(self, deploy, userdata):
        for m in deploy.plan("GOMP36PH")["moves"]:
            assert m["fileCount"] == (1 if m["kind"] == "file" else m["fileCount"])
            assert m["fileCount"] >= 1, f"{m['from']} counts as zero files"

    def test_a_coach_counts_its_seed_contents(self, deploy, userdata):
        p = deploy.plan("GOMP36PHCoach")
        assert p["ownedFileCount"] == 2, "1 prefab + 1 loose Geometry"
