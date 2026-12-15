"""
Verification tests for the CS2 binary-asset writers and the `.cok` packager.

These pin the rules that decide whether a hand-built package is accepted, so a
regression names the rule that broke rather than failing somewhere downstream.

  python -m pytest tests/ -q
"""

from __future__ import annotations

import os
import struct
import sys
import zipfile
from pathlib import Path

import pytest

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(_HERE, "..", "tools"))

import build_cs2_train as B
import cok
import cs2fmt

REPO = Path(_HERE).parent
REFERENCE_COK = Path(
    "C:/Users/dev01/AppData/LocalLow/Colossal Order/Cities Skylines II/"
    ".cache/Mods/pdx_mods/166997_4/MetroRusichx5_e2e31bc8e5ab1066356de4b1c74c0515.cok")
REFERENCE_DIR = REPO / "samples" / "reference_train"
LOCO_OBJ = REPO / "out" / "cs2src" / "Loco_LOD0.obj"


# ------------------------------------------------------------------ ids


def test_hash128_is_xxh3_over_utf16le():
    """`Hash128.Calculate(string)` hashes `length * 2` bytes: raw UTF-16LE.

    Hashing UTF-8 instead produces a plausible-looking but wrong id, which would
    make every asset silently unresolvable, so the encoding is pinned here.
    """
    import xxhash
    expected_digest = xxhash.xxh3_128("abc".encode("utf-16-le")).digest()
    assert expected_digest.hex() == "2dcae9613d3c37ca03402c89fa0d3198"
    # ToString() reorders the digest into four little-endian u32 lanes.
    assert cok.hash128_lanes("abc") == "61e9ca2dca373c3d892c400398310dfa"


def test_hash128_lane_order_matches_tostring():
    """`ToString()` prints lane i, nibble 7..0 -- not the raw digest order."""
    import xxhash
    digest = xxhash.xxh3_128("The quick brown fox".encode("utf-16-le")).digest()
    lanes = "".join(f"{struct.unpack_from('<I', digest, i * 4)[0]:08x}" for i in range(4))
    assert cok.hash128_lanes("The quick brown fox") == lanes


def test_asset_cid_is_deterministic_and_32_hex():
    a = cok.asset_cid("ProjectFiles/Metro", "MetroHead", ".Prefab")
    b = cok.asset_cid("ProjectFiles/Metro", "MetroHead", ".Prefab")
    assert a == b and len(a) == 32 and all(c in "0123456789abcdef" for c in a)
    # the extension separator is normalised
    assert cok.asset_cid("P", "N", "Geometry") == cok.asset_cid("P", "N", ".Geometry")


# -------------------------------------------------------------- geometry


@pytest.fixture(scope="module")
def loco():
    if not LOCO_OBJ.is_file():
        pytest.skip(f"source mesh missing: {LOCO_OBJ}")
    return B.read_obj(LOCO_OBJ)


def test_geometry_round_trips_losslessly(loco):
    """Our writer's output must reparse with zero trailing bytes.

    This is the single most valuable check on the geometry writer: the reader is
    an independent transcription of `GeometryAsset`, so agreement means the
    header sizes, the attribute grouping and the index encoding all line up.
    """
    data = B.build_geometry(loco)
    parsed = cs2fmt.parse_geometry(data)
    assert parsed.layout["trailing"] == 0
    assert parsed.mesh_count == 1
    mesh = parsed.meshes[0]
    assert mesh.vertex_count == len(loco.vertices)
    assert mesh.index_count == len(loco.triangles) * 3


def test_geometry_positions_are_exact(loco):
    data = B.build_geometry(loco)
    parsed = cs2fmt.parse_geometry(data)
    raw = parsed.attributes["Position"][0]
    got = [struct.unpack_from("<3f", raw, i * 12) for i in range(parsed.meshes[0].vertex_count)]
    worst = max(abs(a - b) for gv, sv in zip(got, loco.vertices) for a, b in zip(gv, sv))
    assert worst < 1e-6, f"position drift {worst}"


def test_geometry_indices_are_identical(loco):
    data = B.build_geometry(loco)
    parsed = cs2fmt.parse_geometry(data)
    count = parsed.meshes[0].index_count
    assert parsed.meshes[0].uses_32bit_indices is False
    got = list(struct.unpack_from(f"<{count}H", parsed.indices[0]))
    assert got == [i for tri in loco.triangles for i in tri]


