"""Pin the two defects that stopped the pinned-GUID test-city boot working.

Both were found the hard way: the tool reported success, the game reached the
main menu instead of the city, and the only evidence was a WARN in
`FileSystem.log` plus a `Couldn't load '<guid>'. Asset doesn't exist!` in
`SceneFlow.log`. These tests make each failure a red test rather than a log-dig.

They are pure file-format tests: no game, no network, no `Saves/` folder.
"""
import json
import math
import re
import zipfile

import pytest

import testcity


GAME_STORED = 0  # zipfile.ZIP_STORED


def _make_source_save(path, name, *, compress=zipfile.ZIP_STORED):
    """Write a minimal save package shaped like one the game writes.

    The shape matters: a real save carries three entry/cid pairs, and the bug in
    `retarget` was about a `.cid` whose base entry got RENAMED and then escaped
    the suffix match, so a source with more than one entry name is what exposes
    it.
    """
    meta = {
        "cityName": name,
        "autoSave": True,
        "mapName": None,
        "population": 0,
        "modsEnabled": [],
        "prefabReferences": {},
        "saveGameData": "0" * 32,
        "preview": "1" * 32,
        "options": {"leftHandTraffic": False},
    }
    with zipfile.ZipFile(path, "w", compress) as z:
        for suffix in ("Texture", "SaveGameMetadata", "SaveGameData"):
            entry = f"{name}.{suffix}"
            body = json.dumps(meta) if suffix == "SaveGameMetadata" else b"payload"
            z.writestr(entry, body)
            z.writestr(entry + ".cid", "a" * 32)


def test_retarget_writes_every_member_stored(tmp_path):
    """A retargeted package must contain only STORED members.

    `FileSystemDataSource` reads packaged assets straight out of the archive and
    refuses a compressed one:

        Asset ...<name>.cok:<name>.SaveGameData in FileSystemDataSource uses
        compression method Deflated that is not supported

    The asset then never registers, `AssetDatabase.global.TryGetAsset(guid)`
    misses, `GameManager.AutoLoad` logs `Couldn't load '<guid>'. Asset doesn't
    exist!` and the boot silently lands on the main menu. DEFLATED looks
    harmless -- it is valid zip and every other consumer accepts it -- which is
    exactly why this needs a test rather than a careful reading.
    """
    src = tmp_path / "Source City.cok"
    dst = tmp_path / "Target City.cok"
    _make_source_save(src, "Source City")

    testcity.retarget(src, dst, "Target City")

    with zipfile.ZipFile(dst) as z:
        methods = {info.filename: info.compress_type for info in z.infolist()}
    compressed = {name: m for name, m in methods.items() if m != GAME_STORED}
    assert not compressed, (
        "retarget wrote compressed members, which FileSystemDataSource rejects: "
        f"{compressed}. Use zipfile.ZIP_STORED."
    )


def test_retarget_leaves_no_orphan_cid(tmp_path):
    """No `.cid` may survive whose base entry was renamed away.

    A `.cid` sidecar carries an asset's GUID. `retarget` renames every entry to
    `<target>.<suffix>`, but a `.cid` does not itself end in a known suffix, so
    the old code copied it through verbatim. The package then carried both the
    new GUIDs and stale stubs pointing at the SOURCE save's identity, which is a
    second way for the pinned `-startGame` GUID to fail to resolve.
    """
    src = tmp_path / "Source City.cok"
    dst = tmp_path / "Target City.cok"
    _make_source_save(src, "Source City")

    testcity.retarget(src, dst, "Target City")

    with zipfile.ZipFile(dst) as z:
        names = set(z.namelist())
    orphans = sorted(n for n in names if n.endswith(".cid") and not n.startswith("Target City."))
    assert not orphans, (
        "retarget left .cid sidecars that point at the source save's identity: "
        f"{orphans}"
    )


