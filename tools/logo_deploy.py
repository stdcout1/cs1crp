#!/usr/bin/env python3
"""Plan and perform a re-import of ONE member of the GO vehicle family, safely.

Why this is a separate tool from `tools/asset_reimport.py`
----------------------------------------------------------
`asset_reimport.py` migrates the *engine*. It answers "record the live prefab,
move `<Name>*` aside, import, replay, verify", and every one of its on-disk
steps is written against the engine's deployment shape: a directory
`ImportedData/GOMP36PH/` plus loose `ImportedData/GOMP36PH_*.{Geometry,...}`
files at the top level.

The coach members are deployed in the *other* shape:

    ImportedData/gomp36ph_coach/                       16 loose Geometry/Texture/Surface
    ImportedData/gomp36ph_coach/GOMP36PHCoach/          3 prefabs

so `asset_reimport.py`'s top-level, case-sensitive `entry.startswith(name)` rule
finds **nothing** for `GOMP36PHCoach`: its `inventory()` returns `{}`, its
`backup` raises "nothing to back up", and `_saved_prefab_text` reads an empty
string so `verify` would compare zero `m_Carriage` refs to zero and pass. A
member re-import through that tool would import with no backup and verify
against nothing. That is the gap this tool closes.

What it does NOT do
-------------------
It never decides whether an import is *correct*. That is `tools/prefabcheck.py`
(offline, reads the deployed prefab), `tools/logo_mirror.py` (offline, reads the
emblem) and the engine's own reimport `verify`. This tool only moves files,
drives `/import`, and guarantees the move is reversible.

Exact-name ownership, and why prefix matching is banned here
------------------------------------------------------------
`GOMP36PH` is a **prefix of all three members**: `GOMP36PHCoach`,
`GOMP36PHCab`, `GOMP36PHBikeCoach`. A prefix sweep on the engine's name therefore
steals the members' deployments, and the engine's `m_Carriages` point straight at
those prefabs -- the result is an engine that lost its coaches, which presents as
"the import forgot the carriages" rather than "the backup ate them". So ownership
here is decided by **exact name equality** against a discovered owner set, never
by `startswith`, and `resolve_owner()` raises if it cannot prove the whole
directory belongs to the member it is about to move.

Restorable mid-run
------------------
`backup` writes the journal (`journal.json`) *before* the first move and updates
it after each one, so a crash, a kill, or a power loss in the middle of the move
leaves a journal that `restore` can drive to completion. `restore` is idempotent:
it re-reads the journal, moves whatever is still where the journal says it should
be, and puts back whatever is missing. Nothing is ever deleted -- a failed
attempt is evidence, so superseded files are moved aside, not removed.

Typical use (the supervisor runs the mutating steps; see docs/LOGO-DEPLOY.md):

    python tools/logo_deploy.py plan   --name GOMP36PHCoach
    python tools/logo_deploy.py backup --name GOMP36PHCoach --yes
    python tools/logo_deploy.py import --name GOMP36PHCoach --yes
    python tools/logo_deploy.py restore --name GOMP36PHCoach --yes

`plan` is pure: it touches nothing and needs no game, so it is the reviewable
artifact and it is what the tests pin.
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
sys.path.insert(0, str(HERE))

#: The GO family. Membership is by exact name; order is documentation only.
FAMILY = ("GOMP36PH", "GOMP36PHCoach", "GOMP36PHCab", "GOMP36PHBikeCoach")

#: The on-disk suffix set the Asset Importer writes per asset. Used to decide
#: whether a loose file inside a seed directory provably belongs to the member.
DATA_SUFFIXES = (".Geometry", ".Texture", ".Surface", ".Prefab", ".Mesh")


class OwnershipError(RuntimeError):
    """Ownership could not be established without guessing."""


# ---------------------------------------------------------------------------
# user data


def imported_root() -> Path:
    """`<userdata>/ImportedData`, or the override (tests, odd installs)."""
    override = os.environ.get("CS1CRP_IMPORTED")
    if override:
        return Path(override)
    import testcity                                     # owns the user-data path
    return testcity.user_data_path() / "ImportedData"


def backup_root() -> Path:
    """Where backups live: OUTSIDE the game's scanned user-data directory.

    Same reasoning as `asset_reimport.backup_dir()`, and measured there: the game
    scans its user-data directory recursively, so a backup written inside it is
    discovered as a second copy of the asset with the *same* CIDs, and `/prefab/save`
    then writes into the backup while `ImportedData` keeps the old values. Every
    step reports success and nothing takes effect.
    """
    override = os.environ.get("CS1CRP_BACKUPS")
    if override:
        return Path(override)
    return REPO / "out" / "imported-backups"


# ---------------------------------------------------------------------------
# ownership


#: What may follow a member's exact name in a filename it owns. The Asset
#: Importer writes `<name>_<hash>.<Suffix>` for data and `<name> <Text>_<hash>.Prefab`
#: for prefab roots -- note the SPACE -- so both separators are legal. A name that
#: merely *continues* (`GOMP36PHCoach` vs `GOMP36PHCoachOld`, `GOMP36PH` vs
#: `GOMP36PHCoach`) is NOT followed by one of these.
_SEPARATORS = ("_", ".", " ")


def _belongs(filename: str, name: str) -> bool:
    """Does this file belong to `name`, by exact-name-plus-separator?

    Accepted:
      <name>_<hash>.<Suffix>            loose Geometry/Texture/Surface
      <name> <Text>_<hash>.Prefab      a prefab root (space separator)
      ... and any of the above + .cid  the GUID sidecar

    Rejected, deliberately: `<name>Something`. That is what makes this safe where
    `startswith(name)` is not -- `GOMP36PH` prefixes all three coach members.
    """
    stem = filename[:-4] if filename.endswith(".cid") else filename
    return stem.startswith(name) and len(stem) > len(name) and stem[len(name)] in _SEPARATORS


def resolve_owner(name: str, root: Path | None = None) -> dict:
    """The exact set of on-disk entries that belong to `name`.

    Returns {"name", "root", "entries": [{"path", "kind", "belongs": [...]}]}
    where `kind` is "dir" (a whole directory owned by the member) or "file".
    Raises OwnershipError if a directory would have to be taken wholesale while
    holding a file that does not provably belong to the member -- that is the
    case where moving it could steal another asset.
    """
    root = Path(root) if root is not None else imported_root()
    if not root.is_dir():
        raise OwnershipError(f"no ImportedData directory at {root}")

    entries: list[dict] = []
    for child in sorted(root.iterdir()):
        if child.is_dir():
            # Two deployment shapes. (a) the directory is named exactly the
            # member (engine style, flat). (b) the directory is the member's
            # import seed and holds a subdirectory named exactly the member
            # (asset-importer style, the coaches).
            owns_whole = child.name == name
            has_member_subdir = (child / name).is_dir()
            if not (owns_whole or has_member_subdir):
                continue
            files = [p for p in child.rglob("*") if p.is_file()]
            foreign = [str(p.relative_to(root)) for p in files
                       if not _belongs(p.name, name)]
            if foreign:
                raise OwnershipError(
                    f"{child} looks like {name}'s deployment but holds files that do "
                    f"not belong to it by exact name: {foreign[:5]}. Refusing to move "
                    f"a directory that may be shared with another asset.")
            entries.append({"path": child.name, "kind": "dir",
                            "belongs": sorted(str(p.relative_to(root)) for p in files)})
        else:
            if _belongs(child.name, name):
                entries.append({"path": child.name, "kind": "file", "belongs": []})
    return {"name": name, "root": str(root), "entries": entries}


def owner_paths(name: str, root: Path | None = None) -> list[Path]:
    """Just the top-level paths of `resolve_owner`, for moving."""
    root = Path(root) if root is not None else imported_root()
    return [root / e["path"] for e in resolve_owner(name, root)["entries"]]


def seed_of(owner: dict) -> str | None:
    """The import seed directory this member lives under, if it uses one.

    The seed is what makes a re-import *override* the deployed asset instead of
    minting a new identity: `AssetImportPipeline.GetPath` builds
    `ImportedData/<seed>/<assetName>/<file>`, and the wiki is explicit that a
    re-import overrides only when "the import seed and naming conventions of all
    files are exactly the same as the previous version". So the seed is read back
    from where the asset actually is -- it is never derived, because deriving it
    wrong is exactly how an asset silently forks.
    """
    for e in owner["entries"]:
        if e["kind"] == "dir" and e["path"] != owner["name"]:
            return e["path"]
    return None


def _entry_file_count(entry: dict) -> int:
    """How many files this entry actually moves.

    A directory entry carries its contents in `belongs`; a loose FILE entry is
    itself the one file and carries an empty `belongs` list. Counting only
    `belongs` under-reported the engine by 20 files (8 in the directory, 20 loose
    beside it), and a under-counted backup is exactly the thing a reader would
    trust to tell them the backup was complete.
    """
    return len(entry["belongs"]) if entry["kind"] == "dir" else 1


def identity_check(name: str, owner: dict) -> list[str]:
    """Preconditions for a re-import that overrides rather than forks."""
    notes: list[str] = []
    seed = seed_of(owner)
    if seed is None:
        notes.append(
            "no seed directory found: this member is deployed flat (engine shape). "
            "Re-import with the bridge `seed` unset, as asset_reimport does.")
    else:
        notes.append(f"seed = {seed!r} (read back from the deployment, not derived); "
                     f"pass this to /import as `seed` so the identity is preserved")
    members = [m for m in FAMILY if m != name and m.startswith(name)]
    if members:
        notes.append(f"WARNING: {name!r} is a prefix of {members}; a prefix sweep would "
                     f"take them. This tool matches exact names only.")
    return notes


# ---------------------------------------------------------------------------
# journal -> restorable mid-run


#: Journal states a NEW backup may overwrite. `moving` is excluded because it is
#: an unfinished run whose evidence is the only way to finish it, and `backed-up`
#: because it still points at a backup directory nothing has consumed.
_REPLACEABLE = ("imported", "restored", "failed")


def journal_path(name: str) -> Path:
    return backup_root() / f"{name}-journal.json"


def _write_journal(j: dict) -> None:
    j["updatedAt"] = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
    p = Path(j["journal"])
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(j, indent=1) + "\n", encoding="utf-8")
    tmp.replace(p)          # atomic: a half-written journal is not a journal


def plan(name: str, root: Path | None = None) -> dict:
    """Everything that *would* happen, with no side effects at all."""
    owner = resolve_owner(name, root)
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    dest = backup_root() / f"{name}-{stamp}"
    return {
        "name": name,
        "importedRoot": owner["root"],
        "seed": seed_of(owner),
        "identity": identity_check(name, owner),
        "backupDir": str(dest),
        "journal": str(journal_path(name)),
        "moves": [{"from": str(Path(owner["root"]) / e["path"]),
                   "to": str(dest / e["path"]), "kind": e["kind"],
                   "fileCount": _entry_file_count(e)} for e in owner["entries"]],
        "ownedFileCount": sum(_entry_file_count(e) for e in owner["entries"]),
        "assetFolder": str(REPO / "ProjectFiles" / name),
        "untouched": [m for m in FAMILY if m != name],
    }


def cmd_plan(args) -> int:
    p = plan(args.name)
    print(json.dumps(p, indent=1))
    if not p["moves"]:
        print(f"\nREFUSING: nothing on disk belongs to {args.name!r} by exact name. "
              f"Nothing to back up means a re-import would be unbacked and "
              f"unverifiable -- stop here.", file=sys.stderr)
        return 1
    return 0


def cmd_backup(args) -> int:
    """Move this member's entries aside, journaling each move before making it."""
    p = plan(args.name)
    if not p["moves"]:
        # "Nothing to move" has two very different causes, and the journal says
        # which: the member was never deployed, or an earlier backup already took
        # it and this run is about to lose the only record of where it went.
        require_clean_journal(args.name)
        print(f"REFUSING: nothing to back up for {args.name!r}", file=sys.stderr)
        return 1
    if not args.yes:
        print(json.dumps(p, indent=1))
        print("\ndry run: pass --yes to perform these moves", file=sys.stderr)
        return 0

    # A backup under a running game races the autosave, and the game re-creates
    # the seed directory it is holding open -- so the journal would describe a
    # tree that changes underneath the moves. Same precondition as import, for
    # the same reason, and it runs before anything is written.
    require_game_stopped("backup")
    require_clean_journal(args.name)
    why = watched_failure(args.name, Path(p["assetFolder"]), Path(p["backupDir"]))
    if why:
        raise SystemExit(f"refusing to backup: {why}")

    dest = Path(p["backupDir"])
    journal = p["journal"]
    j = {"journal": journal, "asset": args.name, "backupDir": str(dest),
         "root": p["importedRoot"], "seed": p["seed"],
         "assetFolder": p["assetFolder"], "ownedFileCount": p["ownedFileCount"],
         "state": "moving", "moves": p["moves"], "done": []}
    _write_journal(j)                     # the journal exists BEFORE the first move
    dest.mkdir(parents=True, exist_ok=True)
    for m in p["moves"]:
        src, dst = Path(m["from"]), Path(m["to"])
        if not src.exists():
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(dst))
        j["done"].append(m["from"])
        _write_journal(j)
    j["state"] = "backed-up"
    _write_journal(j)
    print(f"backed up {len(j['done'])} entr(y/ies) for {args.name} -> {dest}")
    print(f"journal -> {journal}")
    return 0


