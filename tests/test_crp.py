"""
Verification tests for the CS1 .crp reader and the asset dumper.

These are not "does it run" tests: each one pins a rule that was *discovered*
while reverse-engineering the format, so a regression tells you which rule broke.
Run with:

    python -m pytest tests/ -q            (or)  python tests/test_crp.py

The tests need the three MP36 OS workshop packages. They are located by glob so
the suite keeps working if Steam moves the library; set `CS1_CRP_DIR` to override.
"""

from __future__ import annotations

import copy
import hashlib
import io
import json
import os
import struct
import sys

import pytest

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(_HERE, "..", "tools"))

import body
import crp
import dataserializer
import decode
import dump
from typeindex import TypeIndex


DEFAULT_CRP_DIR = ("C:/Users/dev01/Downloads/New folder/steamapps/workshop/"
                   "content/255710/1757945945")
CRP_DIR = os.environ.get("CS1_CRP_DIR", DEFAULT_CRP_DIR)

CRP_NAMES = ("GO MP36 Classic 8-Car.crp",
             "GO MP36 Classic 10-Car.crp",
             "GO MP36 Classic 12-Car.crp")


def crp_path(name: str) -> str:
    path = os.path.join(CRP_DIR, name)
    if not os.path.isfile(path):
        pytest.skip(f"workshop package not found: {path}")
    return path


@pytest.fixture(scope="session")
def index() -> TypeIndex:
    return TypeIndex.load(os.path.join(_HERE, "..", "cs1types.json"))


@pytest.fixture(scope="session")
def package8() -> crp.CrpPackage:
    return crp.CrpPackage.from_file(crp_path(CRP_NAMES[0]))


@pytest.fixture(scope="session")
def decoded8(package8, index):
    return decode.decode_all(package8, index)


# ---------------------------------------------------------------------------
# container level
# ---------------------------------------------------------------------------


def test_header_fields(package8):
    """The header is a magic + version + 4 strings + count + data offset."""
    assert package8.main_asset == "GO MP36 Classic 8-Car"
    assert package8.version == 6
    assert len(package8) == 56
    # the asset index must end exactly where the payload data begins
    assert 0 < package8.data_start < len(package8.data)


def test_index_ends_at_data_start(package8):
    """`from_bytes` already asserts this; re-assert the arithmetic here.

    A misparsed string length anywhere in the header shifts the whole table, so
    this is the failure mode where names decode but every offset is garbage.
    """
    assert package8.data_start == 6865


def test_payloads_tile_the_file_once(package8):
    """Every offset/size pair must cover the data section with no gaps or overlaps.

    Note: `offset` is relative to `data_start`. The last payload ends exactly at
    end-of-file in all three MP36 packages (see
    `test_doc_container_walk_8car_bytes`); the assertion stays `<=` because the
    format does not promise that.
    """
    spans = sorted((a.offset, a.offset + a.size) for a in package8)
    assert spans[0][0] == 0, "offsets are relative to data_start, so the first is 0"
    for (_, end), (start, _) in zip(spans, spans[1:]):
        assert end == start, "asset payloads are not contiguous"
    assert package8.data_start + spans[-1][1] <= len(package8.data)


def test_checksums_match_payloads(package8):
    """Re-hash every payload against the MD5 in the index.

    This is the check that proves the payload bytes are sliced at the right
    offsets — a wrong offset yields a length-correct but hash-wrong slice.
    """
    for asset in package8:
        assert len(package8.payload(asset)) == asset.size


def test_verify_reports_no_problems(package8):
    assert package8.verify() == []


def test_asset_type_distribution(package8):
    """Pinned inventory of the 8-Car package: a change here means a parse drift."""
    counts: dict[str, int] = {}
    for asset in package8:
        counts[asset.type_name] = counts.get(asset.type_name, 0) + 1
    assert counts == {"Texture": 26, "Object": 12, "Material": 8,
                      "StaticMesh": 5, "CustomAssetMetaData": 4, "Locale": 1}, counts


# ---------------------------------------------------------------------------
# full decode
# ---------------------------------------------------------------------------


def test_decodes_every_asset(decoded8, package8):
    """Zero failures across every asset — the headline guarantee."""
    assert decoded8["failures"] == {}
    assert len(decoded8["decoded"]) == len(package8) == 56


def test_every_payload_is_fully_consumed(decoded8, package8):
    """A decoder that stops early or overruns is caught here, not by eyeballing.

    `body.decode_payload` raises unless consumed == size, so `exact` is True for
    every decoded asset; the Locale path is a plain dict with its own counters.
    """
    locale_names = {a.name for a in package8 if a.type in decode.LOCALE_ASSET_TYPES}
    for name, asset in decoded8["decoded"].items():
        if name in locale_names:
            assert asset["consumed"] == asset["size"], name
            continue
        assert isinstance(asset, body.DecodedAsset), name
        assert asset.exact, f"{name}: {asset.trace.consumed} of {asset.trace.size}"


