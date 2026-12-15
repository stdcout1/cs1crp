"""
Claims asserted by docs/dump/01-container-walk.md and docs/dump/02-payload-header.md.

These tests exist so the write-up cannot drift from the file: every number quoted in
those two documents is asserted here against the real package. Two of them are
deliberately *negative* — they reproduce the documented misparses and assert the
corruption, so "the doc says reading the name twice desyncs" stays a checked claim
rather than a remembered one.

Run with:

    python -m pytest tests/test_dump_doc_a.py -q

Needs the 8-car MP36 package. Located by the same rule as tests/test_crp.py; set
`CS1_CRP_DIR` to override, otherwise the tests skip.
"""

from __future__ import annotations

import os
import struct
import sys

import pytest

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(_HERE, "..", "tools"))

import body
import crp
from typeindex import TypeIndex


DEFAULT_CRP_DIR = ("C:/Users/dev01/Downloads/New folder/steamapps/workshop/"
                   "content/255710/1757945945")
CRP_DIR = os.environ.get("CS1_CRP_DIR", DEFAULT_CRP_DIR)
CRP_NAME = "GO MP36 Classic 8-Car.crp"

# The 8-car package, as documented in 01-container-walk.md.
EXPECTED_FILE_LENGTH = 15_409_185          # 0xeb2021
EXPECTED_VERSION = 6
EXPECTED_ASSET_COUNT = 56
EXPECTED_DATA_START = 6865                 # 0x1ad1
MAIN_ASSET = "GO MP36 Classic 8-Car"

# Offsets inside the container header (01-container-walk.md §1.2).
OFF_VERSION = 0x04
OFF_PKG_NAME_LEN = 0x06
OFF_MAIN_ASSET_LEN = 0x16
OFF_ASSET_COUNT = 0x2C
OFF_DATA_START = 0x30

# First index entry (01 §1.4).
ENTRY0 = 0x38
ENTRY0_NAME_LEN = 131
ENTRY0_NAME_BYTES = 0x3A
ENTRY0_CHECKSUM_LEN = 0xBD
ENTRY0_CHECKSUM = 0xBE
ENTRY0_TYPE = 0xDE
ENTRY0_OFFSET = 0xE2
ENTRY0_SIZE = 0xEA

# Payload 0 header (02-payload-header.md §2.1).
P0_START = 0x1AD1
P0_IS_NULL = 0x1AD1
P0_TYPE_LEN = 0x1AD2
P0_TYPE = 0x1AD3
P0_NAME_LEN = 0x1B27
P0_NAME = 0x1B28
P0_BODY = 0x1B88
P0_HEADER_BYTES = 183
P0_VERTS = 1738
P0_SIZE = 126_163
P0_TYPE_BYTES = 84
P0_NAME_BYTES = 96


def crp_path(name: str = CRP_NAME) -> str:
    path = os.path.join(CRP_DIR, name)
    if not os.path.isfile(path):
        pytest.skip(f"workshop package not found: {path}")
    return path


@pytest.fixture(scope="module")
def raw() -> bytes:
    with open(crp_path(), "rb") as fh:
        return fh.read()


@pytest.fixture(scope="module")
def package() -> crp.CrpPackage:
    return crp.CrpPackage.from_file(crp_path())


@pytest.fixture(scope="module")
def index() -> TypeIndex:
    return TypeIndex.load(os.path.join(_HERE, "..", "cs1types.json"))


# ---------------------------------------------------------------------------
# 01-container-walk.md §1.2 -- the first 56 bytes
# ---------------------------------------------------------------------------


def test_file_length_is_the_documented_one(raw):
    """All the offsets in the write-up assume this exact file."""
    assert len(raw) == EXPECTED_FILE_LENGTH
    assert len(raw) == 0xEB2021


