#!/usr/bin/env python3
"""Build, install and boot the CS2 test city unattended.

Why this exists
---------------
The operator said: "from now on dont load my cities, use a test city."  A port
cycle needs a loaded city to spawn a prefab into and screenshot, and doing that
against `DemoCity` costs a human click per cycle *and* risks writing to a save
the operator cares about (the game autosaves every 60 s while a city is open).

This tool makes the test city a fixed, named, addressable thing:

  * the save lives in the repo (`tools/testcity/store/`), not in the operator's
    `Saves/` folder, so nothing the game does can rotate or overwrite it;
  * `install` copies it in and writes the sibling `.cid`, so the asset GUID the
    game derives is a *constant* rather than something only the running game
    knows;
  * `boot` writes `runOnce.txt` with `-startGame=<that constant>` and launches
    `Cities2.exe`, which is the one boot path that skips both the Paradox
    launcher and the main menu (GameManager.ParseOptions consumes runOnce.txt
    and Configuration.startGame drives AutoLoad -> Load(Game, LoadGame)).

The GUID pin is the load-bearing part.  `FileSystemDataSource.PopulateFromPackage`
reads a packaged asset's GUID out of the `<entry>.cid` member *inside* the .cok
(Colossal.IO.AssetDatabase/FileSystemDataSource.cs:538), not out of the file
hash, so rewriting the inner `.cid` members rewrites the asset's identity.  That
is what turns "whatever GUID this machine happened to assign" into a constant
that can live in AGENTS.md.

Commands
--------
  python tools/testcity.py inspect  <cok>
  python tools/testcity.py retarget <src.cok> <dst.cok> --name NAME
  python tools/testcity.py install  [--name NAME]
  python tools/testcity.py boot     [--name NAME] [--wait] [--state-capture]
  python tools/testcity.py status
  python tools/testcity.py rail     [--no-wait]
  python tools/testcity.py consist  [--no-wait]
  python tools/testcity.py shot     [--prefab GOMP36PH] [--out PATH]

The `rail` step is the one that makes the city *useful*: the stored save is
empty terrain, so a train can be placed but never run.  `tools/testcity/mod/`
builds the loop in-game on demand and reports counts read back from the world;
see `docs/TEST-CITY.md` for the recipe and what it costs.

The `consist` step is the one that makes it *prove* something: track a train can
sit on is not a train that moves, and a train that moves is not necessarily
*your* train.  It finds real rail, spawns the ported GOMP36PH consist through the
game's own vehicle selector (`TransportVehicleSelectData.CreateVehicle`, so the
engine also builds the six coaches and the cab), aims it at a track node three
corners away and lets the game's train AI drive it, then samples the same
controller four times.

The reply is judged by `consist_verdict.evaluate()` — the same entity index *and*
version at every sample, exactly one engine plus six coaches plus one cab in
`LayoutElement` order, every member owned by that controller with no reused
identity, not parked, aimed, standing on a real track lane, and a displacement
a train accelerating from rest could have covered in those many simulation
frames — so `ok` is a verdict rather than whatever the mod happened to measure.
It accepts only controlled movement on this fixture, never a dispatched
service. The fixture is not evidence of a transport line or passenger demand.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import zipfile
from pathlib import Path

from consist_verdict import describe, evaluate

REPO = Path(__file__).resolve().parent.parent
STORE = REPO / "tools" / "testcity" / "store"

# The canonical test city.  Changing TEST_CITY_NAME changes the GUIDs below,
# because the GUIDs are pinned constants and not derived from anything.
TEST_CITY_NAME = "CS1CRP Test City"

# Pinned asset GUIDs.  Chosen once and never regenerated: `-startGame=` in
# AGENTS.md has to be a constant a future agent can paste, so a GUID that moves
# when the save is rebuilt would defeat the whole point.
PINNED_GUIDS = {
    "package": "c51c0000000000000000000000000ff0",
    "SaveGameMetadata": "c51c00000000000000000000000000a1",
    "SaveGameData": "c51c00000000000000000000000000a2",
    "Texture": "c51c00000000000000000000000000a3",
}
START_GAME_GUID = PINNED_GUIDS["SaveGameMetadata"]

# Entry suffixes a save package may contain.  `CinematicCamera` is only present
# in the game's own benchmark save; it is carried through untouched when found.
ENTRY_SUFFIXES = ("SaveGameMetadata", "SaveGameData", "Texture")


def user_data_path() -> Path:
    """%CSII_USERDATAPATH%, the directory the game calls kUserDataPath."""
    env = os.environ.get("CSII_USERDATAPATH")
    if not env:
        raise SystemExit(
            "CSII_USERDATAPATH is not set. Run this from a shell where the devkit "
            "environment is loaded (cs2_env reports the same value)."
        )
    return Path(env)


def saves_dir() -> Path:
    """The operator's Saves/<steamid> folder.  Read for the steam id only."""
    root = user_data_path() / "Saves"
    ids = [p for p in root.iterdir() if p.is_dir()]
    if len(ids) != 1:
        raise SystemExit(
            f"expected exactly one Steam-id folder under {root}, found "
            f"{[p.name for p in ids]}"
        )
    return ids[0]


def store_path(name: str = TEST_CITY_NAME) -> Path:
    return STORE / f"{name}.cok"


def inspect(cok: Path) -> dict:
    """Report the members, the inner GUIDs and the metadata of a save package."""
    out: dict = {"path": str(cok), "size": cok.stat().st_size, "entries": [], "guids": {}}
    with zipfile.ZipFile(cok) as z:
        for info in z.infolist():
            out["entries"].append({"name": info.filename, "size": info.file_size})
            if info.filename.endswith(".cid"):
                out["guids"][info.filename] = z.read(info).decode("utf-8", "replace")
        for info in z.infolist():
            if info.filename.endswith(".SaveGameMetadata"):
                out["metadata"] = json.loads(z.read(info).decode("utf-8-sig"))
    return out


def _suffix_of(entry_name: str) -> str | None:
    # A `<entry>.cid` sidecar belongs to its base entry and must be rewritten in
    # lockstep with it.  Stripping the `.cid` here is what keeps the rename from
    # leaving an orphan `<oldsave>.SaveGameData.cid` in the package: the game
    # reads those as assets in their own right, and a stale one points at the
    # source save's identity rather than the test city's.
    if entry_name.endswith(".cid"):
        entry_name = entry_name[: -len(".cid")]
    for suffix in ENTRY_SUFFIXES:
        if entry_name.endswith("." + suffix):
            return suffix
    return None