# ---------------------------------------------------------------------------
# the import step: emit the request, never improvise it


def game_running() -> tuple[bool, str]:
    """Is Cities2.exe up? Used as a fail-closed precondition, not a control.

    Importing while the game holds a prefab is how a half-written deployment
    happens; and a backup taken under a running game races the autosave. This
    only *reports* -- it never starts, stops or kills anything.
    """
    try:
        import testcity
    except Exception as exc:                       # pragma: no cover - import shape
        return False, f"cannot determine (testcity import failed: {exc})"
    try:
        st = testcity.status()
    except Exception as exc:                       # pragma: no cover - env shape
        return False, f"cannot determine (status failed: {exc})"
    return bool(st.get("process")), ""


def watched_failure(name: str, folder: Path, backup: Path | None = None) -> str | None:
    """Reasons the asset folder must not be handed to the importer, or None.

    Two of them are structural, and both have bitten this repo:

    * the folder must live under `ProjectFiles/` in *this* checkout -- an import
      of a path elsewhere is an import of something nobody reviewed;
    * neither the folder nor the deployment may sit inside the game's scanned
      user-data tree, because the importer walks it recursively and a second
      copy of an asset with the same CIDs makes `/prefab/save` write into the
      copy while `ImportedData` keeps the stale values (see `backup_root`).
    """
    try:
        folder.resolve().relative_to((REPO / "ProjectFiles").resolve())
    except ValueError:
        return (f"asset folder {folder} is outside {REPO / 'ProjectFiles'}; "
                f"refusing to import a folder this checkout does not own")
    if not folder.is_dir():
        return f"asset folder missing: {folder}"
    try:
        import testcity
        userdata = testcity.user_data_path().resolve()
    except Exception:
        return None
    for p in (folder.resolve(), (backup or backup_root()).resolve()):
        if userdata in p.parents or p == userdata:
            return (f"{p} is inside the game's user-data directory {userdata}; "
                    f"the importer scans that tree recursively and a duplicate "
                    f"asset there silently absorbs /prefab/save")
    return None