def test_magic_is_the_ascii_string_crap(raw):
    """Package.cs:1029 compares against {'C','R','A','P'}, not a number."""
    assert raw[0:4] == b"CRAP"
    assert raw[0:4] == crp.MAGIC
    # As a little-endian uint32 those bytes are 0x50415243.
    assert struct.unpack("<I", raw[0:4])[0] == 0x50415243


def test_spec_magic_does_not_occur_in_the_file(raw):
    """CRP_FORMAT.md:25 claims 0x43525031, i.e. the bytes 31 50 52 43 ("1PRC")."""
    assert struct.unpack("<I", raw[0:4])[0] != 0x43525031
    # The bytes that claim implies, 31 50 52 43, occur nowhere in the file.
    assert raw.find(bytes([0x31, 0x50, 0x52, 0x43])) == -1


def test_version_is_a_uint16_at_offset_four(raw):
    """Package.cs:1031 ReadUInt16 -- not the int32 in CRP_FORMAT.md:28."""
    assert raw[OFF_VERSION:OFF_VERSION + 2] == b"\x06\x00"
    assert struct.unpack("<H", raw[OFF_VERSION:OFF_VERSION + 2])[0] == EXPECTED_VERSION


def test_there_is_no_file_length_field(raw):
    """CRP_FORMAT.md:26 invents an int64 fileLength after the magic.

    The i64 at offset 4 is the version word glued to the package-name digits; it is
    not a length, and the real file length is nowhere in the container header.
    """
    bogus = struct.unpack("<q", raw[4:12])[0]
    assert bogus == 0x39373537310A0006
    assert bogus != len(raw)
    # Nor is the true length written as an i32/i64 anywhere before data start.
    assert raw[:EXPECTED_DATA_START].find(struct.pack("<q", len(raw))) == -1
    assert raw[:EXPECTED_DATA_START].find(struct.pack("<i", len(raw) & 0xFFFFFFFF)) == -1


def test_package_name_and_main_asset_name_are_7_bit_prefixed(raw):
    """Length prefix then UTF-8 (Package.cs:1032, tools/crp.py:148)."""
    assert raw[OFF_PKG_NAME_LEN] == 10
    assert raw[OFF_PKG_NAME_LEN + 1:OFF_PKG_NAME_LEN + 11] == b"1757945945"

    assert raw[0x11] == 0, "author is the empty (length 0) string"
    assert raw[OFF_MAIN_ASSET_LEN] == len(MAIN_ASSET) == 21
    assert raw[OFF_MAIN_ASSET_LEN + 1:OFF_MAIN_ASSET_LEN + 1 + 21] == MAIN_ASSET.encode()


def test_asset_count_and_data_start(raw, package):
    """Count before offset, both as documented (Package.cs:1049-1050)."""
    assert struct.unpack("<i", raw[OFF_ASSET_COUNT:OFF_ASSET_COUNT + 4])[0] \
        == EXPECTED_ASSET_COUNT
    assert struct.unpack("<q", raw[OFF_DATA_START:OFF_DATA_START + 8])[0] \
        == EXPECTED_DATA_START
    assert EXPECTED_DATA_START == 0x1AD1

    assert len(package) == EXPECTED_ASSET_COUNT
    assert package.data_start == EXPECTED_DATA_START
    assert package.version == EXPECTED_VERSION
    assert package.main_asset == MAIN_ASSET


def test_index_ends_exactly_at_data_start(package):
    """The 56 entries occupy 0x38..0x1ad1; read_bytes enforces this too."""
    assert package.data_start - ENTRY0 == 6809
    assert package.verify() == []


# ---------------------------------------------------------------------------
# 01-container-walk.md §1.3 / §1.4 -- strings and the index record
# ---------------------------------------------------------------------------