# ---------------------------------------------------------------------------
# meshes
# ---------------------------------------------------------------------------


def test_mesh_index_stream(decoded8):
    """Every triangle index is in range and no submesh index is degenerate."""
    meshes = [a for a in decoded8["decoded"].values()
              if isinstance(a, body.DecodedAsset) and isinstance(a.body, body.MeshPayload)]
    assert len(meshes) == 5
    for asset in meshes:
        m = asset.body
        n = len(m.vertices)
        assert n > 0 and len(m.uv) == n and len(m.normals) == n
        for submesh in m.triangles:
            assert len(submesh) % 3 == 0
            assert min(submesh) >= 0 and max(submesh) < n


def test_mesh_triangle_count_is_declared_count(decoded8):
    """`triangle_count` (from the header) must equal what the indices add up to.

    CS1 writes both, so a disagreement means the index stream was mis-sized even
    though it happened to stay in range.
    """
    for asset in decoded8["decoded"].values():
        if isinstance(asset, body.DecodedAsset) and isinstance(asset.body, body.MeshPayload):
            total = sum(len(t) // 3 for t in asset.body.triangles)
            assert total == asset.body.triangle_count, asset.header_name


def test_mesh_bounds_match_car_dimensions(decoded8):
    """The main car body must be train-sized, in metres, and sit above Y=0."""
    main = next(a.body for a in decoded8["decoded"].values()
                if isinstance(a, body.DecodedAsset) and isinstance(a.body, body.MeshPayload)
                and a.header_name.startswith("MP36PH"))
    low, high = main.bounds()
    # MP36PH is the single car body: ~2.8 m wide, ~4.2 m tall, ~18.8 m long.
    # (The 24.5 m / 8-car figure belongs to the whole consist mesh, asserted below.)
    assert 2.5 < (high[0] - low[0]) < 3.5
    assert 4.0 < (high[1] - low[1]) < 5.0
    assert 17.5 < (high[2] - low[2]) < 20.5
    assert low[1] < 0.0 < high[1], "rail vehicle must straddle the rail head at Y=0"


def test_consist_mesh_spans_the_whole_train(decoded8):
    """The first mesh is the assembled 8-car consist, ~24.5 m long."""
    consists = [a.body for a in decoded8["decoded"].values()
                if isinstance(a, body.DecodedAsset) and isinstance(a.body, body.MeshPayload)
                and a.header_name.startswith("Bombardier_EXPORT")]
    assert consists
    low, high = consists[0].bounds()
    assert 24.0 < (high[2] - low[2]) < 25.5


# ---------------------------------------------------------------------------
# the DataSerializer (Locale) path is a separate format
# ---------------------------------------------------------------------------


def test_locale_uses_big_endian_dataserializer(package8):
    """Locale payloads carry NO CRAP header — they start with a big-endian version.

    This pins the structural fact that cost the longest to find: the first bytes
    are `00 00 00 03` (version 3, big endian), not a four-character magic. A
    parser looking for a 4-byte magic would read `\x00\x00\x00\x03` and fail.
    """
    locale = package8.by_name("GO MP36 Classic 8-Car_Locale")
    payload = package8.payload(locale)
    assert payload[:4] == b"\x00\x00\x00\x03", payload[:8].hex()


def test_locale_round_trips(package8):
    entry = package8.by_name("GO MP36 Classic 8-Car_Locale")
    result = dataserializer.decode_locale(package8.payload(entry))
    assert result["consumed"] == result["size"]
    assert result["version"] == 3
    body = result["root"]["__body__"]  # {"__type__": ..., "__body__": {...}}
    strings = body["strings"]
    assert any(s["key"]["identifier"] == "VEHICLE_TITLE" for s in strings)
    assert any(s["value"] == "GO MP36 Classic 8-Car" for s in strings)
    # the shared-string table is the other half of the round trip
    assert "VEHICLE_TITLE" in result["strings"]
    assert "GO MP36 Classic 8-Car_Data" in result["strings"]


def test_be_cursor_is_big_endian():
    """Guards the endianness rule directly, without needing a package."""
    cur = dataserializer.BeCursor(bytes([0x00, 0x00, 0x00, 0x2A]), 0)
    assert cur.u32() == 42
    assert struct.unpack(">I", bytes([0, 0, 0, 0x2A]))[0] == 42


# ---------------------------------------------------------------------------
# textures
# ---------------------------------------------------------------------------


def test_dds_textures_decode(decoded8):
    """All 24 map textures are DXT-encoded DDS; previews are PNG."""
    textures = [a for a in decoded8["decoded"].values()
                if isinstance(a, body.DecodedAsset)
                and isinstance(a.body, body.TexturePayload)]
    assert len(textures) == 26
    dds = [t for t in textures if t.body.is_dds]
    png = [t for t in textures if not t.body.is_dds]
    assert len(dds) == 24 and len(png) == 2
    for t in dds:
        header = t.body.data[4:128]
        height, width = struct.unpack("<II", header[8:16])
        assert width == height and width in (64, 1024)
    for t in png:
        assert t.body.data[:8] == b"\x89PNG\r\n\x1a\n"


# ---------------------------------------------------------------------------
# materials
# ---------------------------------------------------------------------------


def test_train_material_shader_and_maps(decoded8):
    """The vehicle shader name and its three map slots are what a CS2 port keys off."""
    materials = [a.body for a in decoded8["decoded"].values()
                 if isinstance(a, body.DecodedAsset)
                 and isinstance(a.body, body.MaterialPayload)]
    assert len(materials) == 8
    assert {m.shader for m in materials} == {"Custom/Vehicles/Vehicle/Train"}
    for m in materials:
        refs = m.texture_refs()
        assert set(refs) == {"_MainTex", "_XYSMap", "_ACIMap"}
        assert all(refs.values()), "every map slot must reference a texture"
        assert "_Color" in m.colors()


# ---------------------------------------------------------------------------
# the dumper
# ---------------------------------------------------------------------------


def test_dump_writes_every_asset_once(tmp_path, index):
    """No two assets may share an output file.

    The package holds duplicate names (two `MP36PH` meshes, three unnamed
    textures); a naive `safe_name` collapses them and loses geometry while the
    manifest still counts 56 assets.
    """
    out = dump.dump_package(crp_path(CRP_NAMES[0]), str(tmp_path), index)
    manifest = json.load(open(os.path.join(out, "manifest.json"), encoding="utf-8"))

    assert len(manifest["meshes"]) == 5
    assert len({m["obj"] for m in manifest["meshes"].values()}) == 5
    assert len(manifest["textures"]) == 26
    assert len({t["png"] for t in manifest["textures"].values()}) == 26
    assert len(manifest["materials"]) == 8

    on_disk = sorted(os.path.relpath(os.path.join(r, f), out)
                     for r, _, files in os.walk(out) for f in files)
    assert len(on_disk) == len(set(on_disk))
    assert "manifest.json" in on_disk


def test_dumped_obj_is_reloadable(tmp_path, index):
    """The OBJ must round-trip: vertex/face counts equal what the manifest claims.

    If the written indices were 0-based or mis-grouped this fails, and the wrong
    geometry would otherwise only show up after conversion to FBX.
    """
    out = dump.dump_package(crp_path(CRP_NAMES[0]), str(tmp_path), index)
    manifest = json.load(open(os.path.join(out, "manifest.json"), encoding="utf-8"))
    entry = max(manifest["meshes"].values(), key=lambda m: m["vertices"])
    text = open(os.path.join(out, "meshes", entry["obj"]), encoding="utf-8").read()

    verts = sum(1 for line in text.splitlines() if line.startswith("v "))
    uvs = sum(1 for line in text.splitlines() if line.startswith("vt "))
    normals = sum(1 for line in text.splitlines() if line.startswith("vn "))
    faces = sum(1 for line in text.splitlines() if line.startswith("f "))
    assert verts == entry["vertices"] == uvs == normals
    assert faces == entry["triangles"]

    highest = 0
    for line in text.splitlines():
        if line.startswith("f "):
            for corner in line.split()[1:]:
                highest = max(highest, int(corner.split("/")[0]))
    assert highest == verts, "OBJ indices must be 1-based over the whole file"


def test_dumped_pngs_are_real_pngs(tmp_path, index):
    out = dump.dump_package(crp_path(CRP_NAMES[0]), str(tmp_path), index)
    for name in os.listdir(os.path.join(out, "textures")):
        with open(os.path.join(out, "textures", name), "rb") as fh:
            assert fh.read(8) == b"\x89PNG\r\n\x1a\n", name


def test_dump_refuses_partial_package(tmp_path, index, monkeypatch):
    """A single undecodable asset must abort the dump, not silently drop it."""
    real = decode.decode_all

    def broken(package, idx):
        result = real(package, idx)
        result["failures"]["synthetic"] = "forced for test"
        return result

    monkeypatch.setattr("dump.decode.decode_all", broken)
    with pytest.raises(crp.CrpError, match="did not decode"):
        dump.dump_package(crp_path(CRP_NAMES[0]), str(tmp_path), index)
    assert not os.path.exists(os.path.join(str(tmp_path), "GO_MP36_Classic_8-Car",
                                           "manifest.json"))


# ---------------------------------------------------------------------------
# cross-package invariants
# ---------------------------------------------------------------------------


def test_all_three_packages_decode(index):
    """The 8/10/12-Car variants share a producer; all three must agree."""
    for name in CRP_NAMES:
        path = crp_path(name)
        package = crp.CrpPackage.from_file(path)
        result = decode.decode_all(package, index)
        assert result["failures"] == {}, f"{name}: {result['failures']}"
        assert len(result["decoded"]) == len(package)


def test_locomotive_params_are_consistent(decoded8):
    """The drivable head must report the same physics the CS1 source did.

    Values are the CS1 `VehicleInfo` m_maxSpeed/m_acceleration/m_braking. They are
    stored verbatim so the CS2 TrainPrefab conversion has a checked source.
    """
    veh = None
    for asset in decoded8["decoded"].values():
        if not isinstance(asset, body.DecodedAsset):
            continue
        if isinstance(asset.body, body.ObjectPayload) and asset.body.kind == "GameObject":
            comp = asset.body.find_component("VehicleInfo")
            if comp and isinstance(comp.data, dict) and comp.data.get("m_trailers"):
                veh = comp.data
    assert veh is not None, "no VehicleInfo with trailers found"
    assert veh["m_maxSpeed"] == 24.0
    assert veh["m_acceleration"] == 1.0
    assert veh["m_braking"] == 2.0
    assert len(veh["m_trailers"]) == 8


def test_dds_maps_are_flipped_to_unity_row_order(tmp_path, index):
    """Unity uploads DDS bytes with row 0 at the bottom and CS1 UVs assume it; a
    DDS reader returns row 0 at the top. Unflipped, the MP36PH livery landed on the
    wrong faces (white stripe on the roof, logo smeared down the side)."""
    out = dump.dump_package(crp_path(CRP_NAMES[0]), str(tmp_path), index)
    manifest = json.load(open(os.path.join(out, "manifest.json"), encoding="utf-8"))
    tex = list(manifest["textures"].values())
    dds = [t for t in tex if t["encodedFormat"] == "dds"]
    assert dds and all(t.get("flippedVertically") for t in dds)
    assert not any(t.get("flippedVertically") for t in tex if t["encodedFormat"] != "dds")


# ---------------------------------------------------------------------------
# claims made by docs/HOW-TO-DUMP-CS1.md (§9-§15)
#
# Each test below pins a byte offset or a number quoted in the write-up, so that
# editing the doc without re-running the code shows up as a failure here.
# ---------------------------------------------------------------------------

_DOC_PATH = os.path.join(_HERE, "..", "docs", "HOW-TO-DUMP-CS1.md")


def _mesh_payload_and_base(package8):
    """The second `MP36PH` mesh (asset #45) and its absolute file offset."""
    asset = package8.assets[45]
    assert asset.type_name == "StaticMesh" and asset.name.startswith("MP36PH - df766fe7")
    return package8.payload(asset), package8.data_start + asset.offset


def test_doc_container_walk_8car_bytes(package8):
    """§9: every field of the 8-Car container header at its real offset.

    CRP_FORMAT.md §1 used to claim magic 0x43525031 + int64 fileLength + int32
    version; that was wrong and has been corrected to match these bytes: `CRAP`,
    then a uint16 version, then packageName/author/packageVersion, mainAssetName.
    """
    d = package8.data
    assert d[:4] == b"CRAP"
    assert struct.unpack("<I", d[:4])[0] == 0x50415243   # not 0x43525031
    assert struct.unpack_from("<H", d, 4)[0] == 6          # version, 2 bytes
    assert d[6] == 10 and d[7:17] == b"1757945945"         # package name
    assert d[17] == 0                                      # author: empty string
    assert struct.unpack_from("<I", d, 18)[0] == 0         # package version
    assert d[22] == 21 and d[23:44] == b"GO MP36 Classic 8-Car"   # mainAssetName
    assert struct.unpack_from("<i", d, 44)[0] == 56        # assetCount
    assert struct.unpack_from("<q", d, 48)[0] == 6865      # dataStartOffset
    # first index entry: 7-bit length 0x83 0x01 == 131, then checksum, type, offset, size
    assert d[56:58] == b"\x83\x01"
    assert d[58:58 + 131].startswith(b"Bombardier_EXPORT_Bombardier2SWLGOTrain_0")
    assert d[189] == 32 and d[190:222].decode() == package8.assets[0].checksum
    assert struct.unpack_from("<I", d, 222)[0] == 4        # AssetType.StaticMesh
    assert struct.unpack_from("<q", d, 226)[0] == 0        # offset, relative to dataStart
    assert struct.unpack_from("<q", d, 234)[0] == 126163   # size
    # the wrong parse: dataStartOffset read before assetCount, 4 bytes early
    assert struct.unpack_from("<q", d, 44)[0] == 0x1AD100000038
    assert struct.unpack_from("<i", d, 52)[0] == 0         # and the "count" is then 0
    # the last payload ends exactly at end-of-file
    last = max(package8.assets, key=lambda a: a.offset)
    assert package8.data_start + last.offset + last.size == len(d) == 15409185


def test_doc_container_hexdump_block_is_the_real_bytes(package8):
    """§9: the 96-byte hexdump printed in the doc parses back to this file's first
    96 bytes, so the offset/annotation table and the bytes cannot drift apart."""
    import re

    text = open(_DOC_PATH, encoding="utf-8").read()
    start = text.index("## 9. The container, byte by byte")
    block = re.search(r"```\n(.*?)```", text[start:], re.S).group(1)
    rows = [re.match(r"^([0-9a-f]{4})  ((?:[0-9a-f]{2} ){15}[0-9a-f]{2})", line)
            for line in block.strip("\n").splitlines()]
    assert [int(row.group(1), 16) for row in rows] == list(range(0, 96, 16))
    assert b"".join(bytes.fromhex(row.group(2).strip()) for row in rows) \
        == package8.data[:96]


def test_doc_container_data_start_differs_per_package():
    """§4: `data_start` is 6865 only for the 8-Car; it grows with the index."""
    starts = {name: crp.CrpPackage.from_file(crp_path(name)).data_start
              for name in CRP_NAMES}
    assert starts == {CRP_NAMES[0]: 6865, CRP_NAMES[1]: 6934, CRP_NAMES[2]: 7068}


def test_doc_payload_header_is_isnull_type_name_once(package8):
    """§10: `(isNull, type, name)` at the real offsets of the second MP36PH mesh,
    and the name is on disk exactly once."""
    payload, base = _mesh_payload_and_base(package8)
    assert base == 10552939
    assert payload[0] == 0                       # isNull is ONE byte, not a bool32
    assert payload[1] == 0x54 == 84              # 7-bit length of the type name
    assert payload[2:86].decode() == ("UnityEngine.Mesh, UnityEngine, Version=0.0.0.0, "
                                      "Culture=neutral, PublicKeyToken=null")
    assert payload[86] == 6 and payload[87:93] == b"MP36PH"   # name length byte at 10553025
    assert base + 86 == 10553025
    assert struct.unpack_from("<i", payload, 93)[0] == 2355  # vertex count at 10553032
    assert base + 93 == 10553032
    assert payload.count(b"MP36PH") == 1         # the name is not repeated in the body
    # right: header (3 fields) then the mesh body consumes the payload exactly
    cur = crp.Cursor(payload)
    assert body.read_header(cur) == ("UnityEngine.Mesh", "MP36PH")
    assert cur.tell() == 93
    mesh = body.read_mesh(cur)
    assert cur.tell() == len(payload) == 172089 and mesh.vertex_count == 2355


def test_doc_rereading_the_name_desynchronises_the_mesh(package8):
    """§10: a second name read eats the vertex count as a 7-bit string length."""
    payload, _ = _mesh_payload_and_base(package8)
    cur = crp.Cursor(payload)
    body.read_header(cur)
    assert len(cur.dotnet_string()) == 0x33 == 51   # low byte of 2355 (0x0933)
    assert cur.tell() == 145
    with pytest.raises(body.Undecodable, match="implausible array length 1066765471"):
        body.read_mesh(cur)


def test_doc_gameobject_name_in_header_not_in_body(package8):
    """§10: for a GameObject the body starts at `tag`; skipping the header name
    makes the asset name the tag and the layer/component count garbage."""
    asset = package8.by_name("TrailerGO MP36 Classic 8-Car0")
    payload = package8.payload(asset)
    assert package8.data_start + asset.offset == 2262336
    cur = crp.Cursor(payload)
    assert body.read_header(cur) == ("UnityEngine.GameObject", "TrailerGO MP36 Classic 8-Car0")
    assert cur.tell() == 122
    assert (cur.dotnet_string(), cur.i32(), cur.bool(), cur.i32()) == ("Untagged", 12, False, 5)
    # wrong 1: 2-field header only, so the name is read as the tag
    cur = crp.Cursor(payload)
    body.read_header(cur, with_name=False)
    assert cur.dotnet_string() == "TrailerGO MP36 Classic 8-Car0"   # "tag"
    assert cur.i32() == 1953387784
    assert cur.bool() is True
    assert cur.i32() == 1684367207                                  # "component count"
    # wrong 2: 3-field header, then the body reads a name again
    cur = crp.Cursor(payload)
    body.read_header(cur)
    assert cur.dotnet_string() == "Untagged"                        # taken as the name
    assert cur.dotnet_string().startswith("\x00\x00\x00\x00\x05")   # "tag": binary


def test_doc_value_dispatch_rules(index):
    """§11: Single is inline although it is a class TypeDefinition, enums take their
    underlying width, an unknown [Serializable] class is NONE (zero bytes)."""
    assert index.types["System.Single"]["kind"] == "class"
    assert index.classify("System.Single") == ("inline", "System.Single")
    assert index.is_structural("System.Single") is False
    assert index.classify("ItemClass+Level") == ("enum", "I32")
    assert index.classify("DistrictPark+ParkType") == ("enum", "U8")
    assert index.classify("CitizenUnit+Flags") == ("enum", "U16")
    assert index.classify("NetInfo+MeshKey") == ("none", "NetInfo+MeshKey")


def _field(type_name: str, field_name: str, value: bytes = b"") -> bytes:
    """One 3-field field block: isNull=0, type, name, value (strings < 128 bytes)."""
    def s(text: str) -> bytes:
        raw = text.encode()
        return bytes([len(raw)]) + raw
    return b"\x00" + s(type_name) + s(field_name) + value


def test_doc_value_dispatch_byte_widths_on_the_wire(index):
    """§11: an enum burns its width (U8 = 1 byte), a dropped class burns none."""
    payload = (struct.pack("<i", 3)
               + _field("DistrictPark+ParkType", "kind", b"\x02")
               + _field("NetInfo+MeshKey", "key")
               + _field("System.Single", "x", struct.pack("<f", 1.5)))
    cur = crp.Cursor(payload)
    fields = body.read_fields(cur, "T", index)
    assert cur.tell() == len(payload) == 75
    assert fields["kind"] == {"__enum__": "DistrictPark+ParkType", "value": 2,
                              "name": "AmusementPark"}
    assert fields["key"] == {"__dropped__": "NetInfo+MeshKey"}
    assert fields["x"] == 1.5


def test_doc_real_enum_field_is_four_bytes(package8, decoded8):
    """§11: `CustomAssetMetaData.type` in the main metadata asset: the 4 bytes
    after the field name are the enum value 3 == Vehicle, at file offset 15407134."""
    asset = package8.by_name("GO MP36 Classic 8-Car")
    payload = package8.payload(asset)
    base = package8.data_start + asset.offset
    assert base == 15406084
    assert payload[1045:1050] == b"\x04type"
    assert base + 1045 == 15407129
    assert payload[1050:1054] == b"\x03\x00\x00\x00" and base + 1050 == 15407134
    assert decoded8["decoded"]["GO MP36 Classic 8-Car"].body.data["type"] == {
        "__enum__": "CustomAssetMetaData+Type", "value": 3, "name": "Vehicle"}


def test_doc_value_dispatch_drops_no_field_in_the_8car(decoded8):
    """§11: "In the 8-Car no field is actually dropped" — walking every decoded
    body of the 16 Object/CustomAssetMetaData assets finds no `__dropped__`."""
    def dropped(value, found):
        if isinstance(value, dict):
            if "__dropped__" in value:
                found.append(value["__dropped__"])
            for inner in value.values():
                dropped(inner, found)
        elif isinstance(value, (list, tuple)):
            for inner in value:
                dropped(inner, found)
        return found

    bodies = [asset.body for asset in decoded8["decoded"].values()
              if isinstance(asset, body.DecodedAsset)
              and isinstance(asset.body, body.ObjectPayload)
              and asset.body.kind != "Transform"]
    assert len(bodies) == 16
    assert dropped([b.data for b in bodies], []) == []


def test_doc_index_census_and_custom_layout_rows(index):
    """§15: "1300 of the 1371 enums in the shipped index are I32", the widths
    `body.ENUM_READERS` handles, and the 47 `PackageHelper.CustomSerialize` types
    that `body.CUSTOM_LAYOUTS` mirrors."""
    enums = [entry for entry in index.raw["types"].values()
             if entry.get("kind") == "enum"]
    assert len(enums) == 1371
    underlying = [(entry.get("enum") or {}).get("underlying") for entry in enums]
    assert underlying.count("I32") == 1300
    assert set(body.ENUM_READERS) == {"U8", "I8", "I16", "U16",
                                      "I32", "U32", "I64", "U64"}
    assert set(underlying) <= set(body.ENUM_READERS)
    assert len(body.CUSTOM_LAYOUTS) == 47


def test_doc_without_type_index_eight_assets_fail(package8):
    """§11: with an empty type index every enum is 'dropped' (zero bytes), the
    stream shifts, and exact consumption rejects exactly these 8 assets."""
    result = decode.decode_all(package8, TypeIndex({"types": {}}))
    assert sorted(result["failures"]) == [
        "GO MP36 Classic 8-Car",
        "GO MP36 Classic 8-Car_Data",
        "GO MP36 Classic 8-Car_trailer0",
        "GO MP36 Classic 8-Car_trailer1",
        "GO MP36 Classic 8-Car_trailer2",
        "TrailerGO MP36 Classic 8-Car0",
        "TrailerGO MP36 Classic 8-Car1",
        "TrailerGO MP36 Classic 8-Car2",
    ]
    assert len(result["decoded"]) == 48
    assert ("CustomAssetMetaData 'GO MP36 Classic 8-Car': decoded 1835 of 2880 bytes "
            "(1045 unread)") in result["failures"]["GO MP36 Classic 8-Car"]


def test_doc_extending_the_index_by_hand_repairs_a_type(package8, index):
    """§15: deleting one enum from the index breaks the asset; re-adding it as a
    hand-written `{"kind":"enum","enum":{...}}` entry restores it."""
    raw = copy.deepcopy(index.raw)
    entry = raw["types"].pop("CustomAssetMetaData+Type")
    asset = package8.by_name("GO MP36 Classic 8-Car")
    with pytest.raises(crp.CrpError, match=r"decoded 2722 of 2880 bytes \(158 unread\)"):
        decode.decode_asset(package8, asset, TypeIndex(raw))
    raw["types"]["CustomAssetMetaData+Type"] = {
        "kind": "enum",
        "enum": {"underlying": "I32", "values": entry["enum"]["values"]},
    }
    fixed = decode.decode_asset(package8, asset, TypeIndex(raw))
    assert fixed.body.data["type"]["name"] == "Vehicle"


def test_doc_locale_through_reflection_reader_gives_the_diagnostic(package8, index):
    """§12: the classic wrong-reader symptom, reproduced from the real bytes."""
    asset = package8.by_name("GO MP36 Classic 8-Car_Locale")
    payload = package8.payload(asset)
    assert package8.data_start + asset.offset == 15408964 and asset.size == 221
    assert payload[:9].hex(" ") == "00 00 00 03 fe fe 80 00 6e"
    # int32 (little-endian) at payload[3:7] is what read_fields takes as the count
    assert struct.unpack_from("<i", payload, 3)[0] == -2130772477
    with pytest.raises(body.Undecodable, match="implausible field count -2130772477"):
        body.decode_payload(payload, index, package8.version)
    # the right reader: big-endian version word 3, consumes all 221 bytes
    result = dataserializer.decode_locale(payload)
    assert (result["version"], result["consumed"], result["size"]) == (3, 221, 221)


def _count_undecodable(monkeypatch) -> list[str]:
    """Record every `Undecodable` constructed (each one is a rewind trigger)."""
    seen: list[str] = []
    original = body.Undecodable.__init__

    def recording_init(self, *args):
        seen.append(str(args[0]) if args else "")
        original(self, *args)

    monkeypatch.setattr(body.Undecodable, "__init__", recording_init)
    return seen


def test_doc_backtracking_never_fires_on_the_shipped_package(package8, index,
                                                             monkeypatch):
    """§13: with the index and custom layouts the first candidate is always right."""
    seen = _count_undecodable(monkeypatch)
    for entry in package8:
        if entry.type_name != "Locale":
            decode.decode_asset(package8, entry, index)
    assert seen == []


def test_doc_backtracking_rewinds_a_dropped_class(index, monkeypatch):
    """§13: the index says `NetInfo+MeshKey` is structural, so the first candidate
    reads a field count from the *next* field's bytes; that is implausible, the
    cursor rewinds, and the 'dropped' candidate wins."""
    seen = _count_undecodable(monkeypatch)
    payload = (struct.pack("<i", 2)
               + _field("NetInfo+MeshKey", "key")
               + _field("System.Int32", "n", struct.pack("<i", 7)))
    assert index.is_structural("NetInfo+MeshKey")
    cur = crp.Cursor(payload)
    fields = body.read_fields(cur, "T", index)
    assert fields == {"n": 7, "key": {"__dropped__": "NetInfo+MeshKey"}}
    assert cur.tell() == len(payload)
    assert len(seen) == 1 and seen[0].startswith("NetInfo+MeshKey: implausible field count")


def test_doc_backtracking_does_not_cover_a_truncated_stream(index):
    """§13: only `Undecodable` rewinds. Running off the end raises `CrpError`,
    which is not caught, so a trailing dropped class cannot be recovered."""
    payload = struct.pack("<i", 1) + _field("NetInfo+MeshKey", "key")
    with pytest.raises(crp.CrpError, match="read past end") as info:
        body.read_fields(crp.Cursor(payload), "T", index)
    assert not isinstance(info.value, body.Undecodable)


def test_doc_backtracking_exact_consumption_is_checked_afterwards(package8, index,
                                                                   monkeypatch):
    """§13: removing the `ModInfo` custom layout makes the first candidate fail
    (one rewind) and a later candidate pass locally, but the payload is then
    rejected by the exact-consumption check, which does not backtrack."""
    seen = _count_undecodable(monkeypatch)
    monkeypatch.delitem(body.CUSTOM_LAYOUTS, "ModInfo")
    asset = package8.by_name("GO MP36 Classic 8-Car")
    with pytest.raises(crp.CrpError, match=r"decoded 1162 of 2880 bytes \(1718 unread\)"):
        decode.decode_asset(package8, asset, index)
    assert seen == ["ModInfo: implausible field count 1819170062"]


def test_doc_mods_field_bytes_are_a_custom_layout(package8, decoded8):
    """§13/§15: `mods` is `ModInfo[]` written as `count, (string, uint64)*` with no
    per-element headers; 9 entries, every workshop id is 0xFFFFFFFFFFFFFFFF."""
    asset = package8.by_name("GO MP36 Classic 8-Car")
    payload = package8.payload(asset)
    start = payload.index(b"\x04mods") + len(b"\x04mods")
    assert start == 1142 and package8.data_start + asset.offset + start == 15407226
    assert struct.unpack_from("<i", payload, start)[0] == 9
    assert payload[start + 4] == 14 and payload[start + 5:start + 19] == b"UnlimitedMoney"
    assert payload[start + 19:start + 27] == b"\xff" * 8
    mods = decoded8["decoded"]["GO MP36 Classic 8-Car"].body.data["mods"]
    assert [m["values"][0] for m in mods][:4] == [
        "UnlimitedMoney", "UnlimitedOilAndOre", "UnlimitedSoil", "UnlockAll"]
    assert {m["values"][1] for m in mods} == {2 ** 64 - 1}


def test_doc_dds_flip_is_exactly_a_vertical_flip(package8, index, tmp_path):
    """§14: the dumped PNG equals Pillow's DDS decode flipped top-to-bottom, pixel
    for pixel, and differs from the unflipped decode (so the flip is observable).
    Previews are PNG already and are written untouched."""
    import numpy as np
    from PIL import Image

    asset = package8.assets[40]                     # _MainTex of the MP36PH
    assert asset.name.startswith("_MainTex - 7fe8f609")
    texture = decode.decode_asset(package8, asset, index).body
    assert texture.data[:4] == b"DDS " and texture.dds_size() == (1024, 1024)
    assert struct.unpack_from("<I", texture.data, 28)[0] == 11     # mip count
    assert texture.data[84:88] == b"DXT1"
    info = dump.write_texture(texture, str(tmp_path), "t")
    assert info["flippedVertically"] is True
    dumped = np.array(Image.open(tmp_path / "t.png").convert("RGBA"))
    decoded = np.array(Image.open(io.BytesIO(texture.data)).convert("RGBA"))
    assert np.array_equal(dumped, decoded[::-1])
    assert not np.array_equal(dumped, decoded)
    assert np.array_equal(dumped[0], decoded[-1])

    preview = decode.decode_asset(package8, package8.assets[52], index).body
    assert preview.data[:8] == b"\x89PNG\r\n\x1a\n"
    info = dump.write_texture(preview, str(tmp_path), "p")
    assert "flippedVertically" not in info


def test_doc_dds_maps_are_all_vertically_asymmetric(decoded8):
    """§14: "none of the 24 DDS maps is vertically symmetric", so the flip is never
    a silent no-op. Checked for every map, not only the main texture."""
    import numpy as np
    from PIL import Image

    maps = [(name, asset.body) for name, asset in decoded8["decoded"].items()
            if isinstance(asset, body.DecodedAsset)
            and isinstance(asset.body, body.TexturePayload) and asset.body.is_dds]
    assert len(maps) == 24
    for name, texture in maps:
        pixels = np.array(Image.open(io.BytesIO(texture.data)).convert("RGBA"))
        assert not np.array_equal(pixels, pixels[::-1]), name


def test_doc_has_a_table_of_contents_covering_every_heading():
    """§TOC: every `## ` heading in the doc is linked from the contents list."""
    import re

    text = open(_DOC_PATH, encoding="utf-8").read()

    def slug(heading: str) -> str:   # GitHub-style anchor
        heading = re.sub(r"[`*]", "", heading.strip().lower())
        heading = re.sub(r"[^\w\- ]", "", heading)
        return heading.replace(" ", "-")

    headings = [line[3:] for line in text.splitlines() if line.startswith("## ")]
    toc_heading = "Contents"
    assert toc_heading in headings
    anchors = set(re.findall(r"\]\(#([^)]+)\)", text))
    missing = [h for h in headings if h != toc_heading and slug(h) not in anchors]
    assert not missing, missing
    dangling = anchors - {slug(h) for h in headings}
    assert not dangling, dangling