def retarget(src: Path, dst: Path, name: str = TEST_CITY_NAME) -> dict:
    """Rewrite a save package under a new name with pinned GUIDs.

    Every member is renamed `<name>.<suffix>` and every `<member>.cid` member is
    rewritten to the pinned GUID for that suffix, so the identity of the
    installed asset is a constant regardless of which machine built it.

    The metadata is edited in the three places that would otherwise point at the
    old identity: `cityName`, `saveGameData` and `preview`.  `autoSave` is forced
    false so a booted test city can never write into the operator's Saves folder.
    """
    dst.parent.mkdir(parents=True, exist_ok=True)
    notes: dict = {"src": str(src), "dst": str(dst), "renamed": [], "guids": dict(PINNED_GUIDS)}
    # The package MUST be written with STORED entries, not DEFLATED ones.
    # Colossal.IO.AssetDatabase.FileSystemDataSource reads packaged assets
    # straight out of the archive and refuses a compressed member:
    #   "uses compression method Deflated that is not supported"  (FileSystem.log)
    # The asset then never registers, TryGetAsset(guid) misses, and
    # GameManager.AutoLoad logs "Couldn't load '<guid>'. Asset doesn't exist!"
    # before falling through to the main menu.  Every save the game itself
    # writes is STORED for exactly this reason.
    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(dst, "w", zipfile.ZIP_STORED) as zout:
        names = {i.filename: i for i in zin.infolist()}
        for entry_name, info in names.items():
            # Skip sidecars here: they are written immediately after their base
            # entry below, so handling them again would emit them twice.
            if entry_name.endswith(".cid"):
                continue
            suffix = _suffix_of(entry_name)
            if suffix is None:
                # Carry anything else through unchanged (e.g. a CinematicCamera).
                zout.writestr(entry_name, zin.read(entry_name))
                continue
            new_name = f"{name}.{suffix}"
            data = zin.read(entry_name)
            if suffix == "SaveGameMetadata":
                meta = json.loads(data.decode("utf-8-sig"))
                meta["cityName"] = name
                meta["saveGameData"] = PINNED_GUIDS["SaveGameData"]
                meta["preview"] = PINNED_GUIDS["Texture"]
                meta["autoSave"] = False
                # json.dumps with ensure_ascii=False keeps the file valid JSON
                # for the game's COCParser; the BOM is what the game writes and
                # is restored below so a diff against a game-written save is clean.
                data = ("\ufeff" + json.dumps(meta, indent=4) + "\n").encode("utf-8")
            zout.writestr(new_name, data)
            notes["renamed"].append(f"{entry_name} -> {new_name}")
            cid_name = entry_name + ".cid"
            if cid_name in names:
                zout.writestr(f"{new_name}.cid", PINNED_GUIDS[suffix].encode("utf-8"))
    return notes


def install(name: str = TEST_CITY_NAME) -> dict:
    """Copy the stored test city into Saves/ and pin the package GUID.

    The sibling `<name>.cok.cid` is what makes the package addressable by the
    same GUID the store was built with; writing it is the difference between
    "the game assigns a GUID per machine" and "-startGame is a constant".

    Both sides are checked rather than assumed: the name must be the pinned test
    city (see `check_name`), and the *stored* package must still carry the pinned
    inner GUIDs (`check_installed_package`). Installing an unverified blob under
    the pinned identity is the one way this tool can make the game load a save it
    was never told about, because `-startGame=` addresses the asset by GUID and
    not by filename.
    """
    check_name(name)
    src = store_path(name)
    if not src.exists():
        raise SystemExit(f"no stored test city at {src}; run `retarget` first")
    check_installed_package(src)
    dst_dir = saves_dir()
    dst = dst_dir / f"{name}.cok"
    shutil.copyfile(src, dst)
    Path(str(dst) + ".cid").write_text(PINNED_GUIDS["package"], encoding="utf-8")
    return {
        "installed": str(dst),
        "package_cid": str(dst) + ".cid",
        "start_game": START_GAME_GUID,
        "bytes": dst.stat().st_size,
        "store_bytes": src.stat().st_size,
    }


def phase_log() -> Path:
    return user_data_path() / "Logs" / "SceneFlow.log"


# `Starting game from 'CS1CRP Test City (SaveGameMetadata:c51c...a1 $334
# [assetdb://user/Saves/<steamid>/CS1CRP Test City.cok])'` -- the asset string
# carries its own kind and GUID.
#
# Matching the GUID *exactly* is the point. `TEST_CITY_GUID in asset` (what
# live_shot.loaded_city does, and what this module used to leave callers to do) is
# true for any path or save name that happens to contain those 32 characters, so
# "the GUID is in there somewhere" is not the same claim as "this save is the test
# city". The lookahead pins the GUID to the end of the `(Kind:<guid>` field.
# The terminators are the characters that can follow a GUID inside such a field:
# a space before `$<price>`, the `]` that closes the assetdb path, and the `)` that
# closes the whole `(Kind:guid ...)` group when the price and path are absent (the
# shape most fixtures and older logs use). Leaving `)` out made a bare
# `(SaveGameMetadata:<guid>)` parse as *unknown*, which fails closed for the guard
# but makes an exact identity unreadable in a test or a truncated log line.
ASSET_IDENTITY = re.compile(r"\((?P<kind>[A-Za-z]+):(?P<guid>[0-9a-fA-F]{32})(?=[\s$\])])")

#: A process writes its command line as the first lines of its own log section.
#: SceneFlow.log is appended to (never rotated by the game), so markers from an
#: older session stay in the file forever -- which is how a `Loading mode Game`
#: from yesterday can outlive the boot that is running now.
SESSION_START = "Command line:"


def session_id(header: str | None, offset: int | None) -> str | None:
    """A stable name for the log session that starts with `header` at `offset`.

    "The same save is loaded" is not the same claim as "the same session loaded it",
    and neither is the same claim as "this session loaded it *once*". A reload of the
    very same GUID leaves the asset string identical, so an identity-only fingerprint
    cannot see it -- and the cleanup step removes an entity id that a reload has
    already invalidated. This name moves whenever a new process starts writing,
    because the header is written per process and the offset moves with it.

    Derived from the header text and its line number, never from the file's mtime:
    mtime moves when *anything* appends to the log (including a section written by
    something other than the game) and a clock can go backwards, so mtime alone
    cannot tell "same session" from "same wall clock".
    """
    if header is None or offset is None:
        return None
    digest = hashlib.sha1(header.strip().encode("utf-8", "replace")).hexdigest()[:12]
    return f"{offset}:{digest}"