def import_request(name: str) -> dict:
    """The exact argument set for the import, derived from the backup journal.

    This is the fix for a real bug: the previous version called `plan()` a
    second time *after* `backup` had already moved the member out of
    `ImportedData`. `plan()` re-reads the deployment, so on the second call it
    found no seed -- and passed `seed: None`, which deploys a coach under a
    fresh identity while the engine's `m_Carriages` still point at the old
    prefab CIDs. Everything reports success and the train loses its coaches.

    So the seed, the root and the asset folder are read from the journal the
    backup wrote *before* it moved anything. Nothing here is re-derived from a
    filesystem that the backup has already changed.
    """
    journal = journal_path(name)
    if not journal.exists():
        raise SystemExit(
            f"no journal for {name}: run `backup` first. Importing without a "
            f"journal is importing without a backup (looked for {journal})")
    j = json.loads(journal.read_text(encoding="utf-8"))
    if j.get("state") not in ("backed-up", "imported"):
        raise SystemExit(
            f"journal for {name} is in state {j.get('state')!r}; only a completed "
            f"backup may be imported over. Restore or finish the backup first.")
    if "seed" not in j:
        raise SystemExit(
            f"journal for {name} predates seed recording and cannot prove the seed; "
            f"re-run `backup` so the seed is captured, then import")

    # Fail closed if anything the journal moved is back on disk. That means the
    # game was restarted (it re-creates its own files) or a restore ran; either
    # way the journal no longer describes the tree, and moving on top of it
    # would destroy whatever is there now.
    reappeared = [m["from"] for m in j["moves"] if Path(m["from"]).exists()]
    if reappeared:
        raise SystemExit(
            "refusing to import: these journaled entries are present again, so the "
            "journal no longer describes the tree: " + ", ".join(reappeared[:5]) +
            " -- restore from the backup and start over")
    missing = [m["to"] for m in j["moves"] if not Path(m["to"]).exists()]
    if missing:
        raise SystemExit(
            "refusing to import: the backup is incomplete, these journaled backups "
            "are absent: " + ", ".join(missing[:5]) + " -- the backup did not finish")

    folder = Path(j.get("assetFolder") or (REPO / "ProjectFiles" / name))
    why = watched_failure(name, folder)
    if why:
        raise SystemExit(f"refusing to import: {why}")

    return {
        "seed": j["seed"],
        "assetFolder": str(folder),
        "projectRoot": str(REPO / "ProjectFiles"),
        "preset": j.get("preset") or "ExistingPrefab",
        "template": j.get("template") or "NA_TrainPassengerCar01",
    }