def test_7_bit_prefixed_name_length_is_two_bytes_for_entry_zero(raw):
    """Name is 131 bytes, so its prefix at 0x38 is 83 01, not a single 0x83."""
    lo, hi = raw[ENTRY0], raw[ENTRY0 + 1]
    assert (lo, hi) == (0x83, 0x01)
    assert lo & 0x80, "continuation bit set -> a second prefix byte follows"
    assert (lo & 0x7F) | ((hi & 0x7F) << 7) == ENTRY0_NAME_LEN == 131

    name = raw[ENTRY0_NAME_BYTES:ENTRY0_NAME_BYTES + ENTRY0_NAME_LEN]
    assert len(name) == ENTRY0_NAME_LEN
    assert name.startswith(b"Bombardier_EXPORT_Bombardier2SWLGOTrain_0")
    assert name.endswith(b"50a59c25e86a4828503e1ca4ecc9673e")

    # Byte 0x39 is the *second prefix byte*, not the first name byte: a one-byte
    # reader would start the name with 0x01 and then land one byte short.
    assert raw[ENTRY0 + 1] == 0x01
    assert raw[ENTRY0_NAME_BYTES] == ord("B")


def test_entry_record_is_name_checksum_type_offset_size(raw, package):
    """Package.cs:1053-1061 -- not the order in CRP_FORMAT.md:33-38."""
    a = package.assets[0]
    assert a.type == 4 and a.type_name == "StaticMesh"

    # checksum follows the name, as a 7-bit-prefixed 32-hex-char string.
    assert raw[ENTRY0_CHECKSUM_LEN] == 32
    checksum = raw[ENTRY0_CHECKSUM:ENTRY0_CHECKSUM + 32]
    assert checksum.decode("ascii") == a.checksum

    # then int32 type, then int64 offset, then int64 size.
    assert struct.unpack("<i", raw[ENTRY0_TYPE:ENTRY0_TYPE + 4])[0] == a.type
    assert struct.unpack("<q", raw[ENTRY0_OFFSET:ENTRY0_OFFSET + 8])[0] == a.offset == 0
    assert struct.unpack("<q", raw[ENTRY0_SIZE:ENTRY0_SIZE + 8])[0] == a.size
    assert a.size == P0_SIZE == 126_163

    # CRP_FORMAT.md:34 puts a type *string* after the name, and CRP_FORMAT.md:36-37
    # puts size before offset. Read that way the 32-byte checksum parses as a
    # length-32 "type" string, the int32 type parses as a length-4 string, and the
    # record ends one byte past its real end.
    spec_cur = crp.Cursor(raw, ENTRY0_CHECKSUM_LEN)
    assert spec_cur.dotnet_string() == a.checksum          # "type" == the checksum
    assert spec_cur.dotnet_string() == "\x00\x00\x00\x00"  # "checksum" == the enum
    spec_cur.i64()
    spec_cur.i64()
    assert spec_cur.tell() == ENTRY0_SIZE + 9 == 0xF3
    assert spec_cur.tell() == 0xF2 + 1, "the spec order overshoots the record by 1 byte"


def test_spec_order_index_cascades_past_data_start(raw):
    """Read all 56 entries in the spec's order and the table never lands on 0x1ad1."""
    cur = crp.Cursor(raw, ENTRY0)
    for _ in range(EXPECTED_ASSET_COUNT):
        cur.dotnet_string()      # name
        cur.dotnet_string()      # "type"  (really the checksum)
        cur.dotnet_string()      # "checksum" (really the enum / garbage)
        cur.i64()                # "size"
        cur.i64()                # "offset"
    assert cur.tell() == 0x19B012
    assert cur.tell() != EXPECTED_DATA_START
    assert cur.tell() - EXPECTED_DATA_START == 1_676_609


# ---------------------------------------------------------------------------
# 01-container-walk.md §1.5 -- the wrong parse, reproduced
# ---------------------------------------------------------------------------