#: `Loading mode Game with purpose LoadGame` -- GameManager.cs:1097 does
#: `log.InfoFormat("Loading mode {0} with purpose {1}", mode, purpose)`, and both
#: arguments are enums, so what lands in the log is the *name* (`Game`, `LoadGame`,
#: `Cleanup`, `NewGame`, `NewMap`). The live log's line 93 on 2026-12-14 is exactly
#: `Loading mode Game with purpose LoadGame`.
#:
#: Parsing this by `split()` is what this regex replaces. `split()[2]` on that line
#: is the literal word `with`, so every caller was told `purpose='with'` -- a value
#: that is never a purpose and that silently made "is this a save load?" answer the
#: same way for a save load, a main-menu cleanup and a new game. The marker is a
#: fixed shape, so it is matched as one.
LOAD_MARKER = re.compile(
    r"Loading mode (?P<mode>[A-Za-z]+) with purpose (?P<purpose>[A-Za-z][A-Za-z0-9_]*)")

#: The one purpose that means "the asset we pinned was read back from disk".
#: `GameManager.AutoLoad` reaches it only through the `SaveGameData`/
#: `SaveGameMetadata` branch (GameManager.cs:1302); `NewGame`/`NewMap` and the
#: main menu's `Cleanup` are different code paths that must never satisfy a check
#: about the test city.
SAVE_LOAD_PURPOSE = "LoadGame"


def parse_load_marker(line: str) -> tuple[str | None, str | None]:
    """(mode, purpose) out of one `Loading mode ... with purpose ...` line.

    (None, None) means the marker is unreadable -- a bare `Loading mode Game`, a
    truncated line, or the numeric rendering some lines carry. That is deliberately
    not "a load with an unknown purpose": the caller counts it in
    `malformed_loads` and refuses to call the session a city, because a session
    whose own load marker cannot be read is a session whose identity is unknown.
    """
    m = LOAD_MARKER.search(line)
    if not m:
        return None, None
    return m.group("mode"), m.group("purpose")


def asset_identity(asset: str | None) -> tuple[str | None, str | None]:
    """(kind, guid) parsed out of an asset string, or (None, None).

    Returns None rather than guessing when the string does not carry an identity:
    a `Starting game from 'None'` (new game / new map) and a truncated line both
    mean "no asset", and treating either as an identity is how a guard starts
    agreeing with itself.
    """
    if not asset:
        return None, None
    m = ASSET_IDENTITY.search(asset)
    if not m:
        return None, None
    return m.group("kind"), m.group("guid").lower()


def is_pinned_asset(asset: str | None) -> bool | None:
    """Is this asset string the pinned test city? True / False / None (unknown).

    Tri-state on purpose: `live_shot.require_test_city` refuses on False and warns
    on None, so "cannot tell" must not masquerade as "wrong city" (that would
    block every run from a shell without the devkit environment).
    """
    kind, guid = asset_identity(asset)
    if guid is None:
        return None
    return kind == "SaveGameMetadata" and guid == START_GAME_GUID


def _session_lines(lines: list[str]) -> tuple[list[str], int]:
    """Only the lines written since the current process started.

    Measured defect this closes: `status()` scanned the whole file and remembered
    the last `Starting game from` it saw, but reset `done` per load. After a mode
    switch (Game -> MainMenu -> Game) or a truncated end-of-file, the asset from
    the *first* load was still being reported as the loaded city -- so a check
    that the test city is loaded could pass on a session that had since loaded
    something else, or on a log whose newest section never loaded anything.
    """
    start = 0
    for i, line in enumerate(lines):
        if SESSION_START in line:
            start = i
    return lines[start:], start


def status() -> dict:
    """Report the game phase from SceneFlow.log, and whether Cities2.exe is up.

    Mirrors the devkit's phase machine on the markers that matter here:
    `Loading mode <mode> with purpose <purpose>` plus `Loading completed`.  The
    (mode, purpose) pair is what separates a save load from the main menu, which
    logs `Loading completed` too.

    Beyond the phase, this reports the identity of whatever is loaded
    (`asset_guid`, `asset_kind`, `is_test_city`). A caller that only checks the
    phase accepts any city, including one the operator opened by hand; the
    identity is what makes "the test city is loaded" a checkable claim rather
    than an assumption about what the last boot did.
    """
    log = phase_log()
    out: dict = {"process": False, "log": str(log)}
    ps = subprocess.run(
        ["tasklist", "/FI", "IMAGENAME eq Cities2.exe", "/NH"],
        capture_output=True, text=True,
    )
    out["process"] = "Cities2.exe" in ps.stdout
    if not log.exists():
        out["phase"] = "booting" if out["process"] else "stopped"
        out.update({"asset": None, "asset_guid": None, "asset_kind": None,
                    "is_test_city": None,
                    "last_load": {"mode": None, "purpose": None, "is_save_load": False},
                    "loads": 0, "malformed_loads": 0,
                    "log_offset": None, "session": None})
        return out
    lines, start = _session_lines(
        log.read_text(encoding="utf-8", errors="replace").splitlines())
    out["log_offset"] = start
    out["session"] = session_id(lines[0] if lines else None, start)

    def finish(destroyed: bool, last_asset: str | None) -> dict:
        out["last_load"] = {"mode": mode, "purpose": purpose,
                           "is_save_load": purpose == SAVE_LOAD_PURPOSE}
        out["loads"] = loads
        out["asset"] = None if destroyed else asset
        # `asset_identity` returns (kind, guid) in that order -- unpack it as such.
        # This used to be unpacked the other way round, which put the literal string
        # `SaveGameMetadata` in `asset_guid`; nothing failed because no check read
        # the field, which is how a swapped field survives.
        out["asset_kind"], out["asset_guid"] = asset_identity(out["asset"])
        out["is_test_city"] = is_pinned_asset(out["asset"])
        if destroyed:
            # Nothing is loaded once GameManager is destroyed; keeping the last
            # asset here is what let a dead session answer "yes, the test city".
            out["last_asset"] = last_asset
        return out

    mode = purpose = None
    done = False
    asset = None
    loads = 0
    malformed = 0
    # The asset line and the load marker are written by two different places
    # (`GameManager.AutoLoad`'s `Starting game from` vs `Load`'s `Loading mode ...`)
    # and the order between them is *not* fixed -- measured live on 2026-12-14,
    # `out/asset-lab/20261214-171511/reimport-scene.txt`: line 91
    # `Starting game from '<CS1CRP Test City (SaveGameMetadata:c51c...)>'` at
    # 18:46:08.608 precedes line 92 `Loading mode Game with purpose LoadGame` at
    # 18:46:08.609, then line 97 `Loading completed`.
    #
    # A parser that clears the asset when the marker arrives therefore reports
    # `is_test_city = None` for a perfectly good load, and an exact `guard` refuses
    # a session it should accept -- which is what happened. So an asset parsed before
    # a marker is held as *pending* and handed to the load it belongs to.
    #
    # "Belongs to" is pinned by the load counter, not by position: an asset is
    # tagged with the number of markers seen when it was written, and a completion
    # may consume it only if it was written for *this* load (`tag == loads`, asset
    # after marker) or for the load the marker just opened (`tag == loads - 1`,
    # asset before marker). That is what stops an aborted load's asset, or a stale
    # line from an earlier load, from being inherited by a later completion: the
    # tag no longer matches and the asset stays unknown, so the phase is reported
    # with no identity and every guard refuses.
    pending_asset = None
    pending_loads = None
    for line in lines:
        if "Loading mode " in line:
            previous_load_done = done
            mode, purpose = parse_load_marker(line)
            if mode is None:
                malformed += 1
            done = False
            loads += 1
            # A new load begins with no asset known. Carrying the previous load's
            # asset across this line is exactly the stale-identity bug.
            asset = None
            # ...unless the pending asset was written for the load this marker opens
            # (asset line above the marker) and that load is the session's first, or
            # the load before it really finished. An asset stranded by a load that
            # never completed belongs to no load and is dropped here, so it cannot
            # be inherited by this one.
            keep = (pending_asset is not None
                    and pending_loads == loads - 1
                    and (loads - 1 == 0 or previous_load_done))
            if not keep:
                pending_asset = None
                pending_loads = None
        elif "Starting game from '" in line:
            asset_text = line.split("Starting game from '", 1)[1].split("'")[0].strip() or None
            if asset_text in ("None", "null"):
                asset_text = None       # `NewGame`/`NewMap` log the word None
            # One fresh pending asset at a time: a later asset line replaces an
            # earlier one rather than queueing, so a load can never inherit an
            # older line while its own is available.
            pending_asset = asset_text
            pending_loads = loads
        elif "Loading completed" in line:
            done = True
            if asset is None and pending_asset is not None \
                    and pending_loads in (loads, loads - 1):
                asset = pending_asset
            pending_asset = None
            pending_loads = None
        elif "GameManager destroyed" in line:
            out["phase"] = "stopped"
            return finish(True, asset or pending_asset)
    out["malformed_loads"] = malformed
    if malformed and mode is None:
        # The newest load marker could not be read. Reporting a phase from it would
        # be guessing, and every consumer downstream treats "in-city" as permission.
        out["phase"] = "unknown"
    elif mode and not done:
        out["phase"] = "loading"
    elif done and mode == "Game":
        out["phase"] = "in-city"
    elif done and mode == "Editor":
        out["phase"] = "in-editor"
    elif done and mode == "MainMenu":
        out["phase"] = "main-menu"
    else:
        out["phase"] = "booting" if out["process"] else "stopped"
    return finish(False, asset)