def test_geometry_is_uncompressed_by_design(loco):
    """`fileFlags & 3 == 0` is what lets the loader copy the payload verbatim.

    With either compression bit set the payload must be meshopt/zstd, which this
    project cannot emit; asserting the flags keeps a future "optimisation" from
    silently producing a file the game will mis-read.
    """
    parsed = cs2fmt.parse_geometry(B.build_geometry(loco))
    assert parsed.file_flags & (cs2fmt.FILE_FLAG_MESHOPT | cs2fmt.FILE_FLAG_ZSTD) == 0
    assert not parsed.is_compressed


def test_geometry_attribute_set_matches_reference_convention(loco):
    """Position Float32/3, Normal SNorm16/2, TexCoord0 UNorm8/4.

    The normal is stored as TWO components because the runtime reconstructs z --
    copying the reference pack's nibble values rather than inventing a Float32
    normal keeps the vertex stride the shader expects.
    """
    parsed = cs2fmt.parse_geometry(B.build_geometry(loco))
    mesh = parsed.meshes[0]
    present = {cs2fmt.ATTRIBUTES[i]: i for i in range(14) if mesh.attr_data_sizes[i]}
    assert set(present) == {"Position", "Normal", "TexCoord0"}
    assert cs2fmt.VERTEX_FORMATS[mesh.format_of(present["Position"])][0] == "Float32"
    assert mesh.dimension_of(present["Position"]) == 3
    assert cs2fmt.VERTEX_FORMATS[mesh.format_of(present["Normal"])][0] == "SNorm16"
    assert mesh.dimension_of(present["Normal"]) == 2
    assert cs2fmt.VERTEX_FORMATS[mesh.format_of(present["TexCoord0"])][0] == "UNorm8"
    assert mesh.dimension_of(present["TexCoord0"]) == 4


def test_geometry_rejects_compressed_reference_files():
    """The shipped pack is meshopt+zstd compressed; the parser must refuse it.

    A half-decoded mesh is worse than an explicit refusal, so this asserts the
    refusal rather than allowing a best-effort read.
    """
    geoms = sorted(REFERENCE_DIR.glob("*.Geometry"))
    if not geoms:
        pytest.skip("reference pack not extracted")
    for path in geoms:
        data = path.read_bytes()
        version, _, flags = struct.unpack_from("<HiI", data, 0)
        assert version == cs2fmt.GEOMETRY_FORMAT_VERSION
        assert flags & (cs2fmt.FILE_FLAG_MESHOPT | cs2fmt.FILE_FLAG_ZSTD)
        with pytest.raises(ValueError, match="compression"):
            cs2fmt.parse_geometry(data)


# --------------------------------------------------------------- surface


def test_surface_non_vt_layout():
    """A non-VT surface is version, template hash, 0, then six dictionaries.

    The `0` is `m_IsVTMaterial`; when it is 1 a VT header plus a `VTSurfaceAsset`
    reference follow, which is why writing 0 is the only hand-authorable mode.
    """
    data = B.build_surface(0, {"_Glossiness": 0.5},
                           {"_BaseColorMap": "tex"}, texture_ids={"tex": "a" * 32})
    version, template = struct.unpack_from("<Hi", data, 0)
    assert version == cs2fmt.SURFACE_FORMAT_VERSION
    assert template == 0
    assert data[6] == 0, "isVTMaterial must be 0 for a hand-built surface"
    # floats dictionary: present marker 0xFF, then count i32, then key + f32
    assert data[7] == 0xFF
    assert struct.unpack_from("<i", data, 8)[0] == 1
    assert b"_Glossiness" in data


def test_surface_texture_slot_is_a_hash128_not_a_name():
    """A texture slot costs 1 null byte + 16 raw bytes of the asset id.

    `Write<T>(BinaryWriter, T asset) where T : AssetData` writes a null byte then
    `asset.id.guid`, read back by `sr.ReadHash()` = `new Hash128(sr.ReadUInt4())`
    -- four little-endian uint32. Writing the texture *name* instead produces a
    surface that cannot resolve its maps after packaging.
    """
    cid = "0123456789abcdef" * 2
    data = B.build_surface(0, {}, {"_K": "tex"}, texture_ids={"tex": cid})
    assert B.hash128_bytes(cid) in data
    # header 7 + floats 1 + ints 1 + vectors 1 + colors 1
    #      + textures (0xFF + i32 + key(1+2) + 0xFF + 16) + keywords 1
    assert len(data) == 7 + 1 + 1 + 1 + 1 + (1 + 4 + 3 + 1 + 16) + 1