class OffsetBeforeCountReader(crp.CrpPackage):
    """Reproduces the documented bug: dataStartOffset read 4 bytes before assetCount."""

    @classmethod
    def from_bytes(cls, data: bytes, path: str = "<memory>"):
        cur = crp.Cursor(data)
        if cur.bytes(4) != crp.MAGIC:
            raise crp.CrpError(f"{path}: not a CRAP package")
        pkg = cls(path=path, data=data, version=cur.u16(), name=cur.dotnet_string(),
                  author_encrypted=cur.dotnet_string(), package_version=cur.u32(),
                  main_asset=cur.dotnet_string(), data_start=0)
        pkg.data_start = cur.i64()      # WRONG: the offset is 4 bytes early
        count = cur.i32()
        for i in range(count):
            pkg.assets.append(crp.AssetEntry(
                name=cur.dotnet_string(), checksum=cur.dotnet_string(),
                type=cur.u32(), offset=cur.i64(), size=cur.i64(), index=i))
        expected = cur.tell()
        if expected != pkg.data_start:
            raise crp.CrpError(
                f"{path}: index ends at 0x{expected:x} but data start is "
                f"0x{pkg.data_start:x}")
        return pkg


def test_wrong_parse_reads_the_shifted_values(raw):
    """The fingerprint: dataStart = (6865 << 32) | 56, and assetCount = 0."""
    bad_start = struct.unpack("<q", raw[OFF_ASSET_COUNT:OFF_ASSET_COUNT + 8])[0]
    bad_count = struct.unpack("<i", raw[OFF_ASSET_COUNT + 8:OFF_ASSET_COUNT + 12])[0]

    assert bad_start == 0x1AD100000038
    assert bad_start == (EXPECTED_DATA_START << 32) | EXPECTED_ASSET_COUNT
    assert bad_count == 0
    assert bad_start > len(raw), "the bogus data start is past the end of the file"


def test_wrong_parse_is_rejected(raw):
    """All four documented symptoms, checked against the reader built above."""
    with pytest.raises(crp.CrpError) as excinfo:
        OffsetBeforeCountReader.from_bytes(raw)
    message = str(excinfo.value)
    # Symptom (c): the index sanity check, because the count came out as 0.
    assert "index ends at 0x38 but data start is 0x1ad100000038" in message

    # Symptom (a): with the real asset table but the bogus start, payload() overruns.
    package = crp.CrpPackage.from_file(crp_path())
    package.data_start = 0x1AD100000038
    with pytest.raises(crp.CrpError) as payload_exc:
        package.payload(package.assets[0])
    assert "runs to 0x1ad10001ed0b" in str(payload_exc.value)


def test_wrong_parse_yields_no_assets_so_verify_is_vacuous():
    """Symptom (d): the checksum oracle silently passes on an empty asset set."""
    package = crp.CrpPackage.from_file(crp_path())
    package.assets = []
    assert package.verify() == []


# ---------------------------------------------------------------------------
# 02-payload-header.md §2.1 -- payload 0's header
# ---------------------------------------------------------------------------


def test_payload_zero_starts_where_the_index_says(package):
    a = package.assets[0]
    assert a.offset == 0 and a.size == P0_SIZE
    assert package.data_start + a.offset == P0_START


def test_payload_zero_header_fields(raw):
    """1 + 1 + 84 + 1 + 96 = 183 bytes, body at 0x1b88."""
    assert raw[P0_IS_NULL] == 0x00, "isNull is false"

    assert raw[P0_TYPE_LEN] == P0_TYPE_BYTES == 84
    type_name = raw[P0_TYPE:P0_TYPE + P0_TYPE_BYTES].decode("utf-8")
    assert type_name.startswith("UnityEngine.Mesh, UnityEngine, Version=")
    assert body.bare_type(type_name) == "UnityEngine.Mesh"
    assert P0_TYPE + P0_TYPE_BYTES == P0_NAME_LEN, "type must end on the name prefix"

    assert raw[P0_NAME_LEN] == P0_NAME_BYTES == 96
    name = raw[P0_NAME:P0_NAME + P0_NAME_BYTES].decode("utf-8")
    assert len(name) == 96
    assert name.startswith("Bombardier_EXPORT_Bombardier2SWLGOTrain_0GO MP36")
    assert name.endswith("GO MP36 8-CarGO MP36 Classic 8-Car")
    assert P0_NAME + P0_NAME_BYTES == P0_BODY

    assert P0_BODY - P0_START == P0_HEADER_BYTES == 183