def check_name(name: str) -> str:
    """Only the pinned test city may be installed, booted or built into.

    `--name` used to be accepted by every subcommand and honoured by only two:
    `boot --name DemoCity` silently booted the test city anyway, and
    `install --name X` would copy any package that happened to sit in `store/`
    into `Saves/X.cok` *with the pinned GUID sidecars*, i.e. it could hand the
    test city's identity to a different save. Neither is a thing a lane should be
    able to do by typo, so the name is checked instead of echoed.

    `retarget` is the deliberate exception: it names the package it writes, and
    tests use other names on purpose.
    """
    if name != TEST_CITY_NAME:
        raise SystemExit(
            f"refusing to manage '{name}': this tool owns exactly one city, "
            f"'{TEST_CITY_NAME}' (GUID {START_GAME_GUID}).\n"
            "`retarget --name` names a package it writes; it does not make that "
            "package the test city. Anything else in Saves/ belongs to the operator."
        )
    return name


def check_installed_package(cok: Path) -> dict:
    """Read the identity of an installed package back instead of trusting its name.

    The name on disk is not evidence. A package called `<test city>.cok` can carry
    the *source* save's inner GUIDs (an interrupted `retarget`, a hand copy, a
    package written by an older revision that still left orphan `.cid` members),
    and `-startGame=` addresses the asset by GUID -- so a file with the right name
    and the wrong `.cid` boots something else, or nothing at all.

    This checks the three things a boot depends on: every entry is renamed to the
    pinned suffix set, every `.cid` member is the pinned GUID for its suffix, and
    the metadata forbids autosave. Raises with the detail rather than returning a
    bool, because "which member was wrong" is the whole value of the check.
    """
    if not cok.exists():
        raise SystemExit(
            f"no installed test city at {cok}; run `retarget` then `install`")
    try:
        info = inspect(cok)
    except Exception as e:
        raise SystemExit(f"{cok} is not a readable save package: {type(e).__name__}: {e}")

    problems: list[str] = []
    entry_names = {e["name"] for e in info["entries"]}
    for suffix in ENTRY_SUFFIXES:
        want = f"{cok.stem}.{suffix}"
        if want not in entry_names:
            problems.append(f"missing member '{want}'")
            continue
        got = info["guids"].get(want + ".cid")
        if got is None:
            problems.append(f"'{want}' has no .cid sidecar (identity unreadable)")
        elif got.strip().lower() != PINNED_GUIDS[suffix].lower():
            problems.append(
                f"'{want}.cid' is {got.strip()!r}, pinned is {PINNED_GUIDS[suffix]!r}")

    # Any other `.cid` in the package points at an identity this tool did not pin.
    for name, guid in info["guids"].items():
        if name.endswith(".cid") and name[: -len(".cid")] not in {
                f"{cok.stem}.{s}" for s in ENTRY_SUFFIXES}:
            problems.append(f"stray sidecar '{name}' -> {guid.strip()!r}")

    meta = info.get("metadata")
    if not meta:
        problems.append("no SaveGameMetadata member")
    else:
        if meta.get("autoSave") is not False:
            problems.append(f"metadata autoSave={meta.get('autoSave')!r}, must be false")
        if str(meta.get("saveGameData", "")).lower() != PINNED_GUIDS["SaveGameData"].lower():
            problems.append(f"metadata saveGameData={meta.get('saveGameData')!r}")

    if problems:
        raise SystemExit(
            f"{cok} is not the pinned test city:\n  " + "\n  ".join(problems)
            + "\nRe-run `python tools/testcity.py retarget tools/testcity/store/"
              f"{TEST_CITY_NAME}.cok ...` then `install`."
        )
    return {"path": str(cok), "size": info["size"], "metadata": meta}