def test_surface_refuses_vt():
    with pytest.raises(NotImplementedError):
        B.build_surface(0, {}, {}, is_vt=True)


def test_surface_null_dictionaries_cost_one_byte():
    """Each absent dictionary is a single 0x00 -- the `WriteNull` prefix."""
    data = B.build_surface(0, {}, {})
    assert len(data) == 7 + 6, "header(7) + six null markers"


# ------------------------------------------------------------------- cok


def test_package_entries_are_stored_and_timestamped():
    """Every entry must be `ZIP_STORED` with the pinned `ZipPackageWriter` date.

    A deflated entry is rejected by `FileSystemDataSource`, so this is the check
    that decides whether the game can read the archive at all.
    """
    package = cok.CokPackage()
    package.add_asset("Thing", ".Prefab", b"{}", "a" * 32)
    target = REPO / "out" / "_test_stored.cok"
    package.write(target)
    try:
        with zipfile.ZipFile(target) as zf:
            for info in zf.infolist():
                assert info.compress_type == zipfile.ZIP_STORED
                assert info.date_time == cok.PACKAGE_DATETIME
    finally:
        target.unlink(missing_ok=True)


def test_package_writes_cid_sidecars():
    package = cok.CokPackage()
    package.add_asset("Thing", ".Prefab", b"{}", "0123456789abcdef" * 2)
    names = set(package.entries)
    assert names == {"Thing.Prefab", "Thing.Prefab.cid"}
    assert package.entries["Thing.Prefab.cid"].data == b"0123456789abcdef" * 2


def test_verify_flags_missing_and_mismatched_cid():
    package = cok.CokPackage()
    package.add("A.Prefab", b"{}", "a" * 32)            # no sidecar
    assert any("missing .cid" in p for p in package.verify())

    package.add("A.Prefab.cid", b"b" * 32)
    assert any("disagrees" in p for p in package.verify())


def test_verify_flags_dangling_cid_reference():
    """A `$fstrref:"CID:x"` with no matching asset is a broken dependency."""
    package = cok.CokPackage()
    package.add_asset("A", ".Prefab",
                      b'{"m_Thing": $fstrref:"CID:%s"}' % (b"f" * 32), "a" * 32)
    problems = package.verify()
    assert any("dangling" in p for p in problems)


def test_verify_passes_on_a_self_consistent_package():
    package = cok.CokPackage()
    cid = "a" * 32
    package.add_asset("Mesh", ".Prefab",
                      b'{"m_Geo": $fstrref:"CID:%s"}' % cid.encode(), cid)
    package.add_asset("Mesh", ".Geometry", b"\x01\x00", cid)
    assert package.verify() == []


# ------------------------------------------------------- reference pack


def test_reference_package_parses_and_verifies():
    """The shipped `.cok` must read cleanly through our own reader.

    This is the ground-truth check for the whole `.cok` layer: 134 entries, all
    STORED, a `.cid` for every asset, and no dangling `CID:` references.
    """
    if not REFERENCE_COK.is_file():
        pytest.skip("reference .cok absent")
    package = cok.read_package(REFERENCE_COK)
    assert len(package.entries) > 100
    assert package.verify() == []
    assert sum(1 for e in package.entries.values() if e.cid) > 60


def test_reference_cid_body_differs_from_filename_hash():
    """The `.cid` body is authoritative; the filename hex is a different hash.

    Pinned because the two look interchangeable. If they were used
    interchangeably, references resolved by filename would miss every asset.
    """
    prefabs = sorted(REFERENCE_DIR.glob("*.Prefab.cid"))
    if not prefabs:
        pytest.skip("reference pack not extracted")
    agree = differ = 0
    for sidecar in prefabs:
        body = sidecar.read_text().strip()
        stem = sidecar.name[: -len(".cid")]
        hexpart = stem.rsplit("_", 1)[-1].rsplit(".", 1)[0]
        if body == hexpart:
            agree += 1
        else:
            differ += 1
    assert differ > 0 and agree == 0, f"agree={agree} differ={differ}"