def require_game_stopped(action: str = "import") -> None:
    """Fail closed unless Cities2.exe is provably not running.

    Kept out of `import_request()` on purpose: deriving the request is a pure
    read of the journal and should stay testable without mocking a process. This
    is the precondition for *acting* on it, so it runs last -- after the review
    errors a human needs to see (a contradicted seed, a folder outside the
    checkout) have already been reported.

    It guards **every** mutation, not just the import. A backup under a running
    game races the autosave and the game re-creates the seed directory it holds
    open; a restore under one moves files into a tree the game is writing. The
    caller passes `action` only so the message names the step it refused.
    """
    live, note = game_running()
    if live:
        raise SystemExit(
            f"refusing to {action}: Cities2.exe is running. The importer writes into "
            f"the live user-data tree that the game is holding open, and the run is "
            f"not observable afterwards")
    if note:
        # "Cannot tell" is not "stopped". A backup taken under a running game races
        # the autosave and an import under one writes into a live tree, so an
        # unknown process state fails closed like a running one.
        raise SystemExit(
            f"refusing to {action}: cannot prove Cities2.exe is stopped ({note}). "
            f"Resolve the process check, then retry")


def require_clean_journal(name: str) -> None:
    """Refuse to overwrite a journal that records unfinished or foreign work.

    A journal is the ONLY record of where a member's files went. Overwriting one
    that says `moving` throws away the evidence needed to finish a half-completed
    backup, and overwriting one that belongs to a different asset (or a different
    deployment root) mixes two operations into one file -- after which `restore`
    reconciles the wrong tree. Both are refused rather than repaired: a stale
    journal is a thing to inspect by hand, not to clobber.
    """
    journal = journal_path(name)
    if not journal.exists():
        return
    try:
        j = json.loads(journal.read_text(encoding="utf-8"))
    except Exception as exc:
        raise SystemExit(
            f"refusing to overwrite {journal}: it is unreadable ({exc}). Inspect it "
            f"by hand -- it is the only record of where this member's files went")
    state = j.get("state")
    if state == "moving":
        raise SystemExit(
            f"refusing to start a new backup: {journal} records an UNFINISHED backup "
            f"(state 'moving', {len(j.get('done') or [])} of "
            f"{len(j.get('moves') or [])} entries journaled). Run `restore` to put it "
            f"back, or inspect the journal and the backup directory by hand")
    if j.get("asset") not in (None, name):
        raise SystemExit(
            f"refusing to overwrite {journal}: it records asset {j.get('asset')!r}, "
            f"not {name!r}")
    if j.get("root") and Path(j["root"]).resolve() != imported_root().resolve():
        raise SystemExit(
            f"refusing to overwrite {journal}: it records deployment root "
            f"{j['root']!r}, not {str(imported_root())!r}")
    if state not in _REPLACEABLE:
        # `backed-up` means this journal still points at a backup that no import
        # has consumed. Overwriting it orphans that directory -- the files are
        # still on disk, but nothing records which member they belong to.
        raise SystemExit(
            f"refusing to overwrite {journal}: it is in state {state!r} and still "
            f"points at the backup {j.get('backupDir')!r}. Run `import` if that "
            f"backup was taken for a re-import, or `restore` to put it back; "
            f"otherwise inspect the journal and the backup by hand")