def mod_dir() -> Path:
    """Where the Cs1crpTestCity mod writes its control files (its own deploy folder)."""
    return user_data_path() / "Mods" / "Cs1crpTestCity"


def mod_source_dir() -> Path:
    """The mod's source in this repo (its deploy folder is a build product)."""
    return REPO / "tools" / "testcity" / "mod"


#: Which control file proves somebody armed a given role, and who reads it.
#:
#: `capture` is the builder's arm file: it is what `boot`/`rail` write, and the
#: mod consuming it is `TestCityBuilderSystem`. `consist` is the consist pass's own
#: arm, read by `ConsistSystem`. `state` has no reader in this repo yet -- it is the
#: name a state-capture mod (another lane) would use, and `guard` treats "no such
#: mod deployed" as unarmed rather than assuming it is fine.
ROLE_ARMS = {
    "capture": "arm",
    "consist": "consist.arm",
    "state": "state.arm",
}

#: Mirrors `Control.kArmLifetime` in tools/testcity/mod/Mod.cs (15 minutes). The
#: mod deletes an expired arm on sight, so the Python side must judge age by the
#: same rule or a guard could report "armed" for a file the mod will refuse.
ARM_LIFETIME_SECONDS = 15 * 60


def arm(role: str = "capture", guid: str = START_GAME_GUID) -> Path:
    """Write the arming file for `role`; this is the mod's licence to edit a city.

    Kept next to `guard` on purpose: the license and the check for it are one
    idea, and a lane that writes an arm file by hand (`Path.write_text`) is a
    lane that can get the name or the directory wrong in a way only the mod's
    silence would reveal. It writes the GUID as content because that is what the
    deployed files contain, so `diff` against an old arm is still readable.
    """
    try:
        name = ROLE_ARMS[role]
    except KeyError:
        raise SystemExit(
            f"unknown role {role!r}; known roles are {sorted(ROLE_ARMS)}")
    path = mod_dir() / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(guid, encoding="utf-8")
    return path


#: How far into the future an arm's timestamp may sit before it is a clock the
#: tool did not write. Mirrors `PinnedCity.kClockSkew` in
#: tools/testcity/mod/CityGate.cs. A future-dated arm is not "very fresh":
#: `age` goes negative and would satisfy `age <= lifetime` forever.
ARM_CLOCK_SKEW_SECONDS = 60

#: The content an arm file must carry: the pinned SaveGameMetadata GUID. The mod
#: checks this (`PinnedCity.ArmAllows`), so a guard that only checked existence
#: would report "armed" for a file the mod refuses -- an empty leftover from an
#: older revision, or a hand-written file with the right name.
ARM_CONTENT = START_GAME_GUID


def _arm_state(path: Path) -> tuple[bool, float | None, str | None]:
    """(is this arm live, its age in seconds or None if absent, why not).

    Read-only on purpose. `PinnedCity.ArmAllows` deletes an expired arm when the
    *mod* looks at it; a guard that also deleted would be able to destroy another
    lane's freshly written arm on a clock skew, and it would make the guard's
    report itself a mutation of the session it is judging.

    The third element is the reason, worded for a refusal message. It is separate
    from the age because "missing", "expired", "future-dated" and "wrong content"
    are different mistakes with different fixes, and collapsing them into `armed
    = False` is how a lane ends up re-writing a correct arm file.
    """
    try:
        age = time.time() - path.stat().st_mtime
    except OSError:
        return False, None, "missing"
    if age < -ARM_CLOCK_SKEW_SECONDS:
        return False, age, "dated in the future"
    if age > ARM_LIFETIME_SECONDS:
        return False, age, "expired"
    try:
        content = path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return False, age, "unreadable"
    if content.lower() != ARM_CONTENT.lower():
        return False, age, f"content is not the pinned GUID (found {content[:40]!r})"
    return True, age, None


def guard(role: str = "capture", *, strict: bool = True,
          requires_arm: bool = True) -> dict:
    """Is it safe for `role` to mutate the loaded city right now?

    The one question every mutating verb has to answer, answered in one place: is
    a city loaded, is it *this* city, did somebody arm the mod for this role, and
    is another lane's session driving the same game? Each check is a separate
    field because the interesting failures are the ones where one passes and
    another does not -- "in a city" is true for the operator's city, and "armed"
    is true for an arm written twenty minutes ago against a different save.

    Unknown is not safe. `is_test_city` is tri-state (`status()` returns None when
    the asset string carries no identity) and this treats None as a refusal, which
    is also what `live_shot.require_test_city` does for placement.

    strict=False returns the same report with `ok` False instead of raising, so a
    caller can report *all* the reasons at once rather than the first.

    `requires_arm=False` is for the armers themselves (`rail`, `consist`) or
    a separate workflow with its own lease and placement checks. The builder
    consumes its file once. It is not an ongoing capture credential.
    """
    if role not in ROLE_ARMS:
        raise SystemExit(f"unknown role {role!r}; known roles are {sorted(ROLE_ARMS)}")

    st = status()
    arm_file = mod_dir() / ROLE_ARMS[role]
    armed, arm_age, arm_why = _arm_state(arm_file)
    foreign = _foreign_session()
    reasons: list[str] = []

    if st.get("phase") != "in-city":
        reasons.append(f"the game is not in a city (phase={st.get('phase')!r})")
    last_load = st.get("last_load") or {}
    if st.get("phase") == "in-city" and last_load.get("purpose") != SAVE_LOAD_PURPOSE:
        # A city reached without a `LoadGame` load: a map autoloaded as a new game,
        # or a marker this tool cannot read. Both look like a city and neither is
        # the pinned save, so this is a refusal and not a warning.
        reasons.append(
            "the city was not reached by loading a save "
            f"(purpose={last_load.get('purpose')!r}, wanted {SAVE_LOAD_PURPOSE!r})")
    if st.get("is_test_city") is False:
        reasons.append(
            f"the loaded save is not the test city (loaded {st.get('asset')!r})")
    elif st.get("is_test_city") is None:
        reasons.append(
            "the loaded save's identity is unknown (no parseable asset string); "
            "'cannot tell' is not 'safe to edit'")
    if requires_arm and not armed:
        reasons.append(f"role '{role}' is not armed ({arm_file.name} is {arm_why})")
    if foreign:
        reasons.append(
            f"another lane's session holds the game (lane '{foreign.get('lane')}')")

    report = {
        "role": role,
        "ok": not reasons,
        "phase": st.get("phase"),
        "asset": st.get("asset"),
        "asset_guid": st.get("asset_guid"),
        "is_test_city": st.get("is_test_city"),
        "last_load": last_load,
        "armed": armed,
        "arm_age_s": None if arm_age is None else round(arm_age, 1),
        "arm_reason": arm_why,
        "arm_file": str(arm_file),
        "foreign_session": None if not foreign else {
            "lane": foreign.get("lane"), "since": foreign.get("since")},
        "reasons": reasons,
    }
    if reasons and strict:
        raise SystemExit(
            f"refusing to run the '{role}' verb:\n  " + "\n  ".join(reasons)
            + "\nA mutating verb needs a loaded test city, an arm and no other "
              "session; see `python tools/testcity.py status`."
        )
    return report