def test_retarget_pins_the_expected_guids(tmp_path):
    """The GUIDs must be the constants AGENTS.md and `-startGame=` quote."""
    src = tmp_path / "Source City.cok"
    dst = tmp_path / "Target City.cok"
    _make_source_save(src, "Source City")

    testcity.retarget(src, dst, "Target City")

    with zipfile.ZipFile(dst) as z:
        got = {
            name: z.read(name).decode("utf-8")
            for name in z.namelist()
            if name.endswith(".cid")
        }
    expected = {
        "Target City.Texture.cid": testcity.PINNED_GUIDS["Texture"],
        "Target City.SaveGameMetadata.cid": testcity.PINNED_GUIDS["SaveGameMetadata"],
        "Target City.SaveGameData.cid": testcity.PINNED_GUIDS["SaveGameData"],
    }
    assert got == expected


def test_retarget_pins_metadata_identity_and_disables_autosave(tmp_path):
    """The metadata must name the test city, its own data, and never autosave.

    `autoSave: false` is the safety property that makes it acceptable to install
    the test city into the operator's `Saves/` folder at all: a booted test city
    must not be able to rotate or overwrite anything they care about.
    """
    src = tmp_path / "Source City.cok"
    dst = tmp_path / "Target City.cok"
    _make_source_save(src, "Source City", compress=zipfile.ZIP_DEFLATED)

    testcity.retarget(src, dst, "Target City")

    with zipfile.ZipFile(dst) as z:
        raw = z.read("Target City.SaveGameMetadata").decode("utf-8-sig")
    meta = json.loads(raw)
    assert meta["cityName"] == "Target City"
    assert meta["autoSave"] is False
    assert meta["saveGameData"] == testcity.PINNED_GUIDS["SaveGameData"]
    assert meta["preview"] == testcity.PINNED_GUIDS["Texture"]


def test_start_game_guid_is_the_metadata_guid():
    """`-startGame=` must name the SaveGameMetadata asset, not the package.

    `GameManager.AutoLoad(Colossal.Hash128 guid)` looks the GUID up with
    `AssetDatabase.global.TryGetAsset`, and the thing that can be loaded is the
    metadata asset -- `AutoLoad(IAssetData)` switches on `SaveGameMetadata`. The
    package GUID resolves to a different asset entirely, so using it here is a
    silent main-menu boot.
    """
    assert testcity.START_GAME_GUID == testcity.PINNED_GUIDS["SaveGameMetadata"]
    assert testcity.START_GAME_GUID != testcity.PINNED_GUIDS["package"]


@pytest.mark.parametrize("suffix", testcity.ENTRY_SUFFIXES)
def test_suffix_of_strips_the_cid_extension(suffix):
    """`_suffix_of` must see through the `.cid` postfix.

    This is the one-line cause of the orphan-sidecar bug: without the strip, a
    sidecar matched no suffix and took the "carry through unchanged" branch.
    """
    assert testcity._suffix_of(f"Any Name.{suffix}") == suffix
    assert testcity._suffix_of(f"Any Name.{suffix}.cid") == suffix
    assert testcity._suffix_of("Any Name.UnknownThing") is None


def test_shot_point_lies_on_the_built_loop():
    """`testcity.py shot` places the prefab on a point that must be on the track.

    The camera target and the spawn point are the one thing every live check
    depends on: aim at grass and the screenshot proves nothing. `shot` derives
    that point from `SHOT_POINT`, which is one radius due west of the loop centre
    — on the straight between two ring corners. This test keeps the Python
    constants and the mod's `kCentre`/`kRadius` from drifting apart, because a
    mismatch would move the spawn off the ballast silently.
    """
    cx, cz = testcity.RAIL_CENTRE
    sx, sz = testcity.SHOT_POINT
    distance = math.hypot(sx - cx, sz - cz)
    assert distance == pytest.approx(testcity.RAIL_RADIUS), (
        "the shot point is not on the loop: it is "
        f"{distance:.1f} m from the centre, but the ring's radius is "
        f"{testcity.RAIL_RADIUS} m"
    )