def template_for(name: str) -> str:
    """The import template a member must use, per its prefab class.

    A `MultipleUnitTrainFrontPrefab` (the engine) is not a
    `MultipleUnitTrainCarPrefab` (the three coaches). Handing the car template to
    the engine -- or the engine template to a coach -- re-imports the member
    against the wrong base class, and `/prefab/set` cannot fix that afterwards:
    it changes fields on the object that exists, never its class. The only repair
    is another import, so the template is chosen from the member, not defaulted.
    """
    if name == "GOMP36PH":
        return "NA_TrainPassengerEngine01"
    return "NA_TrainPassengerCar01"


def preset_for(name: str) -> str:
    """`ExistingPrefab` keeps the member's CIDs; a fresh preset forks the asset."""
    return "ExistingPrefab"


def cmd_import(args) -> int:
    """Emit the import request for review. Never drives the bridge.

    The default -- and only -- behaviour is to print the exact argument set and
    write it beside the journal, because the parent lane performs imports through
    the devkit `cs2_asset_import` tool.

    There is deliberately no `--post`. This command WRITES A FILE -- it does not
    move bytes into the game, so it needs no process precondition and can run at
    any time. The import that consumes the request is `cs2_asset_import`, which
    needs a RUNNING game because the importer is in-process; that is the parent's
    step, not this tool's. A `--post` here could only ever fire while the game is
    up, which is the one state in which every other verb in this file refuses to
    run -- so it would be the single exception to the tool's own safety rule.
    """
    req = import_request(args.name)
    if args.seed is not None and args.seed != req["seed"]:
        raise SystemExit(
            f"--seed {args.seed!r} contradicts the journal's recorded seed "
            f"{req['seed']!r}. The journal is the evidence of where the deployment "
            f"actually is; a different seed forks the asset. Re-backup to change it.")
    expected_template = template_for(args.name)
    if args.template is not None and args.template != expected_template:
        raise SystemExit(
            f"--template {args.template!r} is not {args.name!r}'s template. "
            f"{args.name} deploys as a different prefab class and needs "
            f"{expected_template!r}; importing against the wrong template re-bases "
            f"the class and `/prefab/set` cannot undo that. Omit --template to use "
            f"the correct one.")
    req["preset"] = args.preset or preset_for(args.name)
    req["template"] = expected_template
    # No `require_game_stopped` here, and that is a decision rather than an
    # oversight: this writes one JSON file beside the journal and touches nothing
    # the game reads. The import that consumes it is a different process state
    # entirely -- `cs2_asset_import` needs the game RUNNING -- so requiring
    # "stopped" at this point would make the request impossible to generate at
    # the only moment it is wanted, and would tempt a caller to disable the check.

    out = journal_path(args.name).with_name(f"{args.name}-import-request.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(req, indent=1) + "\n", encoding="utf-8")
    print(json.dumps(req, indent=1))
    print(f"\nwritten to {out}", file=sys.stderr)
    print(f"\nHand these arguments to cs2_asset_import. This tool does not post: "
          f"an import is only safe with the game stopped and the bridge down.",
          file=sys.stderr)
    return 0


def cmd_restore(args) -> int:
    """Put the newest backup back, driven by the journal, idempotently.

    Idempotent is the requirement: this may be run after a crash mid-backup, so
    it re-reads the journal and reconciles rather than assuming a clean state.
    It never deletes -- a live file that the backup also holds is moved aside to
    `<name>-<stamp>-superseded/`, so a failed attempt survives as evidence.

    Restoring is a *write into the live deployment*, so it re-proves three things
    the journal cannot be trusted to still mean: the game is stopped, the backup
    directory is the one this tool owns and is OUTSIDE the game's scanned tree,
    and every entry it puts back belongs to this member by exact name.
    """
    journal = journal_path(args.name)
    if not journal.exists():
        raise SystemExit(f"no journal for {args.name}: nothing recorded to restore "
                         f"(looked for {journal})")
    j = json.loads(journal.read_text(encoding="utf-8"))
    if j.get("asset") not in (None, args.name):
        raise SystemExit(f"journal {journal} records asset {j.get('asset')!r}, "
                         f"not {args.name!r}; refusing to restore someone else's files")
    if not args.yes:
        print(json.dumps(j, indent=1))
        print("\ndry run: pass --yes to restore from the journal", file=sys.stderr)
        return 0

    require_game_stopped("restore")
    require_restorable(args.name, j)
    # Refused BEFORE the first move: an unaccounted file means the journal is not
    # the whole record, and a partial restore of a tree nobody understands is how
    # a deployment ends up half of one member and half of another.
    require_nothing_unlisted(args.name, j, Path(j["backupDir"]))

    dest = Path(j["backupDir"])
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    aside = backup_root() / f"{args.name}-{stamp}-superseded"
    restored, skipped = 0, 0
    for m in j["moves"]:
        src, dst = Path(m["from"]), Path(m["to"])
        # Put nothing back that this member does not own, even if the journal
        # says to: `require_restorable` proves the SHAPE of every move, but only
        # this proves the NAME. A journal written by an earlier run can be stale,
        # and one edited by hand must not be able to write a neighbour's file into
        # this member's deployment. A top-level entry is legal when it is the
        # member itself, a loose file it owns by exact name (engine shape), or the
        # seed directory the journal recorded (coach shape, member nested inside).
        entry = Path(m["to"]).name
        if not (entry == args.name or _belongs(entry, args.name)
                or (j.get("seed") and entry == j["seed"])):
            raise SystemExit(
                f"refusing to restore {m['to']}: {entry!r} is neither {args.name!r}, "
                f"nor a file it owns by exact name, nor the seed {j.get('seed')!r} "
                f"the journal recorded. The journal may be stale or edited")
        if not dst.exists():
            skipped += 1                       # never backed up: nothing to put back
            continue
        if src.exists():
            aside.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src), str(aside / src.name))
            print(f"  superseded current {src.name} -> {aside}")
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(dst), str(src))
        restored += 1
        print(f"  restored {src.name}")

    j["state"] = "restored"
    _write_journal(j)
    print(f"restored {restored} entr(y/ies), {skipped} never moved; "
          f"the game must be restarted before it sees these files")
    return 0