def _foreign_session() -> dict | None:
    """Another lane's live game session, or None.

    Why this exists at all, when each verb already talks to the mod through files:
    two lanes both drop `arm` + `build.request`, one mod consumes the *other* lane's
    arm, and both lanes then read the same `build.result.json` as their own answer.
    That race was invisible while the lock was per-worktree (see tools/gamelock.py);
    now that the lock is shared by the installation, it is the record that says who
    is driving.

    This does **not** take the lock: the lane takes it explicitly
    (`tools/gamelock.py take --lane ...`), and a tool that grabbed it implicitly
    would either steal a session or deadlock against its own caller. It only reads.
    """
    try:
        import gamelock
    except Exception:                       # tooling half-installed; nothing to check
        return None
    try:
        rec = gamelock._read()
    except Exception:
        return None
    if not rec or not rec.get("lane"):
        return None
    try:
        # "Mine" is transitive: this CLI is normally `bash -c` under the lane's
        # long-lived `node.exe`, and the record names the node.exe. Comparing only
        # the direct parent made the lane's own lock look foreign, so `guard`
        # refused the very session its lane had taken. `_is_my_owner` accepts the
        # owner pid, the default parent, or a genuine ancestor (start-time checked,
        # so a recycled pid cannot pass) and nothing else.
        if gamelock._owner_alive(rec) and not gamelock._is_my_owner(rec):
            return rec
    except Exception:
        return None
    return None


def require_no_foreign_session(why: str) -> None:
    """Refuse to add a session to a game another lane is already driving."""
    rec = _foreign_session()
    if not rec:
        return
    raise SystemExit(
        f"refusing to {why}: the game lock is held by lane '{rec.get('lane')}' "
        f"(since {rec.get('since')}, worktree {rec.get('worktree')}).\n"
        "One game at a time: `python tools/gamelock.py status` to see the record, "
        "and do offline work instead of queueing behind a boot."
    )


def _fresh_result(res: Path, requested_at: float) -> dict:
    """Read a result file, and refuse one that predates this request.

    `res` is unlinked before the request is written, so in a single-writer world
    its mere existence is enough. It is not a single-writer world: a mod that
    writes its result at end-of-frame can land the file *after* a second lane has
    unlinked and re-requested, and then both lanes read the first lane's numbers
    as their own. Comparing the file's mtime to the moment this tool wrote the
    request turns "a result exists" into "a result exists that could be mine".
    """
    try:
        mtime = res.stat().st_mtime
    except OSError as e:
        raise SystemExit(f"{res} disappeared while being read ({e})")
    if mtime < requested_at - 1.0:
        raise SystemExit(
            f"{res} was written {requested_at - mtime:.1f}s before this request "
            "-- it is another session's answer, not ours.\n"
            "Run one test-city verb at a time (the shared game lock is the tool "
            "for that: `python tools/gamelock.py take --lane <name> --why ...`)."
        )
    return {"mtime": mtime}


def rail(wait: bool = True, timeout: int = 120) -> dict:
    """Ask the in-game builder mod to emit the rail loop, and read back what it built.

The city in `store/` is terrain and nothing else: no rail, no station, so a
train can be placed but never run.  Rather than hand-build a city once and
ship a 40 MB blob nobody can diff, `tools/testcity/mod/` holds a small CS2 mod
that emits the loop from a permanent `NetCourse` — the mechanism
`GenerateEdgesSystem` uses outside the tool system — on demand, and reports
counts it read back out of the live world.

This function is the client: it drops `build.request`, waits for
`build.result.json`, and returns whatever the mod measured.  The counts in the
reply are read off the world (`Edge`, `Node`, `TrackLane`, `TrainTrack`), not
capped from the request, so a zero here means the rail really did not land.
"""
    d = mod_dir()
    req = d / "build.request"
    res = d / "build.result.json"
    if not d.is_dir():
        raise SystemExit(f"no mod at {d}; run cs2_build on tools/testcity/mod")
    # This verb is one of the two armers, so it does not need a pre-existing arm;
    # everything else about the session (a loaded *test* city, no other lane
    # driving) has to hold before a single file is dropped.
    guard("capture", requires_arm=False)

    # A stale result from a previous run must not be mistaken for this one.
    if res.exists():
        res.unlink()
    t0 = time.time()
    # Written through the shared helper so the file *is* `ROLE_ARMS["capture"]` and
    # its content is the pinned GUID: a lane that hand-writes this path gets the name
    # or the content wrong and the only symptom is the mod refusing silently.
    arm("capture")
    req.write_text("build", encoding="utf-8")
    while wait and time.time() - t0 < timeout:
        time.sleep(0.5)
        if res.exists():
            break
    if not res.exists():
        # The request file is the only thing this tool wrote; leave it if the mod
        # never answered, so the next agent can see the request was made.
        return {"ok": False, "reason": "no build.result.json", "requested": str(req),
                "waited_s": round(time.time() - t0, 1),
                "mod_log": str(user_data_path() / "Logs" / "Cs1crpTestCity.Mod.log")}
    fresh = _fresh_result(res, t0)

    # Poll again: the mod writes the file at end-of-frame, and a half-written
    # JSON would fail to parse rather than report a real number.
    data = None
    for _ in range(40):
        try:
            data = json.loads(res.read_text(encoding="utf-8"))
            break
        except (json.JSONDecodeError, OSError):
            time.sleep(0.1)
    if data is None:
        raise SystemExit(f"{res} never became valid JSON")
    data["waited_s"] = round(time.time() - t0, 1)
    data["result_mtime"] = round(fresh["mtime"], 3)
    return data