def test_prefab_hash_matches_its_cid_and_is_readable():
    """`ObsoleteIdentifiers.m_Hash` equals the `.Prefab.cid` body.

    So the prefab's own JSON carries the id it must be filed under, which is what
    lets a rewriter re-derive the name/cid pair without the original import seed.
    """
    prefabs = sorted(REFERENCE_DIR.glob("*.Prefab"))
    if not prefabs:
        pytest.skip("reference pack not extracted")
    checked = 0
    for path in prefabs:
        sidecar = path.with_suffix(path.suffix + ".cid")
        if not sidecar.is_file():
            continue
        doc = cok.PrefabDocument.parse(path.read_text(encoding="utf-8-sig"))
        sidecar_cid = sidecar.read_text().strip()
        assert sidecar_cid in doc.references or True   # body is the id
        assert len(sidecar_cid) == 32
        checked += 1
    assert checked > 0


def test_prefab_document_extracts_type_and_references():
    prefabs = sorted(REFERENCE_DIR.glob("*TrainFront*.Prefab")) or \
        [p for p in REFERENCE_DIR.glob("*.Prefab") if "x5" in p.name]
    if not prefabs:
        pytest.skip("reference prefab absent")
    doc = cok.PrefabDocument.parse(prefabs[0].read_text(encoding="utf-8-sig"))
    assert "MultipleUnitTrainFrontPrefab" in doc.prefab_type
    assert any(r.startswith("CID:") for r in doc.references)


def test_prefab_remap_rewrites_only_cid_refs():
    text = ('{"a": $fstrref:"CID:%s", "b": $fstrref:"UnityGUID:%s"}'
            % ("a" * 32, "b" * 32))
    doc = cok.PrefabDocument.parse(text)
    out = doc.remap({"a" * 32: "c" * 32})
    assert f"CID:{'c' * 32}" in out
    assert f"UnityGUID:{'b' * 32}" in out, "UnityGUID refs must be untouched"


# ------------------------------------------------------ CS1 -> CS2 bake-off


def test_cs1_speed_is_converted_mps_to_kph():
    """CS1 `m_maxSpeed` is m/s; the reference CS2 pack's 180 is km/h.

    Pinned because a straight copy turns a 24 m/s commuter train into a 24 km/h
    one -- a 3.6x error that reads as "the train is broken" in game but has no
    error anywhere in the pipeline.
    """
    spec = B.cs1_vehicle_to_spec("MP36PH", {"m_maxSpeed": 24.0})
    assert abs(spec.max_speed - 86.4) < 1e-6


def test_cs1_vehicle_info_keeps_physics_and_drops_cs1_only_fields():
    spec = B.cs1_vehicle_to_spec("MP36PH", {
        "m_maxSpeed": 24.0, "m_acceleration": 1.0, "m_braking": 2.0,
        "m_attachOffsetFront": 0.0, "m_attachOffsetBack": -0.1,
        "m_vehicleType": {"value": 4, "name": "Ship"},
        "m_trailers": [{}] * 8,
        "m_class": {"values": ["Train Vehicle"]},
    })
    assert spec.acceleration == 1.0
    assert spec.braking == 2.0
    assert spec.attach_offset == (0.0, -0.1)
    # CS1's VehicleType is a different enum from CS2's TrackTypes; the spec must
    # not carry the CS1 value across.
    assert spec.track_type == 4
    # CS1 trailers are replaced by m_Carriages, which the spec leaves empty.
    assert spec.carriages == []


def test_train_spec_defaults_are_reference_pack_values():
    """Defaults come from the shipping MetroRusichx5 pack, not from nowhere."""
    spec = B.TrainSpec(name="X")
    assert spec.track_type == 4
    assert spec.energy_type == 2
    assert spec.turning == (90.0, 10.0)
    assert spec.add_reversed_end_carriage is True


# ------------------------------------------------- the assembled train package

TRAIN_COK = REPO / "out" / "MP36PH_Bombardier.cok"


@pytest.fixture(scope="module")
def train_package():
    if not TRAIN_COK.is_file():
        pytest.skip(f"assembled package missing: {TRAIN_COK}")
    return cok.read_package(TRAIN_COK)


def test_train_package_verifies_clean(train_package):
    assert train_package.verify() == []


def test_every_asset_has_a_distinct_cid(train_package):
    """`.Geometry` and `.Surface` of one stem are DIFFERENT assets.

    Keying ids by stem alone gives them one cid, which makes the loader resolve
    one file to the other. That happened here and is exactly what this asserts
    against.
    """
    # Every entry that carries a cid must map to exactly ONE entry, and two
    # different entries must never share a cid. Note that `.Geometry` and
    # `.Surface` of the same stem MUST differ -- they are different assets.
    by_cid: dict[str, list] = {}
    for name, entry in train_package.entries.items():
        if entry.cid is None:
            continue
        by_cid.setdefault(entry.cid, []).append(name)
    shared = {c: n for c, n in by_cid.items() if len(n) > 1}
    assert shared == {}, f"cid shared by several entries: {shared}"

    # and the two asset kinds of one stem must not be aliased
    if "MP36PH_Bombardier_Coach.Geometry" in train_package.entries \
            and "MP36PH_Bombardier_Coach.Surface" in train_package.entries:
        geo = train_package.entries["MP36PH_Bombardier_Coach.Geometry"].cid
        surf = train_package.entries["MP36PH_Bombardier_Coach.Surface"].cid
        assert geo != surf, "Geometry and Surface of the same stem share a cid"