def test_payload_zero_body_starts_with_the_vertex_count(raw):
    """DeserializeMesh reads name first (already consumed) then vertices."""
    assert struct.unpack("<i", raw[P0_BODY:P0_BODY + 4])[0] == P0_VERTS == 1738


def test_payload_zero_header_matches_the_library_reader(package):
    """tools/body.py:265 read_header returns the same type and name."""
    payload = package.payload(package.assets[0])
    cur = crp.Cursor(payload)
    header = body.read_header(cur)
    assert header is not None
    header_type, header_name = header
    assert header_type == "UnityEngine.Mesh"
    assert cur.tell() == P0_HEADER_BYTES


def test_payload_zero_decodes_exactly(package, index):
    """The pairing tools/ uses -- header takes the name, the body does not."""
    decoded = body.decode_payload(package.payload(package.assets[0]), index,
                                 package.version)
    assert decoded.exact
    assert decoded.trace.consumed == decoded.trace.size == P0_SIZE
    assert len(decoded.body.vertices) == P0_VERTS


def test_header_sizes_of_the_other_payload_kinds(package):
    """02 §2.1's table: same three fields, different widths."""
    expected = {
        # index: (abs start, type len, name len, header bytes)
        1: (0x207A4, 89, 8, 100),
        4: (0x220A91, 88, 155, 247),      # 155 forces a two-byte length prefix
        5: (0x220E1D, 86, 29, 118),
    }
    for i, (start, type_len, name_len, header_bytes) in expected.items():
        a = package.assets[i]
        assert package.data_start + a.offset == start, f"asset {i} start"
        payload = package.payload(a)
        assert payload[0] == 0, f"asset {i} isNull"
        assert payload[1] == type_len, f"asset {i} type length"

        # A name of 128+ bytes spends two bytes on its 7-bit length prefix.
        name_prefix = 2 if name_len >= 0x80 else 1
        if name_prefix == 2:
            lo, hi = payload[2 + type_len], payload[3 + type_len]
            assert (lo & 0x7F) | ((hi & 0x7F) << 7) == name_len, f"asset {i} name prefix"
        else:
            assert payload[2 + type_len] == name_len, f"asset {i} name length"
        assert 1 + 1 + type_len + name_prefix + name_len == header_bytes, f"asset {i} header"
        cur = crp.Cursor(payload)
        body.read_header(cur)
        assert cur.tell() == header_bytes, f"asset {i} cursor after header"


def test_material_name_uses_a_two_byte_length_prefix(package):
    """Asset 4's 155-byte name: 9b 01, name starts at 0x220aed."""
    payload = package.payload(package.assets[4])
    assert payload[90:92] == b"\x9b\x01"
    assert (payload[90] & 0x7F) | ((payload[91] & 0x7F) << 7) == 155
    assert payload[92:].startswith(b"Material #30 (Instance)")


# ---------------------------------------------------------------------------
# 02-payload-header.md §2.2 / §2.3 -- the name is on disk once, and re-reading it
# desynchronises the stream
# ---------------------------------------------------------------------------


def test_payload_name_occurs_on_disk_exactly_once(package):
    """There is no second copy for a body reader to pick up."""
    payload = package.payload(package.assets[0])
    name = payload[P0_NAME - P0_START:P0_NAME - P0_START + P0_NAME_BYTES]
    assert payload.count(name) == 1
    assert payload.count(b"Bombardier_EXPORT_Bombardier2SWLGOTrain_0") == 1