def consist(wait: bool = True, timeout: int = 240) -> dict:
    """Ask the in-game mod to run the ported consist, then judge the evidence.

The rail verb proves track exists.  This proves a **specific ported train moved on
it** — one GOMP36PH, six GOMP36PHCoach, one GOMP36PHCab — which is what a ported
vehicle prefab actually needs.  The mod finds real rail, spawns the consist via
the game's own vehicle selector, aims it at a track node and lets the train AI
drive it, sampling the same controller four times.

`ok` is not the mod's opinion: it is `consist_verdict.evaluate()` over the reply,
so a parked vanilla train cannot pass.  `verdict["reasons"]` names which part of
the claim failed, and `verdict["checks"]` is every rule with its measured value.

The returned `data` also carries `mod_schema`, because a stale deployed mod
answering an older schema must fail loudly ("the deployed mod is stale — rebuild
and redeploy it") rather than be reinterpreted.
"""
    d = mod_dir()
    req = d / "consist.request"
    res = d / "consist.result.json"
    if not d.is_dir():
        raise SystemExit(f"no mod at {d}; run cs2_build on tools/testcity/mod")
    guard("consist", requires_arm=False)

    # A stale result from a previous run must not be mistaken for this one.
    if res.exists():
        res.unlink()
    t0 = time.time()
    req.write_text("consist", encoding="utf-8")
    arm("consist")
    while wait and time.time() - t0 < timeout:
        time.sleep(0.5)
        if res.exists():
            break
    if not res.exists():
        return {"ok": False, "reason": "no consist.result.json", "requested": str(req),
                "waited_s": round(time.time() - t0, 1),
                "mod_log": str(user_data_path() / "Logs" / "Cs1crpTestCity.Mod.log")}
    fresh = _fresh_result(res, t0)

    # The mod checkpoints its report at every stage, so the file appearing is not the
    # run finishing. Wait for `final`, which only stage 99 sets, and keep the last
    # non-final snapshot so a run that stalls still reports where it stalled.
    data = None
    deadline = t0 + timeout
    while time.time() < deadline:
        try:
            data = json.loads(res.read_text(encoding="utf-8"))
            if data.get("final"):
                break
        except (json.JSONDecodeError, OSError):
            pass
        time.sleep(0.5)
    if data is None:
        raise SystemExit(f"{res} never became valid JSON")
    data["waited_s"] = round(time.time() - t0, 1)
    data["result_mtime"] = round(fresh["mtime"], 3)
    # Surface the schema next to the verdict: when the deployed mod is older than this
    # checker the failure is "stale deployment", not "the train did not move", and the
    # two need different actions from whoever reads this.
    data["mod_schema"] = data.get("schema")
    # The mod can only report what it saw.  Whether that adds up to "the ported
    # consist ran" is a judgement, and it lives in one place (`consist_verdict`)
    # so it can be tested without a game and cannot drift from the doc.
    verdict = evaluate(data)
    data["verdict"] = verdict
    data["ok"] = verdict["ok"]
    return data



# The loop `tools/testcity/mod/` emits: centre and radius, in world metres. These are
# duplicated from TestCityBuilderSystem.cs (kCentre/kRadius) and pinned by
# tests/test_testcity.py::test_shot_point_lies_on_the_built_loop, because placing the
# camera target on the ring is only meaningful if the ring is where we think it is.
RAIL_CENTRE = (200.0, 200.0)
RAIL_RADIUS = 60.0
# A point on the western chord: exactly RAIL_RADIUS from the centre, due west. On the
# straight between two ring corners, which is where a vehicle sits naturally.
SHOT_POINT = (RAIL_CENTRE[0] - RAIL_RADIUS, RAIL_CENTRE[1])


def shot(prefab: str = "GOMP36PH", out: Path | None = None, zoom: float = 60,
         angle: tuple[float, float] = (35, 25)) -> dict:
    """Use the verified capture path on the western corner of the test loop.

    The builder consumed the launch arm to make the loop. Don't create another
    builder arm just to place a vehicle. Require this caller's live game lease,
    then let live_shot validate session, identity, freshness and exact cleanup.
    """
    import gamelock
    import live_shot

    guard("capture", requires_arm=False)
    record = gamelock._read()
    if not record or not gamelock._is_my_owner(record) or gamelock._lease_expired(record):
        raise SystemExit("shot requires the caller's active game lease")
    path = Path(out) if out else REPO / "out" / "shot" / f"{prefab}.png"
    report = live_shot.shot(prefab, out=str(path.resolve()), at=SHOT_POINT, yaw=90,
                            zoom=zoom, camera_angle=angle)
    if report.get("verdict") != "pass" or not report.get("out_updated"):
        raise SystemExit(json.dumps(report, indent=2))
    subject = report["identity"]
    return {"prefab": prefab, "entity": subject["entity"], "version": subject["version"],
            "position": subject["reported"], "screenshot": str(path.resolve()),
            "bytes": path.stat().st_size, "place_s": report["seconds"]["place"],
            "place_to_screenshot_s": report["total_seconds"], "capture": report}


def _log_tail(path: Path, n: int = 25) -> list[str]:
    """The last lines of a log, for the failure message nobody wants to hunt for."""
    try:
        return path.read_text(encoding="utf-8", errors="replace").splitlines()[-n:]
    except Exception:
        return []


def verify_boot(status_out: dict, log: Path) -> dict:
    """Turn "the loop stopped waiting" into "the boot worked" or a named failure.

    Measured defect this closes: `boot --wait` used to return as soon as the wait
    loop ended, whatever it ended *on*. A missing `runOnce.txt`, an unregistered
    asset (`Couldn't load '<guid>'. Asset doesn't exist!`), a save the game refused
    and a city that really loaded all came back as a dict with `waited_s` set -- so
    the caller's next verb (`rail`) failed three minutes later with "game is not in
    a city", and the real cause (the asset never registered) was 200 log lines up.

    Identity is checked here too, not just the phase: `in-city` is true for any
    city, including one the operator opened.
    """
    out = dict(status_out)
    phase = out.get("phase")
    tail = _log_tail(log)
    out["log_tail"] = tail
    # `in-city` is not enough on its own, even when the identity looks right: a
    # main-menu `Loading mode Game ... Cleanup` -- or a marker this tool cannot
    # parse -- can leave the phase string saying `Game` while no save was ever
    # read back. The pinned asset is only loaded on the `LoadGame` purpose
    # (GameManager.cs:1302), so that is the purpose a boot has to have.
    if phase == "in-city" and out.get("is_test_city") is True:
        if (out.get("last_load") or {}).get("purpose") != SAVE_LOAD_PURPOSE:
            raise SystemExit(
                "the game reached a city, but not by loading the pinned save -- "
                "refusing to treat this as a boot.\n"
                f"  last load: {out.get('last_load')}\n"
                f"  wanted purpose: {SAVE_LOAD_PURPOSE}\n"
                "A `NewGame`/`NewMap` (a map was autoloaded instead of the save) or a"
                " main-menu `Cleanup` reaches a city without reading the pinned file.\n"
                f"  log: {log}"
            )
        return out
    if phase == "in-city":
        raise SystemExit(
            "the game reached a city but it is not the pinned test city -- refusing "
            "to treat this as a boot.\n"
            f"  loaded: {out.get('asset')}\n"
            f"  pinned: SaveGameMetadata:{START_GAME_GUID}\n"
            "Nothing was built or placed. Stop the game and re-run `install`, "
            "then `boot --wait`."
        )
    # The one failure that used to look like a slow boot: the pinned asset was not
    # in the AssetDatabase at all, so AutoLoad fell through to the main menu.
    missing = [ln for ln in tail if "Asset doesn't exist" in ln or "Couldn't load" in ln]
    detail = (
        "the pinned asset is not registered with the game (" + missing[-1].strip() + ")"
        if missing else f"phase={phase!r} after the boot"
    )
    raise SystemExit(
        f"boot failed: {detail}\n"
        f"  log: {log}\n"
        "Check `install` (the .cok and its .cid sidecar) and that the packaged "
        "members are STORED, not DEFLATED. Last lines:\n  "
        + "\n  ".join(tail[-8:])
    )