def _seed_is_plausible(seed: str | None) -> str | None:
    """Why this seed may not be used, or None.

    A seed is an arbitrary import-grouping string, so this does NOT enumerate
    legal ones -- and it deliberately does not look at `Saves/` either. An earlier
    version rejected a seed whose name matched an operator save directory, which
    was a check that could never fire on the thing it claimed to protect:
    `ImportedData/<seed>` and `Saves/<steamid>/<city>` have no path relationship,
    so a seed called "DemoCity" writes nothing near a city. Probing that
    directory only taught the check to read the operator's saves.

    What is left is the shape rule, which is the one that can actually go wrong: a
    seed is used as a single path component, so a separator or a parent reference
    would let an import write outside `ImportedData`.
    """
    if seed is None:
        return None
    if not isinstance(seed, str):
        return f"seed {seed!r} is not a string"
    if seed in ("", ".", "..") or "/" in seed or "\\" in seed:
        return (f"seed {seed!r} is not a single path component; the importer "
                f"builds ImportedData/<seed>/<asset> and a separator would write "
                f"outside that tree")
    return None


def _seed_matches_the_moves(j: dict, name: str) -> str | None:
    """Does the journal's `seed` name the directory its own moves move?

    The stronger check (`_seed_ownership`) reads the backup's contents, but the
    seed directory may already be gone from the backup -- and a journal is still
    allowed to be checked before it is trusted. So this compares the seed against
    the archived entries instead: for a member that deploys inside a seed, the
    seed-named move must carry the seed's name, and no other member's seed may
    appear. A journal edited to point at a sibling's seed fails here even when the
    backup holds nothing yet.
    """
    seed = j.get("seed")
    if not seed:
        return None
    dirs = [Path(m["to"]).name for m in (j.get("moves") or []) if m.get("kind") == "dir"]
    if dirs and seed not in dirs:
        return (f"the journal records seed {seed!r} but its moves archive "
                f"{dirs}; the seed and the archived entries disagree, so this "
                f"journal cannot say which member it holds")
    for other in FAMILY:
        if other == name:
            continue
        if other in dirs:
            return (f"the journal archives {other}'s seed directory for {name}. "
                    f"Restoring it would write another train's files into this "
                    f"deployment")
    return None