def test_mod_constants_match_the_tool_constants():
    """The mod's ring and the tool's ring must be the same ring.

    `TestCityBuilderSystem.cs` hard-codes `kCentre = float2(200, 200)` and
    `kRadius = 60f`; `testcity.py` hard-codes `RAIL_CENTRE` and `RAIL_RADIUS`
    to place things into it. Nothing in either language links them, so this
    reads the C# source and compares the numbers.
    """
    cs = (testcity.mod_source_dir() / "TestCityBuilderSystem.cs").read_text(encoding="utf-8")

    centre = re.search(r"kCentre\s*=\s*new\s+float2\(\s*([-\d.]+)f?\s*,\s*([-\d.]+)f?\s*\)", cs)
    radius = re.search(r"kRadius\s*=\s*([-\d.]+)f", cs)
    assert centre and radius, "could not find kCentre/kRadius in TestCityBuilderSystem.cs"

    assert float(centre.group(1)) == pytest.approx(testcity.RAIL_CENTRE[0])
    assert float(centre.group(2)) == pytest.approx(testcity.RAIL_CENTRE[1])
    assert float(radius.group(1)) == pytest.approx(testcity.RAIL_RADIUS)


def test_mod_gate_fails_closed_without_an_arm_file():
    """The builder must refuse unless boot/rail armed it.

    This city has no name to check — retargeting rewrote the metadata but the
    `SaveGameData` member still contains no "CS1CRP Test City" (0 occurrences in
    34,012,486 bytes), and `CityConfigurationSystem.cityName` reads back `""` in
    game. So the only thing separating "our test city" from an operator's city is
    the arm file, and the guard has to be a refusal, not a warning.
    """
    cs = (testcity.mod_source_dir() / "TestCityBuilderSystem.cs").read_text(encoding="utf-8")

    assert "Control.IsArmed()" in cs, "the builder no longer checks the arm file"
    # The refusal must come before any emission, otherwise the arm is decoration.
    guard = cs.index("Control.IsArmed()")
    for emitter in ("EmitCourse", "EmitStation"):
        call = cs.index(emitter + "(", guard) if emitter + "(" in cs[guard:] else -1
        assert call > guard, f"{emitter} is reachable without passing the arm gate"


# ---------------------------------------------------------- reading the identity
#
# `asset_identity` is the function `live_shot.require_test_city` uses to decide
# whether the loaded save *is* the test city. Two properties matter and they pull
# in opposite directions: a bare `(Kind:guid)` (no `$price`, no assetdb path -- the
# shape of every short log line and fixture) must parse, and a GUID that merely
# *appears* inside a longer string must not. Both are pinned here, on the function
# rather than on a caller, because the caller is what changed last time.

_PINNED = "c51c00000000000000000000000000a1"


@pytest.mark.parametrize("asset", [
    f"CS1CRP Test City (SaveGameMetadata:{_PINNED})",                     # bare group
    f"CS1CRP Test City (SaveGameMetadata:{_PINNED} $334)",
    f"CS1CRP Test City (SaveGameMetadata:{_PINNED} $334 [assetdb://user/Saves/x/y.cok])",
    f"CS1CRP Test City (SaveGameMetadata:{_PINNED.upper()})",             # upper-case hex
])
def test_a_bare_and_a_full_asset_group_both_yield_the_identity(asset):
    assert testcity.asset_identity(asset) == ("SaveGameMetadata", _PINNED)


@pytest.mark.parametrize("asset", [
    None,
    "",
    "Starting game from 'None'",
    f"CS1CRP Test City (SaveGameMetadata:{_PINNED}x)",        # GUID is not the field
    f"CS1CRP Test City (SaveGameMetadata:{_PINNED[:31]})",    # one hex digit short
])
def test_an_identity_that_is_not_the_whole_field_is_unknown(asset):
    """Unknown, not wrong: `is_pinned_asset` maps it to None and the guard refuses."""
    assert testcity.asset_identity(asset) == (None, None)
    assert testcity.is_pinned_asset(asset) is None


def test_the_guid_inside_a_path_is_not_the_identity():
    """The substring check's false positive, on the function that replaced it.

    `TEST_CITY_GUID in asset` is true here, and this asset belongs to someone else:
    the GUID is in the *file name*, not the `(Kind:guid` field.
    """
    asset = (f"DemoCity (SaveGameMetadata:{'b' * 32} $9 "
             f"[assetdb://user/Saves/00000000000000001/{_PINNED}.cok])")
    kind, guid = testcity.asset_identity(asset)
    assert (kind, guid) == ("SaveGameMetadata", "b" * 32)
    assert testcity.is_pinned_asset(asset) is False
    assert _PINNED in asset, "the fixture is not testing what it claims unless it does"