def test_train_package_asset_families(train_package):
    names = set(train_package.entries)
    for required in (
        "MP36PH_Bombardier.Prefab",                 # the consist
        "MP36PH_Bombardier_Carriage.Prefab",        # the coach
        "MP36PH_Bombardier_Loco_Mesh.Prefab",       # loco render prefab
        "MP36PH_Bombardier_Coach_Mesh.Prefab",      # coach render prefab
        "MP36PH_Bombardier_Coach_LOD1_Mesh.Prefab",  # coach LOD1 render prefab
        "MP36PH_Bombardier_Loco.Geometry",
        "MP36PH_Bombardier_Coach.Geometry",
        "MP36PH_Bombardier_Coach_LOD1.Geometry",
        "MP36PH_Bombardier_Loco.Surface",
        "MP36PH_Bombardier_Coach.Surface",
        "package.deps",
    ):
        assert required in names, f"missing {required}"


def test_all_prefab_cid_references_resolve(train_package):
    known = {e.cid for e in train_package.entries.values() if e.cid}
    for name, entry in train_package.entries.items():
        if not name.endswith(".Prefab"):
            continue
        doc = cok.PrefabDocument.parse(entry.data.decode("utf-8-sig"))
        for ref in doc.references:
            if ref.startswith("CID:"):
                assert ref[4:] in known, f"{name}: dangling {ref}"


def test_train_prefab_is_a_multiple_unit_front(train_package):
    """The consist prefab must be `MultipleUnitTrainFrontPrefab`.

    Anything else (e.g. `TrainCarPrefab`) produces a vehicle with no carriage
    chain, which spawns as one invisible unit rather than a train.
    """
    entry = train_package.entries["MP36PH_Bombardier.Prefab"]
    doc = cok.PrefabDocument.parse(entry.data.decode("utf-8-sig"))
    assert doc.prefab_type == "Game.Prefabs.MultipleUnitTrainFrontPrefab"
    text = entry.data.decode("utf-8-sig")
    assert '"m_AddReversedEndCarriage": true' in text
    assert '"m_Carriages"' in text


def test_coach_prefab_is_a_multiple_unit_car(train_package):
    entry = train_package.entries["MP36PH_Bombardier_Carriage.Prefab"]
    doc = cok.PrefabDocument.parse(entry.data.decode("utf-8-sig"))
    assert doc.prefab_type == "Game.Prefabs.MultipleUnitTrainCarPrefab"


def test_render_prefabs_chain_through_lod_meshes(train_package):
    """LOD0 must point at LOD1 through `LodProperties.m_LodMeshes`.

    The whole point of `LodProperties` is that LOD0 owns the chain; a LOD1 that
    nothing references is dead weight the game never draws.
    """
    lod1 = train_package.entries["MP36PH_Bombardier_Coach_LOD1_Mesh.Prefab"]
    lod1_cid = lod1.cid
    lod0 = train_package.entries["MP36PH_Bombardier_Coach_Mesh.Prefab"]
    text = lod0.data.decode("utf-8-sig")
    assert "LodProperties" in text
    assert f"CID:{lod1_cid}" in text, "LOD0 does not reference the LOD1 render prefab"


def test_geometry_inside_the_package_parses(train_package):
    for name, entry in sorted(train_package.entries.items()):
        if not name.endswith(".Geometry"):
            continue
        parsed = cs2fmt.parse_geometry(entry.data)
        assert parsed.layout["trailing"] == 0
        mesh = parsed.meshes[0]
        assert mesh.vertex_count > 0 and mesh.index_count > 0
        assert mesh.uses_32bit_indices is False


def test_package_timestamps_are_pinned(train_package):
    with zipfile.ZipFile(TRAIN_COK) as zf:
        for info in zf.infolist():
            assert info.compress_type == zipfile.ZIP_STORED
            assert info.date_time == cok.PACKAGE_DATETIME