def _seed_ownership(seed: str, backup_dir: Path, name: str) -> str | None:
    """Does the backup hold THIS member and nothing else?

    The journal is data on disk, so its `seed` field may be stale or edited, and
    the shape checks cannot tell `gomp36ph_coach` from `gomp36ph_cab` -- both are
    one component with no separator. Identity has to come from the contents.

    EVERY file is checked, not just until the first one matches. Returning at the
    first good file would accept a backup holding this member's geometry plus a
    sibling's texture, and a mixed backup restored under one journal silently
    writes another train's files into this deployment -- which is the exact
    failure the parent named. So: at least one file, every file named for this
    member, and no links anywhere in the tree.
    """
    d = backup_dir if backup_dir.is_dir() else None
    if d is None:
        return None
    # No files at all means either a partial backup that never got as far as the
    # move, or a restore that already put everything back. Neither is evidence of
    # the wrong member, so neither is refused -- `cmd_restore` reconciles by
    # skipping entries whose backup is gone, which is what makes it idempotent.
    files = [f for f in sorted(d.rglob("*")) if f.is_file() and not f.name.endswith(".tmp")]
    if not files:
        return None

    links = _links_under(d)
    if links:
        return (f"the backup {str(backup_dir)!r} contains a link ({links[0]!r}). A "
                f"restore must never write through one, so the tree is refused "
                f"rather than resolved")

    foreign, sibling, anonymous = [], [], []
    for f in files:
        stem = f.name[:-4] if f.name.endswith(".cid") else f.name
        base = stem.split("_")[0].split(" ")[0]
        if base == name:
            continue
        # EXACT match against a sibling, never a prefix test: `GOMP36PH` is a
        # prefix of `GOMP36PHCab`, so `startswith` would attribute a cab's file
        # to the engine -- the very sweep this whole module exists to avoid.
        if base in FAMILY:
            sibling.append((base, str(f.relative_to(d))))
        else:
            anonymous.append(str(f.relative_to(d)))

    if sibling:
        other, rel = sibling[0]
        return (f"the backup {str(backup_dir)!r} holds {rel!r}, which belongs to "
                f"{other}, not {name}. The journal is for the wrong member; "
                f"restoring it would write another train's files into this "
                f"deployment")
    if anonymous:
        return (f"the backup {str(backup_dir)!r} holds {anonymous[0]!r}, which is "
                f"not named for {name}. A backup that is only partly this member's "
                f"cannot be restored without guessing what the rest is")
    return None


def _is_link(path: Path) -> bool:
    """Is this a symlink or a junction?

    A restore must never follow one. A link inside the backup could point at the
    operator's saves, and a link in the deployment could make "restore" write
    through it to somewhere the journal never named -- so both sides are checked
    and either is refused rather than resolved.
    """
    try:
        if path.is_symlink():
            return True
    except OSError:
        return True
    isjunction = getattr(os.path, "isjunction", None)
    if isjunction is not None:
        try:
            return bool(isjunction(path))
        except OSError:
            return True
    return False


def _links_under(root: Path) -> list[str]:
    """Every symlink/junction at or below `root`, as paths relative to it."""
    if not root.is_dir():
        return []
    found = []
    for p in [root, *sorted(root.rglob("*"))]:
        if _is_link(p):
            # `as_posix` so a report reads the same on Windows and POSIX -- the
            # messages are copied into a review, and a path with backslashes in it
            # stops being greppable against the journal's own forward-slash form.
            found.append("." if p == root else p.relative_to(root).as_posix())
    return found


def _must_be_direct_child(path: Path, parent: Path, what: str) -> None:
    """`path` must be exactly `parent/<one component>` -- not nested, not elsewhere."""
    try:
        rel = path.resolve().relative_to(parent.resolve())
    except (ValueError, OSError):
        raise SystemExit(f"refusing to restore: {what} {str(path)!r} is not inside "
                         f"{str(parent)!r}")
    if len(rel.parts) != 1:
        raise SystemExit(
            f"refusing to restore: {what} {str(path)!r} is {len(rel.parts)} levels "
            f"below {str(parent)!r}; a deployment entry is a DIRECT child")


def planned_files(j: dict, dest: Path) -> dict:
    """Every backup file the journal's moves account for, keyed by relative path.

    The journal's own `fileCount` fields are not trusted -- a journal written by an
    older build records 0 for a loose file and 8 `ownedFileCount` where the engine
    has 28 files. So the set is derived by ENUMERATING the moves: a directory move
    accounts for every file below it in the backup (recursively, because the
    importer nests `<seed>/<name>/...`), and a file move accounts for exactly one.
    That is what makes 21 engine moves add up to 28 files.

    A move whose backup entry is gone accounts for nothing: the entry was never
    moved or was already restored, which is the normal idempotent case.
    """
    planned: dict[str, Path] = {}
    for m in j.get("moves") or []:
        dst = dest / Path(m["to"]).name
        if not dst.exists():
            continue
        if Path(m["to"]).name == Path(m["from"]).name and dst.is_file():
            planned[Path(m["to"]).name] = dst
        elif dst.is_dir():
            for f in sorted(dst.rglob("*")):
                if f.is_file() and not f.name.endswith(".tmp"):
                    planned[str(f.relative_to(dest))] = f
        elif dst.is_file():
            planned[Path(m["to"]).name] = dst
    return planned


