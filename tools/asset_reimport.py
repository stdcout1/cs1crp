#!/usr/bin/env python3
"""Re-import a ported asset folder into CS2, then replay what the import wipes.

Why this exists
---------------
The importer only sees the files that exist at import time. `ProjectFiles/GOMP36PH/
GOMP36PH_LOD2.fbx` was authored seven hours AFTER the deployed `GOMP36PH` was
imported, so the live engine mesh's `LodProperties.m_LodMeshes` has one entry and
the authored LOD2 is dead weight on disk. Adding the file is not enough: the
folder has to be imported again.

Re-importing is destructive in a way that is easy to under-estimate. The import
replaces every asset in the folder, so it resets, with no error and no prompt:

  * `ProceduralAnimationProperties.m_Bones[].m_Type` back to `None` on every LOD
    mesh (the importer does not carry roles over),
  * the vehicle stats (`m_MaxSpeed`, `m_EnergyType`, ...) back to the template's
    320 km/h electric figures,
  * `m_Carriages` back to the template's single vanilla car entry.

And the bridge refuses the re-import while the session holds the assets
(`StartImport` -> `ImportTargetInUse`, Bridge.cs:809), so the game has to be
stopped first. This tool is that sequence, written down once:

    record -> stop -> backup -> boot -> import -> replay -> verify

Every step is a subcommand so a failure can be resumed rather than restarted,
and `run` executes the whole thing and **restores the backup** if verification
fails, so the tree is never left half-migrated.

The replay source is `ports/<NAME>.state.json`, written by `record` from the LIVE
prefab before anything is touched. Restoring is therefore a replay of recorded
values, not a re-derivation from the FBX -- which is the difference between
"the roles are right" and "the roles are what they were".

Usage
-----
    python tools/asset_reimport.py record  --name GOMP36PH
    python tools/asset_reimport.py run     --name GOMP36PH
    python tools/asset_reimport.py verify  --name GOMP36PH
    python tools/asset_reimport.py restore --name GOMP36PH   # undo the last backup

`record` needs the game up and the asset loaded; `stop`, `backup`, `boot`,
`import`, `replay` and `verify` are all driven by it in order.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
sys.path.insert(0, str(HERE))

import testcity  # noqa: E402  (same directory, and it owns the user-data path)

BRIDGE = os.environ.get("CS2_BRIDGE_BASE", "http://127.0.0.1:8787")
PORTS = REPO / "ports"


# ---------------------------------------------------------------------------
# bridge client
# ---------------------------------------------------------------------------

def post(route: str, payload: dict, timeout: float = 180.0) -> dict:
    """POST JSON to the bridge and return the decoded envelope."""
    req = urllib.request.Request(
        BRIDGE + route,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def bridge_alive(timeout: float = 3.0) -> bool:
    try:
        return bool(post("/health", {}, timeout=timeout).get("data", {}).get("ok"))
    except Exception:
        return False


def prefab(name: str, depth: int = 6) -> dict:
    env = post("/prefab", {"prefab": name, "depth": depth})
    if not env.get("ok"):
        raise SystemExit(f"/prefab {name}: {env.get('error')}")
    return env["data"]


def ecs(prefab_name: str, buffers: list[str]) -> dict:
    env = post("/prefab/ecs", {"prefab": prefab_name, "buffers": buffers})
    if not env.get("ok"):
        raise SystemExit(f"/prefab/ecs {prefab_name}: {env.get('error')}")
    return env["data"]


# ---------------------------------------------------------------------------
# extraction helpers: live prefab -> the small shape worth recording
# ---------------------------------------------------------------------------

def _component(pref: dict, type_name: str) -> dict | None:
    for c in pref.get("components") or []:
        if c.get("type") == type_name:
            return c.get("fields") or {}
    return None


def bone_roles(pref: dict) -> list[dict]:
    """The four fields that matter, per bone: name, role, position, parent."""
    fields = _component(pref, "ProceduralAnimationProperties")
    if fields is None:
        return []
    return [
        {"name": b.get("name"), "m_Type": b.get("m_Type"),
         "position": b.get("position"), "m_ParentId": b.get("m_ParentId")}
        for b in fields.get("m_Bones") or []
    ]


def lod_entries(pref: dict) -> list[dict]:
    """One entry per LOD level the live mesh actually carries."""
    fields = _component(pref, "LodProperties")
    if fields is None:
        return []
    keep = ("m_IndexCount", "m_VertexCount", "m_MeshCount", "m_IsImpostor", "m_SurfaceArea")
    out = []
    for m in fields.get("m_LodMeshes") or []:
        out.append({k: m.get(k) for k in keep if not isinstance(m.get(k), dict)})
    return out


def state_path(name: str) -> Path:
    return PORTS / f"{name}.state.json"


def load_state(name: str) -> dict:
    p = state_path(name)
    if not p.exists():
        raise SystemExit(
            f"no recorded state at {p}. Run `record --name {name}` while the asset is "
            f"loaded and correct: after a re-import the live prefab no longer shows what "
            f"it was before, so recording late records the wrong thing.")
    return json.loads(p.read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# subcommands
# ---------------------------------------------------------------------------

def cmd_record(args) -> int:
    """Read the live prefab and write ports/<NAME>.state.json.

    This is the step that must happen BEFORE the wipe. It records only what the
    import resets: bone roles per mesh, the vehicle stats, and m_Carriages. It
    also inventories the on-disk ImportedData entries so a later restore can be
    checked file for file.
    """
    name = args.name
    if not bridge_alive():
        raise SystemExit("Cs2Bridge is not answering; the game must be up with the asset loaded")
    world = post("/world", {}).get("data", {})
    print(f"world: mode={world.get('gameMode')} inCity={world.get('hasWorld')}")

    engine = prefab(name, depth=6)
    pf = engine.get("prefabFields") or {}
    stats = {k: pf.get(k) for k in ("m_MaxSpeed", "m_EnergyType", "m_Acceleration", "m_Braking")}

    # The live inline carriage graph has no name on it (the engine inlines the coach
    # prefab), so resolve each entry's prefab from the ECS buffer instead: the
    # VehicleCarriageElement buffer carries a PrefabRef, and that entity's prefab
    # name is the carriage's real name.
    carriages_ecs = ecs(name, ["VehicleCarriageElement"])["buffers"]["VehicleCarriageElement"]
    index_to_name = {}
    carriages = []
    for i, c in enumerate(pf.get("m_Carriages") or []):
        idx = carriages_ecs[i]["m_Prefab"]["Index"] if i < len(carriages_ecs) else None
        if idx is not None and idx not in index_to_name:
            index_to_name[idx] = _prefab_name_of_entity(idx, name)
        carriages.append({
            "m_Carriage": index_to_name.get(idx),
            "m_MinCount": c.get("m_MinCount"), "m_MaxCount": c.get("m_MaxCount"),
            "m_Direction": c.get("m_Direction"),
            "evidence": f"ECS VehicleCarriageElement[{i}].m_Prefab.Index={idx}",
        })

    meshes = {}
    for mesh_name in (f"{name} Mesh", f"{name}_LOD1 Mesh", f"{name}_LOD2 Mesh"):
        try:
            m = prefab(mesh_name, depth=6)
        except SystemExit:
            continue  # LOD2 mesh only exists after the re-import
        mf = m.get("prefabFields") or {}
        meshes[mesh_name] = {
            "boneRoles": bone_roles(m),
            "lodMeshEntries": lod_entries(m),
            "m_IndexCount": mf.get("m_IndexCount"),
            "m_VertexCount": mf.get("m_VertexCount"),
        }

    state = {
        "_why": ("Recorded live state BEFORE the re-import. The re-import resets bone roles, "
                 "stats and m_Carriages; this file is the replay source, so restoring is a "
                 "replay and not a re-derivation."),
        "recordedAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "asset": name,
        "assetFolder": str(asset_folder(name)),
        "preset": args.preset,
        "template": args.template,
        "enginePrefab": {
            "name": name,
            "prefabType": engine.get("prefabType"),
            "stats": stats,
            "m_AddReversedEndCarriage": pf.get("m_AddReversedEndCarriage"),
            "m_MinMultipleUnitCount": pf.get("m_MinMultipleUnitCount"),
            "m_MaxMultipleUnitCount": pf.get("m_MaxMultipleUnitCount"),
            "m_TrackType": pf.get("m_TrackType"),
            "m_Carriages": carriages,
            "ecsCarriageElementsRaw": carriages_ecs,
        },
        "meshes": meshes,
        "preImportImportedData": inventory(name),
    }
    PORTS.mkdir(exist_ok=True)
    state_path(name).write_text(json.dumps(state, indent=1) + "\n", encoding="utf-8")
    print(f"recorded -> {state_path(name)}")
    print(f"  stats      {stats}")
    print(f"  carriages  {[(c['m_Carriage'], c['m_MinCount'], c['m_MaxCount']) for c in carriages]}")
    for k, v in meshes.items():
        print(f"  {k}: roles={[(b['name'], b['m_Type']) for b in v['boneRoles']]} "
              f"lods={len(v['lodMeshEntries'])}")
    return 0


def _prefab_name_of_entity(entity_index: int, engine_name: str) -> str | None:
    """Name the prefab an entity index belongs to, using /prefabs' own naming.

    There is no route that maps an entity index to a prefab name directly, but
    every carriage is a prefab in the user database, so probe the candidates that
    matter for this asset: the coach/cab/bikecoach siblings. Falling back to None
    is honest -- a None name is caught by `verify`.
    """
    for candidate in (f"{engine_name}Coach", f"{engine_name}Cab", f"{engine_name}BikeCoach"):
        try:
            env = post("/prefab/ecs", {"prefab": candidate, "buffers": []})
        except Exception:
            continue
        if env.get("ok") and env["data"].get("entity") == entity_index:
            return candidate
    return None


def inventory(name: str) -> dict:
    """Every on-disk ImportedData entry belonging to this asset, with its GUID."""
    root = testcity.user_data_path() / "ImportedData"
    out: dict[str, dict] = {}
    if not root.is_dir():
        return out
    for entry in sorted(os.listdir(root)):
        if not entry.startswith(name):  # case-sensitive: the coach dirs are lowercase
            continue
        p = root / entry
        if p.is_dir():
            for f in sorted(p.iterdir()):
                out[f"{entry}/{f.name}"] = {"bytes": f.stat().st_size}
                if f.suffix == ".cid":
                    out.setdefault(f"{entry}/{f.name[:-4]}", {})["cid"] = f.read_text().strip()
        else:
            out[entry] = {"bytes": p.stat().st_size}
            if p.suffix == ".cid":
                out.setdefault(entry[:-4], {})["cid"] = p.read_text().strip()
    # Fold the `.cid` values onto their base entries and drop the sidecars.
    for key in [k for k in out if k.endswith(".cid")]:
        out.pop(key, None)
    return out


def asset_folder(name: str) -> Path:
    return REPO / "ProjectFiles" / name


def backup_root() -> Path:
    return testcity.user_data_path() / "ImportedData"


def backup_dir() -> Path:
    """Where backups live -- deliberately NOT under the game's user-data dir.

    The game scans its user-data directory RECURSIVELY for assets, so a backup
    written to `<userdata>/ImportedDataBackups/` is discovered as a second copy of
    the asset with the SAME CIDs. The asset database then has two files claiming
    each CID, and the copy it happened to register last wins. Observed live: a
    `/prefab/save` reported
        path: .../ImportedDataBackups/GOMP36PH-20261214-015140/GOMP36PH/...Prefab
    and wrote every replayed bone role and stat into the BACKUP while the
    ImportedData files on disk stayed at their pre-import values. That is a
    failure mode where every step reports success and nothing takes effect.

    Backups are a dev-tool artifact, not game content, so they belong outside the
    scanned tree. CS1CRP_BACKUPS overrides for tests and odd installs.
    """
    override = os.environ.get("CS1CRP_BACKUPS")
    if override:
        return Path(override)
    return Path(__file__).resolve().parent.parent / "out" / "imported-backups"


def backups(name: str) -> list[Path]:
    """Timestamped backups of this asset, newest last."""
    root = backup_dir()
    if not root.is_dir():
        return []
    return sorted(p for p in root.iterdir() if p.is_dir() and p.name.startswith(name + "-"))


def cmd_stop(args) -> int:
    """Stop the game: polite close, grace, then force. Same two stages as cs2_game_stop.

    The polite stage is what lets the game run its own shutdown; the forced stage
    exists for a session that is wedged behind a modal dialog (which is exactly
    the state a failed double import leaves behind).
    """
    st = testcity.status()
    if not st.get("process"):
        print("Cities2.exe is not running")
        return 0
    pid = _game_pid()
    if pid is None:
        print("Cities2.exe is running but tasklist did not report a pid")
        return 1
    print(f"stopping pid {pid}: polite close")
    subprocess.run(["taskkill", "/PID", str(pid)], capture_output=True, text=True)
    deadline = time.time() + args.grace
    while time.time() < deadline:
        if not testcity.status().get("process"):
            print("stopped on request")
            return 0
        time.sleep(1)
    print(f"polite close did not finish in {args.grace}s: forcing")
    subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True, text=True)
    time.sleep(2)
    if testcity.status().get("process"):
        raise SystemExit("Cities2.exe survived a polite close and a forced kill")
    print("stopped (forced)")
    return 0


def _game_pid() -> int | None:
    ps = subprocess.run(["tasklist", "/FI", "IMAGENAME eq Cities2.exe", "/NH", "/FO", "CSV"],
                        capture_output=True, text=True)
    for line in ps.stdout.splitlines():
        parts = [p.strip('"') for p in line.split('","')]
        if parts and parts[0].strip('"') == "Cities2.exe":
            try:
                return int(parts[1])
            except (IndexError, ValueError):
                return None
    return None


def cmd_backup(args) -> int:
    """Move this asset's ImportedData entries aside, into a timestamped directory.

    Case-sensitive prefix match on purpose: `ImportedData/GOMP36PH*` must not
    take the lowercase `gomp36ph_coach/`, `gomp36ph_cab/` and `gomp36ph_bikecoach/`
    directories with it -- those are different assets (the coaches the engine's
    m_Carriages points at), and moving them would break the engine's carriages.
    """
    name = args.name
    root = backup_root()
    if not root.is_dir():
        raise SystemExit(f"no ImportedData at {root}")
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    dest = backup_dir() / f"{name}-{stamp}"
    dest.mkdir(parents=True, exist_ok=False)
    moved = []
    for entry in sorted(os.listdir(root)):
        if not entry.startswith(name):
            continue
        shutil.move(str(root / entry), str(dest / entry))
        moved.append(entry)
    if not moved:
        raise SystemExit(f"nothing to back up: no ImportedData entry starts with {name!r}")
    (dest / "MOVED.json").write_text(
        json.dumps({"asset": name, "stamp": stamp, "entries": moved}, indent=1) + "\n",
        encoding="utf-8")
    print(f"backup -> {dest} ({len(moved)} entries)")
    for m in moved:
        print(f"  {m}")
    return 0


def cmd_restore(args) -> int:
    """Put the newest backup back and delete what is currently on disk.

    Restoring moves the live entries out of the way first rather than deleting
    them: a failed attempt is evidence, and `restore` must not be the step that
    destroys it.
    """
    name = args.name
    found = backups(name)
    if not found:
        raise SystemExit(f"no backup of {name} to restore")
    src = found[-1]
    print(f"restoring from {src}")
    root = backup_root()
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    aside = backup_dir() / f"{name}-{stamp}-failed-attempt"
    aside.mkdir(parents=True, exist_ok=True)
    for entry in sorted(os.listdir(root)):
        if entry.startswith(name):
            shutil.move(str(root / entry), str(aside / entry))
            print(f"  moved current {entry} -> {aside}")
    for entry in sorted(os.listdir(src)):
        if entry == "MOVED.json":
            continue
        shutil.move(str(src / entry), str(root / entry))
        print(f"  restored {entry}")
    print("restored; the game must be restarted before it sees these files")
    return 0


def cmd_boot(args) -> int:
    """Launch straight into the pinned test city (testcity.py owns that path)."""
    if testcity.status().get("process"):
        raise SystemExit("Cities2.exe is already running; the import needs a fresh session "
                         "(the files were just moved, and a running session still holds them)")
    out = testcity.boot(wait=True, timeout=args.timeout)
    print(json.dumps(out.get("status"), indent=1))
    if (out.get("status") or {}).get("phase") != "in-city":
        raise SystemExit(f"boot did not reach in-city: {out.get('status')}")
    return 0


def import_produced(result: dict, name: str) -> tuple[bool, list[str], str]:
    """Did this import register the asset's meshes? Returns (ok, reported, why).

    `rootPrefabs` is NOT the list of asset prefabs. `AssetImportPanel.ImportAssets`
    returns a prefab *factory* whose roots are the RenderPrefabs it instantiated,
    and the asset prefab itself (`GOMP36PH`, a `MultipleUnitTrainCarPrefab`) is
    attached to the template clone instead of appearing as a root. So the route's
    root list is `['GOMP36PH Mesh']` no matter how well the import went, and the
    old `name not in names` test could never pass for any asset -- measured once:
    a flawless import of all three LODs was reported as
    `ABORT: import did not produce 'GOMP36PH'; got ['GOMP36PH Mesh']`.

    The question worth asking is narrower: did the import produce **this asset's
    own root RenderPrefab**, i.e. `<name> Mesh`? The LOD meshes appear in
    `importedAssets` (and are checked on the live prefab by `verify`), not as
    roots, so they are reported but not required here.
    """
    roots = result.get("rootPrefabs") or []
    reported = [r.get("name") for r in roots]
    expected = f"{name} Mesh"
    if not roots:
        return False, reported, f"the import reported no root prefabs at all"
    if expected not in reported:
        return (False, reported,
                f"expected the root RenderPrefab {expected!r}; got {reported}")
    extra = [n for n in (result.get("importedAssets") or []) if n != expected]
    why = f"{expected} registered"
    if extra:
        why += f", plus {extra}"
    return True, reported, why


def cmd_import(args) -> int:
    """One import of the real folder, with the preset that keeps the train a train."""
    name = args.name
    folder = asset_folder(name)
    if not folder.is_dir():
        raise SystemExit(f"asset folder missing: {folder}")
    files = sorted(p.name for p in folder.iterdir())
    print(f"importing {folder} ({len(files)} files: {files})")

    env = post("/import", {
        "projectRoot": str(REPO / "ProjectFiles"),
        "assetFolder": str(folder),
        "preset": args.preset,
        "template": args.template,
    })
    if not env.get("ok"):
        raise SystemExit(f"/import refused: {env.get('error')}")
    job = env["data"]["jobId"]
    print(f"job {job}")

    deadline = time.time() + args.timeout
    while time.time() < deadline:
        st = post(f"/job/{job}", {})["data"]
        if st["state"] in ("done", "failed"):
            print(json.dumps(st.get("result"), indent=1)[:4000])
            if st["state"] == "failed":
                raise SystemExit(f"import failed: {st['message']}")
            ok, names, why = import_produced(st.get("result") or {}, name)
            print(f"import done: {len(names)} root prefab(s): {names}")
            if not ok:
                raise SystemExit(f"import did not produce {name!r}: {why}")
            return 0
        time.sleep(3)
    raise SystemExit(f"import job {job} did not finish within {args.timeout}s")


def cmd_replay(args) -> int:
    """Re-apply every value the import resets, from the recorded JSON."""
    name = args.name
    state = load_state(name)
    applied = []

    # 1. Bone roles, on every mesh that exists now. Roles are replayed by BONE NAME,
    #    not by index: an import is free to reorder bones, and the LOD2 mesh did not
    #    exist when the state was recorded, so it has no recorded roles of its own.
    recorded_roles = {}
    for mesh_state in state["meshes"].values():
        for b in mesh_state["boneRoles"]:
            recorded_roles[b["name"]] = b["m_Type"]
    if not recorded_roles:
        raise SystemExit("recorded state carries no bone roles; refusing to replay roles blind")

    for mesh_name in mesh_names(name):
        live = bone_roles(prefab(mesh_name, depth=4))
        if not live:
            raise SystemExit(f"{mesh_name} has no ProceduralAnimationProperties to set")
        sets = {}
        for b in live:
            want = recorded_roles.get(b["name"])
            if want is None:
                raise SystemExit(
                    f"{mesh_name}: bone {b['name']!r} has no recorded role. The recorded state "
                    f"covers {sorted(recorded_roles)}; the rig changed and replay would guess.")
            sets[f"ProceduralAnimationProperties.m_Bones[name={b['name']}].m_Type"] = want
        env = post("/prefab/set", {"prefab": mesh_name, "save": True, "set": sets})
        if not env.get("ok"):
            raise SystemExit(f"/prefab/set {mesh_name}: {env.get('error')}")
        applied.append((mesh_name, sets))

    # 2. Vehicle stats.
    eng = state["enginePrefab"]
    env = post("/prefab/set", {"prefab": name, "save": True, "set": dict(eng["stats"])})
    if not env.get("ok"):
        raise SystemExit(f"/prefab/set stats: {env.get('error')}")
    applied.append((name, dict(eng["stats"])))

    # 2b. m_AddReversedEndCarriage. The import copies the template's value (true),
    #     so without this a re-import silently restores the reversed tail car and the
    #     3rd VehicleCarriageElement comes back. This field is the lever that makes a
    #     loco-hauled consist out of a MultipleUnitTrainFrontPrefab: it adds
    #     `new VehicleCarriageElement(entity, 1, 1, Reversed)` in LateInitialize
    #     (MultipleUnitTrainFrontPrefab.cs:52-56), which CreateVehicle then materialises
    #     as a second copy of the engine at the far end
    #     (TransportVehicleSelectData.cs:270-289).
    if eng.get("m_AddReversedEndCarriage") is not None:
        env = post("/prefab/set", {"prefab": name, "save": True,
                                   "set": {"m_AddReversedEndCarriage":
                                           eng["m_AddReversedEndCarriage"]}})
        if not env.get("ok"):
            raise SystemExit(f"/prefab/set m_AddReversedEndCarriage: {env.get('error')}")
        applied.append((f"{name}.m_AddReversedEndCarriage",
                        {"m_AddReversedEndCarriage": eng["m_AddReversedEndCarriage"]}))

    # 3. m_Carriages. The import leaves the template's single vanilla entry, so the
    #    list is rebuilt by writing entry 0 and appending the rest with `[Count]`
    #    (that selector clones the last element, PackageHelper-style), then only the
    #    differing fields are written.
    carriages = eng["m_Carriages"]
    if not carriages:
        raise SystemExit("recorded state carries no m_Carriages; nothing to rebuild")
    sets = {"m_Carriages[0].m_Carriage": carriages[0]["m_Carriage"],
            "m_Carriages[0].m_MinCount": carriages[0]["m_MinCount"],
            "m_Carriages[0].m_MaxCount": carriages[0]["m_MaxCount"],
            "m_Carriages[0].m_Direction": carriages[0]["m_Direction"]}
    # Writing index == Count APPENDS (the selector clones the last element), which is
    # how the array grows from the template's single entry to the recorded length.
    for i, c in enumerate(carriages[1:], start=1):
        sets[f"m_Carriages[{i}].m_Carriage"] = c["m_Carriage"]
        sets[f"m_Carriages[{i}].m_MinCount"] = c["m_MinCount"]
        sets[f"m_Carriages[{i}].m_MaxCount"] = c["m_MaxCount"]
        sets[f"m_Carriages[{i}].m_Direction"] = c["m_Direction"]
    env = post("/prefab/set", {"prefab": name, "set": sets})
    if not env.get("ok"):
        raise SystemExit(f"/prefab/set carriages: {env.get('error')}")

    # `/prefab/set` alone mutates the live object only; without the save the array
    # changes and evaporates on the next load.
    env = post("/prefab/save", {"prefab": name})
    if not env.get("ok"):
        raise SystemExit(f"/prefab/save: {env.get('error')}")
    applied.append((f"{name}.m_Carriages", sets))

    for where, s in applied:
        print(f"replayed -> {where}: {json.dumps(s)[:300]}")
    return 0


def mesh_names(name: str) -> list[str]:
    """Every LOD mesh the asset currently has, in level order."""
    out = []
    for suffix in ("", "_LOD1", "_LOD2"):
        candidate = f"{name}{suffix} Mesh"
        try:
            prefab(candidate, depth=2)
        except SystemExit:
            continue
        out.append(candidate)
    return out


def cmd_verify(args) -> int:
    """Read everything back from the running game and assert against the recording."""
    name = args.name
    state = load_state(name)
    problems: list[str] = []
    facts: dict = {}

    meshes = mesh_names(name)
    facts["meshes"] = meshes
    print(f"meshes: {meshes}")
    if f"{name}_LOD2 Mesh" not in meshes:
        problems.append(f"{name}_LOD2 Mesh did not register: the LOD2 FBX was not seen by the import")

    # LodMesh entries: the whole point of the exercise.
    for mesh_name in meshes:
        entries = lod_entries(prefab(mesh_name, depth=6))
        facts[f"{mesh_name}.lodMeshEntries"] = entries
        print(f"  {mesh_name}: {len(entries)} LodMesh entr(y/ies) {entries}")
    engine_entry_count = len(facts.get(f"{name} Mesh.lodMeshEntries") or [])
    if engine_entry_count != args.expect_lods:
        problems.append(f"{name} Mesh has {engine_entry_count} LodMesh entries, "
                        f"expected {args.expect_lods}")

    if args.expect_lod2_indices is not None:
        lod2 = facts.get(f"{name}_LOD2 Mesh.lodMeshEntries") or []
        got = lod2[0]["m_IndexCount"] if lod2 else None
        # The LOD2 RenderPrefab's own m_IndexCount is the authored count; its single
        # LodMesh entry is a reference to itself, so read the prefab field too.
        try:
            own = (prefab(f"{name}_LOD2 Mesh", depth=1).get("prefabFields") or {}).get("m_IndexCount")
        except SystemExit:
            own = None
        facts[f"{name}_LOD2 Mesh.m_IndexCount"] = own
        print(f"  {name}_LOD2 Mesh m_IndexCount = {own}")
        if own != args.expect_lod2_indices:
            problems.append(f"{name}_LOD2 Mesh m_IndexCount is {own}, "
                            f"expected {args.expect_lod2_indices}")
        if got is not None and got != own:
            problems.append(f"{name}_LOD2 Mesh LodMesh entry m_IndexCount {got} != prefab {own}")

    # Bone roles, by name, on every current mesh.
    recorded_roles = {}
    for mesh_state in state["meshes"].values():
        for b in mesh_state["boneRoles"]:
            recorded_roles[b["name"]] = b["m_Type"]
    for mesh_name in meshes:
        live = {b["name"]: b["m_Type"] for b in bone_roles(prefab(mesh_name, depth=4))}
        facts[f"{mesh_name}.boneRoles"] = live
        print(f"  {mesh_name} roles: {live}")
        for bone, want in recorded_roles.items():
            if live.get(bone) != want:
                problems.append(f"{mesh_name}: {bone} role is {live.get(bone)!r}, recorded {want!r}")

    # Stats.
    eng = prefab(name, depth=2).get("prefabFields") or {}
    got_stats = {k: eng.get(k) for k in ("m_MaxSpeed", "m_EnergyType", "m_Acceleration", "m_Braking")}
    facts["stats"] = got_stats
    print(f"  stats: {got_stats}")
    for k, want in state["enginePrefab"]["stats"].items():
        if got_stats.get(k) != want:
            problems.append(f"{name}.{k} is {got_stats.get(k)!r}, recorded {want!r}")

    # m_AddReversedEndCarriage, and the ECS element it would otherwise add.
    want_rev = state["enginePrefab"].get("m_AddReversedEndCarriage")
    got_rev = eng.get("m_AddReversedEndCarriage")
    facts["m_AddReversedEndCarriage"] = got_rev
    print(f"  m_AddReversedEndCarriage: {got_rev} (recorded {want_rev})")
    if want_rev is not None and got_rev != want_rev:
        problems.append(f"{name}.m_AddReversedEndCarriage is {got_rev!r}, recorded {want_rev!r}")
    # With it false the ECS buffer must hold exactly the declared carriages; with it
    # true there is one extra Reversed element pointing back at the engine itself.
    expect_ecs = len(state["enginePrefab"]["m_Carriages"]) + (1 if want_rev else 0)
    if args.expect_carriages is None:
        args.expect_carriages = expect_ecs

    # m_Carriages on disk AND in the ECS buffer.
    saved = _saved_prefab_text(name)
    want_carriages = [c["m_Carriage"] for c in state["enginePrefab"]["m_Carriages"]]
    facts["carriageRefsOnDisk"] = saved.count('"m_Carriage"')
    print(f'  saved .Prefab "m_Carriage" refs: {saved.count(chr(34) + "m_Carriage" + chr(34))}')
    if saved.count('"m_Carriage"') != len(want_carriages):
        problems.append(f'saved prefab has {saved.count(chr(34) + "m_Carriage" + chr(34))} '
                        f'"m_Carriage" refs, recorded {len(want_carriages)}')

    try:
        buffer = ecs(name, ["VehicleCarriageElement"])["buffers"]["VehicleCarriageElement"]
    except SystemExit as e:
        buffer = []
        problems.append(str(e))
    facts["ecsCarriageElements"] = buffer
    print(f"  ECS VehicleCarriageElement: {len(buffer)} element(s)")
    if len(buffer) != args.expect_carriages:
        problems.append(f"ECS has {len(buffer)} VehicleCarriageElement(s), "
                        f"expected {args.expect_carriages}")

    out = PORTS / f"{name}.verify.json"
    out.write_text(json.dumps({"ok": not problems, "problems": problems, "facts": facts},
                              indent=1) + "\n", encoding="utf-8")
    print(f"wrote {out}")
    if problems:
        print("\nFAIL:")
        for p in problems:
            print(f"  - {p}")
        return 1
    print("\nPASS: every read-back matches the recorded pre-import state")
    return 0


def _saved_prefab_text(name: str) -> str:
    """The engine prefab as saved on disk (what survives a reload)."""
    folder = backup_root() / name
    if not folder.is_dir():
        return ""
    text = []
    for f in folder.glob("*.Prefab"):
        text.append(f.read_text(encoding="utf-8", errors="replace"))
    return "\n".join(text)


def cmd_run(args) -> int:
    """record-check -> stop -> backup -> boot -> import -> replay -> verify.

    On a verification failure the backup is restored, so a failed attempt leaves
    the tree exactly as it was found. That is the difference between "we learned
    something" and "we broke the deployed asset and left it broken".
    """
    name = args.name
    load_state(name)  # fail before touching anything if there is no recording
    rc = cmd_stop(args)
    if rc:
        return rc
    rc = cmd_backup(args)
    if rc:
        return rc
    try:
        rc = cmd_boot(args)
        if rc:
            raise SystemExit("boot failed")
        rc = cmd_import(args)
        if rc:
            raise SystemExit("import failed")
        rc = cmd_replay(args)
        if rc:
            raise SystemExit("replay failed")
        rc = cmd_verify(args)
    except SystemExit as e:
        print(f"\nABORT: {e}", file=sys.stderr)
        print("restoring the backup so the tree is not left half-migrated", file=sys.stderr)
        cmd_restore(args)
        return 1
    if rc:
        print("\nverification failed: restoring the backup", file=sys.stderr)
        cmd_stop(args)
        cmd_restore(args)
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p, name_default="GOMP36PH"):
        p.add_argument("--name", default=name_default)
        p.add_argument("--preset", default="ExistingPrefab")
        p.add_argument("--template", default="NA_TrainPassengerEngine01")

    for cmd in ("record", "stop", "backup", "restore", "boot", "import", "replay",
                "verify", "run"):
        p = sub.add_parser(cmd)
        common(p)
        if cmd in ("stop", "run"):
            p.add_argument("--grace", type=int, default=25)
        if cmd in ("boot", "import", "run"):
            p.add_argument("--timeout", type=int, default=420)
        if cmd in ("verify", "run"):
            p.add_argument("--expect-lods", type=int, default=2)
            p.add_argument("--expect-lod2-indices", type=int, default=900)
            p.add_argument("--expect-carriages", type=int, default=None,
                           help="default: the recording's carriage count, plus the\n                                 Reversed tail element when m_AddReversedEndCarriage is true")

    args = ap.parse_args(argv)
    return {
        "record": cmd_record, "stop": cmd_stop, "backup": cmd_backup,
        "restore": cmd_restore, "boot": cmd_boot, "import": cmd_import,
        "replay": cmd_replay, "verify": cmd_verify, "run": cmd_run,
    }[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