def test_index_name_is_a_different_longer_string(package):
    """The 131-byte index name is the header name plus ' - <checksum>'."""
    entry = package.assets[0]
    payload = package.payload(entry)
    header_name = payload[P0_NAME - P0_START:P0_NAME - P0_START + P0_NAME_BYTES].decode()
    assert len(entry.name) == 131
    assert entry.name == f"{header_name} - {entry.checksum}"
    assert len(entry.name) != P0_NAME_BYTES


def test_reading_the_name_twice_desynchronises_the_mesh(package):
    """The phantom second read: prefix ca 06 -> 842 bytes, cursor 183 -> 1027."""
    payload = package.payload(package.assets[0])
    cur = crp.Cursor(payload)
    body.read_header(cur)
    assert cur.tell() == P0_HEADER_BYTES == 183

    assert payload[P0_BODY - P0_START:P0_BODY - P0_START + 2] == b"\xca\x06"
    assert (0x4A) | (0x06 << 7) == 842

    phantom = cur.dotnet_string()
    # 842 bytes of vertex data are consumed as text and do not survive UTF-8 decode
    # intact, so the phantom string is 818 characters, not 842.
    assert len(phantom) == 818
    assert cur.tell() == P0_HEADER_BYTES + 844 == 1027

    # Every later field is read 844 bytes late; the "vertex count" is garbage.
    assert struct.unpack("<i", payload[1027:1031])[0] == 1_059_313_261
    with pytest.raises(body.Undecodable) as excinfo:
        body.read_mesh(cur)
    assert "implausible array length" in str(excinfo.value)


def test_reading_the_name_twice_corrupts_a_texture_silently(package):
    """Texture: first body byte is 0x00, a zero-length string -- no exception."""
    payload = package.payload(package.assets[1])
    cur = crp.Cursor(payload)
    body.read_header(cur)
    assert cur.tell() == 100

    assert payload[100] == 0
    assert cur.dotnet_string() == ""          # the phantom "name" is empty
    assert cur.tell() == 101

    assert cur.bool() is True                 # was forceLinear = 0 (False)
    assert cur.i32() == 939_524_096           # was anisoLevel = 4
    assert cur.i32() == 1_140_853_419         # was byteCount = 699192


def test_correctly_read_texture_body_still_makes_sense(package):
    """Contrast: at rel 100 the fields are the real ones."""
    payload = package.payload(package.assets[1])
    cur = crp.Cursor(payload, 100)
    assert cur.bool() is False
    assert cur.i32() == 4
    assert cur.i32() == 699_192
    assert payload[109:113] == b"DDS "

    a = package.assets[1]
    assert len(payload) == 100 + 1 + 4 + 4 + 699_192 == a.size


def test_reading_the_name_twice_swallows_a_materials_shader(package):
    """Material: body rel 247 is the shader string, then propCount 18."""
    payload = package.payload(package.assets[4])
    cur = crp.Cursor(payload)
    body.read_header(cur)
    assert cur.tell() == 247

    assert cur.dotnet_string() == "Custom/Vehicles/Vehicle/Train"
    assert cur.tell() == 277
    assert cur.i32() == 18

    cur = crp.Cursor(payload, 247)
    swallowed = cur.dotnet_string()
    assert len(swallowed) == 29               # the real shader name, eaten
    assert cur.tell() == 277
    phantom = cur.dotnet_string()             # the real propCount read as a string
    assert phantom != ""
    assert cur.i32() == 1_057_254_285         # was 18


def test_decode_payload_rejects_a_desynchronised_stream(package, index):
    """The global oracle: consumed must equal size (body.py:901)."""
    payload = package.payload(package.assets[0])
    desynced = payload[:P0_HEADER_BYTES] + payload[P0_HEADER_BYTES:]
    assert desynced == payload                # sanity: the payload is what it is
    # Dropping the header's name field makes decode_payload read it as the body's
    # name, so the mesh body starts 844 bytes early and cannot consume the size.
    shortened = payload[:P0_NAME_LEN] + payload[P0_BODY:]
    with pytest.raises(crp.CrpError):
        body.decode_payload(shortened, index, package.version)