def require_nothing_unlisted(name: str, j: dict, dest: Path) -> int:
    """Refuse a backup holding files the journal does not account for.

    An earlier version of this command *restored* such files ("restored unlisted
    ...") on the theory that a stranded file is a lost file. That is the wrong
    trade: the journal is supposed to be the complete record of a backup, and a
    file nobody recorded could be anything -- another member's texture, a leftover
    from an abandoned run, someone's hand copy. Moving it into the deployment on a
    guess is worse than leaving it in the backup, where it is inert and visible.

    So this runs BEFORE any move and refuses the whole restore instead of doing
    part of it: the caller gets a list of what it could not account for and both
    trees untouched.
    """
    planned = planned_files(j, dest)
    have = {str(f.relative_to(dest)): f for f in sorted(dest.rglob("*"))
            if f.is_file() and not f.name.endswith(".tmp")}
    extra = sorted(set(have) - set(planned))
    if extra:
        shown = ", ".join(repr(e) for e in extra[:5])
        more = "" if len(extra) <= 5 else f" (+{len(extra) - 5} more)"
        raise SystemExit(
            f"refusing to restore {name}: the backup {str(dest)!r} holds "
            f"{len(extra)} file(s) the journal's moves do not account for: "
            f"{shown}{more}. Nothing was moved. A journal that does not list the "
            f"whole backup cannot be used to put it back -- inspect the journal, "
            f"or restore fewer entries by hand")
    return len(planned)


def require_restorable(name: str, j: dict) -> None:
    """Prove the journal describes a backup this tool may write back.

    This used to reject any path inside the game's user-data directory, which made
    it reject `imported_root()` itself -- and `imported_root()` is ALWAYS
    `<userdata>/ImportedData`, so no real restore could ever run. The thing that
    must never be inside the scanned tree is the BACKUP (a duplicate asset there
    silently absorbs `/prefab/save`); the deployment is inside it by definition.

    So the three checks are now:

    * the backup directory is a direct child of `backup_root()` and is NOT inside
      the game's user-data tree;
    * every move is deployment-root/<one component> -> backupDir/<same basename>,
      so nothing can be written to an arbitrary depth or to a renamed path;
    * the journal's asset, seed and root agree with what is recorded, and the seed
      is a single plausible path component.
    """
    dest = Path(j.get("backupDir") or "")
    root = backup_root().resolve()
    try:
        dest.resolve().relative_to(root)
    except (ValueError, OSError):
        raise SystemExit(
            f"refusing to restore: journal backupDir {j.get('backupDir')!r} is not "
            f"under {root}. This tool only restores backups it created")
    _must_be_direct_child(dest, root, "backup directory")

    try:
        import testcity
        userdata = testcity.user_data_path().resolve()
    except Exception:
        userdata = None
    if userdata is not None:
        d = dest.resolve()
        if d == userdata or userdata in d.parents:
            raise SystemExit(
                f"refusing to restore: the backup directory {d} is inside the game's "
                f"scanned user-data directory {userdata}. A second copy of the asset "
                f"there silently absorbs /prefab/save. Move the backup outside it")

    recorded_root = j.get("root")
    if recorded_root and Path(recorded_root).resolve() != imported_root().resolve():
        raise SystemExit(
            f"refusing to restore: journal records deployment root {recorded_root!r}, "
            f"not {str(imported_root())!r}")
    why_not = _seed_is_plausible(j.get("seed"))
    if why_not:
        raise SystemExit(f"refusing to restore: {why_not}")
    why_not = _seed_matches_the_moves(j, name) or _seed_ownership(j.get("seed"), dest, name)
    if why_not:
        raise SystemExit(f"refusing to restore: {why_not}")

    live = imported_root()
    for m in j.get("moves") or []:
        src = Path(m["from"])
        _must_be_direct_child(src, live, f"restore source for {Path(m['to']).name!r}")
        dst = Path(m["to"])
        _must_be_direct_child(dst, dest, f"restore backup for {src.name!r}")
        if src.name != dst.name:
            raise SystemExit(
                f"refusing to restore: the journal would rename {dst.name!r} to "
                f"{src.name!r}. A restore puts a file back under its own name")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p, name_default="GOMP36PHCoach"):
        p.add_argument("--name", default=name_default, choices=list(FAMILY))
        p.add_argument("--yes", action="store_true", help="perform the action (default: dry run)")

    p_plan = sub.add_parser("plan")
    common(p_plan)
    for cmd in ("backup", "import", "restore"):
        p = sub.add_parser(cmd)
        common(p)
        if cmd == "import":
            p.add_argument("--seed", default=None,
                           help="must agree with the journal; a different seed forks "
                                "the asset and is refused")
            p.add_argument("--preset", default=None,
                           help="import preset; defaults to ExistingPrefab, which "
                                "preserves the member's CIDs")
            p.add_argument("--template", default=None,
                           help="must match the member's prefab class; omit to use "
                                "the correct one (engine vs car)")

    args = ap.parse_args(argv)
    return {"plan": cmd_plan, "backup": cmd_backup, "import": cmd_import,
            "restore": cmd_restore}[args.cmd](args)


if __name__ == "__main__":
    raise SystemExit(main())