def boot(name: str = TEST_CITY_NAME, wait: bool = False, timeout: int = 300,
         *, state_capture: bool = False) -> dict:
    """Boot straight into the test city with no clicks.

    `runOnce.txt` is read and deleted by GameManager.ParseOptions before the
    option set is parsed (gmcfg.cs:476-484), so the flag exists for exactly one
    launch. Never replace a pending launch, or leave our own flags queued if
    starting the process fails.

    Everything that used to be assumed is checked *before* the launch, because a
    boot that starts the game on the wrong asset costs a full 95-126 s cycle and
    the damage (arming a mod against a city that is not the test city) is done at
    the moment `arm` is written, not at the moment the load finishes.
    """
    check_name(name)
    if status()["process"]:
        raise SystemExit("Cities2.exe is already running; stop it before booting")
    require_no_foreign_session("boot")
    install_path = os.environ.get("CSII_INSTALLATIONPATH")
    if not install_path:
        raise SystemExit("CSII_INSTALLATIONPATH is not set")
    exe = Path(install_path) / "Cities2.exe"
    if not exe.exists():
        raise SystemExit(f"no Cities2.exe at {exe}")

    # Read the installed package back, not just its name: `-startGame=` addresses
    # the asset by GUID, so a right-looking file with the wrong sidecars boots
    # something else (or nothing). This is also what catches "install was never
    # run on this machine".
    installed = saves_dir() / f"{name}.cok"
    check_installed_package(installed)

    run_once = user_data_path() / "runOnce.txt"
    flags = f"-startGame={START_GAME_GUID}"
    if state_capture:
        flags += " -cs1crpStateCapture"
    try:
        with run_once.open("x", encoding="utf-8") as f:
            f.write(flags)
    except FileExistsError:
        raise SystemExit(f"refusing to overwrite an existing launch request at {run_once}")

    # A fresh arm and the in-game load context GUID are both required.
    armed = None
    try:
        armed = arm("capture")
        proc = subprocess.Popen(
            [str(exe)],
            cwd=install_path,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "DETACHED_PROCESS", 0),
        )
    except OSError:
        if run_once.exists() and run_once.read_text(encoding="utf-8") == flags:
            run_once.unlink()
        if armed and armed.exists() and armed.read_text(encoding="utf-8") == START_GAME_GUID:
            armed.unlink()
        raise
    out = {"started": str(exe), "pid": proc.pid, "run_once": str(run_once),
           "start_game": START_GAME_GUID, "armed": str(armed), "waited_s": 0.0,
           "installed": str(installed)}
    if not wait:
        return out

    t0 = time.time()
    st = status()
    while time.time() - t0 < timeout:
        time.sleep(3)
        st = status()
        if st.get("phase") == "in-city":
            break
        # A process that is gone is a failure, not a slow boot. The old 20 s grace
        # made this indistinguishable from a load in progress.
        if not st.get("process"):
            break
    out["waited_s"] = round(time.time() - t0, 1)
    out["status"] = verify_boot(st, phase_log())
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("inspect")
    p.add_argument("cok", type=Path)

    p = sub.add_parser("retarget")
    p.add_argument("src", type=Path)
    p.add_argument("dst", type=Path)
    p.add_argument("--name", default=TEST_CITY_NAME)

    for cmd in ("install", "boot", "status", "rail", "consist", "shot", "guard"):
        p = sub.add_parser(cmd)
        p.add_argument("--name", default=TEST_CITY_NAME)
        if cmd == "boot":
            p.add_argument("--wait", action="store_true")
            p.add_argument("--state-capture", action="store_true",
                           help="opt in to the parked PNG mod for just this launch")
            p.add_argument("--timeout", type=int, default=300)
        if cmd == "rail":
            p.add_argument("--no-wait", dest="wait", action="store_false")
            p.add_argument("--timeout", type=int, default=120)
        if cmd == "consist":
            p.add_argument("--no-wait", dest="wait", action="store_false")
            p.add_argument("--timeout", type=int, default=240)
        if cmd == "shot":
            p.add_argument("--prefab", default="GOMP36PH")
            p.add_argument("--out", type=Path, default=None)
            p.add_argument("--zoom", type=float, default=60)
            p.add_argument("--angle", default="35,25",
                           help="camera angle as X,Y degrees")
        if cmd == "guard":
            p.add_argument("--role", default="capture", choices=sorted(ROLE_ARMS))

    args = ap.parse_args(argv)
    if args.cmd == "inspect":
        result = inspect(args.cok)
    elif args.cmd == "retarget":
        result = retarget(args.src, args.dst, args.name)
    elif args.cmd == "install":
        result = install(args.name)
    elif args.cmd == "boot":
        result = boot(args.name, args.wait, args.timeout, state_capture=args.state_capture)
    elif args.cmd == "rail":
        result = rail(wait=args.wait, timeout=args.timeout)
    elif args.cmd == "consist":
        result = consist(args.wait, args.timeout)
    elif args.cmd == "shot":
        ax, ay = (float(v) for v in args.angle.split(","))
        result = shot(args.prefab, args.out, args.zoom, (ax, ay))
    elif args.cmd == "guard":
        result = guard(args.role, strict=False)
    else:
        result = status()
    print(json.dumps(result, indent=2))
    # A completed motion check is a verdict, not just a successful RPC.
    if args.cmd == "consist" and args.wait and not result.get("ok"):
        return 1
    if args.cmd == "guard" and not result.get("ok"):
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
