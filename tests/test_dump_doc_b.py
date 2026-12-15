"""
Claims asserted by docs/dump/03-value-dispatch.md and docs/dump/04-two-serializers.md.

Section 3 is about the *decision* the writer made: a declared type name on the wire
does not say how many bytes follow it, and only `cs1types.json` does. Section 4 is
about the two binary formats in a `.crp` and the diagnostic that tells them apart.

Every number quoted in those two documents is asserted here against the real
package. Several tests are deliberately negative: they reproduce a documented
misparse (a doctored enum width, a removed index, a locale payload handed to the
reflection reader) and assert the exact corruption, so the prose stays a checked
claim instead of a remembered one.

Run with:

    python -m pytest tests/test_dump_doc_b.py -q

Needs the 8-car MP36 package. Located by the same rule as tests/test_crp.py; set
`CS1_CRP_DIR` to override, otherwise the tests skip.
"""

from __future__ import annotations

import copy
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
from typeindex import TypeIndex


DEFAULT_CRP_DIR = ("C:/Users/dev01/Downloads/New folder/steamapps/workshop/"
                   "content/255710/1757945945")
CRP_DIR = os.environ.get("CS1_CRP_DIR", DEFAULT_CRP_DIR)
CRP_NAME = "GO MP36 Classic 8-Car.crp"

# The two bodies 03-value-dispatch.md measures header overhead on.
META_ASSET = "GO MP36 Classic 8-Car"
DATA_ASSET = "GO MP36 Classic 8-Car_Data"

# File offset of the `_Data` GameObject body, and the first System.Single in it
# (03 §3.2). All payload-relative offsets below are relative to that base.
DATA_BASE = 14_921_165          # 0xe3adcd
DATA_SIZE = 4_804
FLOAT_FIELD_REL = 1_061
FLOAT_TYPE_REL = 1_063
FLOAT_TYPE_BYTES = 90
FLOAT_NAME_REL = 1_154
FLOAT_VALUE_REL = 1_168
FLOAT_NEXT_ISNULL_REL = 1_172

SINGLE_TYPE_NAME = ("System.Single, mscorlib, Version=2.0.0.0, Culture=neutral, "
                    "PublicKeyToken=b77a5c561934e089")

# 03 §3.3 -- the expected enum widths across the whole index.
ENUM_WIDTH_COUNTS = {"I32": 1300, "U8": 31, "U16": 12, "U64": 11, "U32": 10,
                     "I64": 4, "I16": 3}

# 04 §4.5/§4.6 -- the locale payload and the first (mesh) payload.
LOCALE_ASSET = "GO MP36 Classic 8-Car_Locale"
LOCALE_OFFSET = 15_408_964
LOCALE_SIZE = 221
LOCALE_PREFIX = b"\x00\x00\x00\x03\xfe\xfe\x80\x00\x6e"
LOCALE_TYPE_STRING = ("ColossalFramework.Globalization.Locale, ColossalManaged, "
                      "Version=0.3.0.0, Culture=neutral, PublicKeyToken=null")
LOCALE_STRINGS = ["VEHICLE_TITLE", "GO MP36 Classic 8-Car_Data"]
FIELD_COUNT_FROM_MISPARSE = -2_130_772_477     # 0x80fefe03 as a little-endian int32


def crp_path() -> str:
    path = os.path.join(CRP_DIR, CRP_NAME)
    if not os.path.isfile(path):
        pytest.skip(f"workshop package not found: {path}")
    return path


@pytest.fixture(scope="module")
def raw() -> bytes:
    with open(crp_path(), "rb") as fh:
        return fh.read()


@pytest.fixture(scope="module")
def package8() -> crp.CrpPackage:
    return crp.CrpPackage.from_file(crp_path())


@pytest.fixture(scope="module")
def index() -> TypeIndex:
    return TypeIndex.load(os.path.join(_HERE, "..", "cs1types.json"))


@pytest.fixture(scope="module")
def decoded8(package8, index):
    return decode.decode_all(package8, index)


def _single(declared: str, name: str, value: bytes = b"") -> bytes:
    """One field block: isNull=0, type, name, value. Strings must be < 128 bytes."""
    def s(text: str) -> bytes:
        buf = text.encode()
        assert len(buf) < 128
        return bytes([len(buf)]) + buf
    return b"\x00" + s(declared) + s(name) + value


def _header_bytes(package: crp.CrpPackage, asset_name: str,
                  index: TypeIndex) -> tuple[int, list[int]]:
    """Payload size and every field-block header size inside it.

    A "header" is `isNull + typeLen + type + nameLen + name` at the start of one
    field block, nested blocks included. Summed over the whole body it is the
    schema the writer re-stated; the remainder is values plus array counts.
    """
    payload = package.payload(package.by_name(asset_name))
    sizes: list[int] = []
    original = body._read_field_list

    def instrumented(cur, type_name, i, count, idx, version, trace):
        if i < count:
            start = cur.tell()
            if not cur.bool():
                cur.dotnet_string()
                cur.dotnet_string()
                sizes.append(cur.tell() - start)
            cur.pos = start
        return original(cur, type_name, i, count, idx, version, trace)

    body._read_field_list = instrumented
    try:
        body.decode_payload(payload, index, package.version)
    finally:
        body._read_field_list = original
    return len(payload), sizes


# ---------------------------------------------------------------------------
# 03-value-dispatch.md §3.1 -- the dispatch table
# ---------------------------------------------------------------------------


def test_dispatch_table_matches_serialize_single_object(index):
    """§3.1: custom > GameObject/ScriptableObject checksum > IsUnityType > nothing."""
    # enums first: an enum is its underlying width, never a field block
    assert index.classify("ItemClass+Level") == ("enum", "I32")

    # IsUnityType -> inline bytes, even when the index calls the type an object
    assert index.classify("System.Single") == ("inline", "System.Single")
    assert index.classify("System.Int32") == ("inline", "System.Int32")
    assert index.classify("UnityEngine.Texture2D") == ("inline", "UnityEngine.Texture2D")
    assert index.is_unity_object("UnityEngine.Texture2D")
    # ...but a GameObject is caught by the checksum branch before IsUnityType runs
    assert index.classify("UnityEngine.GameObject") == ("assetref", "UnityEngine.GameObject")
    # Package.Asset is written by Write(Package.Asset) -> asset.checksum, i.e. a string
    assert index.classify("ColossalFramework.Packaging.Package+Asset") == (
        "inline", "AssetChecksum")

    # anything left is zero bytes on the wire
    assert index.classify("NetInfo+MeshKey") == ("none", "NetInfo+MeshKey")


def test_index_is_the_three_way_split_the_section_quotes(index):
    """§3.2: 11,178 types; 9,807 classes of which 1,162 are Unity objects."""
    kinds: dict[str, int] = {}
    for entry in index.types.values():
        kinds[entry["kind"]] = kinds.get(entry["kind"], 0) + 1
    assert (len(index.types), kinds["class"], kinds["enum"]) == (11_178, 9_807, 1_371)

    non_unity = [e for e in index.types.values()
                 if e["kind"] == "class" and not e.get("unityObject")]
    assert len(non_unity) == 8_645
    assert sum(1 for e in non_unity if not e.get("fields")) == 7_697
    # `System.Single` is one of them, which is exactly the trap §3.2 describes
    assert index.types["System.Single"] == {
        "kind": "class", "unityObject": False, "serializable": False, "fields": []}


def test_is_structural_guard_rewrites_exactly_seventeen_class_entries(index):
    """§3.2: the `classify() == NONE` clause is what keeps Single out of `structural`.

    Seventeen class entries have a non-`none` classify, so they would be read as a
    field block without it. Pin the count and the names, not just one example.
    """
    rewritten = sorted(name for name, entry in index.types.items()
                       if entry["kind"] == "class"
                       and not entry.get("unityObject")
                       and index.classify(name)[0] != "none")
    assert len(rewritten) == 17, rewritten
    assert rewritten == [
        "ColossalFramework.Packaging.Package+Asset",
        "System.Boolean", "System.Byte", "System.DateTime", "System.Int32",
        "System.Int64", "System.Single", "System.String", "System.UInt32",
        "System.UInt64",
        "UnityEngine.Color", "UnityEngine.Color32", "UnityEngine.Matrix4x4",
        "UnityEngine.Quaternion", "UnityEngine.Vector2", "UnityEngine.Vector3",
        "UnityEngine.Vector4",
    ]
    assert all(not index.is_structural(name) for name in rewritten)


# ---------------------------------------------------------------------------
# 03-value-dispatch.md §3.2 -- the real float field
# ---------------------------------------------------------------------------


def test_first_single_field_header_is_107_bytes_for_4_value_bytes(package8):
    """§3.2: the worked byte walk, at the file offsets the doc prints."""
    asset = package8.by_name(DATA_ASSET)
    assert (asset.size, package8.data_start + asset.offset) == (DATA_SIZE, DATA_BASE)
    payload = package8.payload(asset)

    rel = FLOAT_FIELD_REL
    assert payload[rel] == 0x00                                   # isNull = false
    assert payload[rel + 1] == FLOAT_TYPE_BYTES                   # type length 90
    assert payload[FLOAT_TYPE_REL:FLOAT_TYPE_REL + FLOAT_TYPE_BYTES].decode() == \
        SINGLE_TYPE_NAME
    assert payload[FLOAT_NAME_REL - 1] == 14                      # name length
    assert payload[FLOAT_NAME_REL:FLOAT_VALUE_REL].decode() == "m_acceleration"
    assert payload[FLOAT_VALUE_REL:FLOAT_VALUE_REL + 4].hex(" ") == "00 00 80 3f"
    assert struct.unpack_from("<f", payload, FLOAT_VALUE_REL)[0] == 1.0
    assert payload[FLOAT_NEXT_ISNULL_REL] == 0x00                 # next field's isNull

    # 107 bytes of header, then 4 bytes of value
    assert FLOAT_VALUE_REL - FLOAT_FIELD_REL == 107
    assert FLOAT_NEXT_ISNULL_REL - FLOAT_VALUE_REL == 4

    # file offsets quoted in the doc's table
    assert package8.data_start + asset.offset + FLOAT_FIELD_REL == 14_922_226
    assert package8.data_start + asset.offset + FLOAT_VALUE_REL == 14_922_333


def test_a_float_read_as_a_double_is_garbage_but_never_attempted(package8):
    """§3.2: 4 vs 8 bytes comes from the type name, and `System.Double` is not written."""
    payload = package8.payload(package8.by_name(DATA_ASSET))
    as_double = struct.unpack_from("<d", payload, FLOAT_VALUE_REL)[0]
    assert as_double > 1e276                       # the wrong width is detectable...
    # ...but IsUnityType has no `double`, so no candidate offers it
    assert "System.Double" not in __import__("typeindex").INLINE_UNITY_TYPES
    assert __import__("typeindex").TypeIndex({"types": {}}).classify(
        "System.Double") == ("none", "System.Double")


def test_the_single_type_name_is_repeated_64_times(raw, package8):
    """§3.2: 91 bytes of type name on the wire, once per field, not once per body."""
    needle = SINGLE_TYPE_NAME.encode()
    assert len(needle) == 90
    assert raw.count(needle) == 64

    data_payload = package8.payload(package8.by_name(DATA_ASSET))
    assert data_payload.count(needle) == 11
    assert 11 * 91 == 1_001
    assert round(100 * 1_001 / DATA_SIZE, 1) == 20.8


def test_field_headers_dominate_both_reflection_bodies(package8, index):
    """§4.2/§3.2: 80.2% of the metadata body and 73.7% of the GameObject is headers."""
    size, headers = _header_bytes(package8, META_ASSET, index)
    assert (size, len(headers)) == (2_880, 22)
    assert sum(headers) == 2_309
    assert size - sum(headers) == 571
    assert round(100 * 2_309 / 2_880, 1) == 80.2

    size, headers = _header_bytes(package8, DATA_ASSET, index)
    assert (size, len(headers)) == (4_804, 33)
    assert sum(headers) == 3_539
    assert size - sum(headers) == 1_265
    assert round(100 * 3_539 / 4_804, 1) == 73.7


# ---------------------------------------------------------------------------
# 03-value-dispatch.md §3.3 -- enums take their underlying width
# ---------------------------------------------------------------------------


def test_enum_widths_across_the_index(index):
    """§3.3: a declared enum name never says its width; `enum.underlying` does."""
    counts: dict[str, int] = {}
    for entry in index.types.values():
        if entry["kind"] != "enum":
            continue
        width = entry["enum"]["underlying"]
        counts[width] = counts.get(width, 0) + 1
    assert counts == ENUM_WIDTH_COUNTS

    # every enum that occurs in this package happens to be 4 bytes wide
    assert index.classify("CustomAssetMetaData+Type") == ("enum", "I32")
    assert index.classify("ItemClass+Level") == ("enum", "I32")
    assert index.classify("DistrictPark+ParkType") == ("enum", "U8")
    assert index.classify("CitizenUnit+Flags") == ("enum", "U16")


def test_real_enum_field_is_four_bytes_and_the_next_isnull_follows(package8):
    """§3.3: `CustomAssetMetaData.type` at payload+1050, value 3 = Vehicle."""
    asset = package8.by_name(META_ASSET)
    payload = package8.payload(asset)
    base = package8.data_start + asset.offset

    assert base == 15_406_084
    assert payload[1045:1050] == b"\x04type"
    assert payload[1050:1054] == b"\x03\x00\x00\x00"
    assert base + 1050 == 15_407_134
    assert payload[1054] == 0x00, "the next field's isNull must follow immediately"

    # a 4-byte enum with no name resolution is what makes -1 visible
    assert payload[1630:1634] == b"\xff\xff\xff\xff"
    assert base + 1630 == 15_407_714


def test_a_doctored_enum_width_shifts_the_body_by_the_delta(package8, index):
    """§3.3: U8 costs 3 bytes per occurrence, and exactness is what notices."""
    asset = package8.by_name(META_ASSET)

    narrowed = copy.deepcopy(index.raw)
    narrowed["types"]["CustomAssetMetaData+Type"]["enum"]["underlying"] = "U8"
    with pytest.raises(crp.CrpError,
                       match=r"decoded 2723 of 2880 bytes \(157 unread\)"):
        decode.decode_asset(package8, asset, TypeIndex(narrowed))

    removed = copy.deepcopy(index.raw)
    removed["types"].pop("CustomAssetMetaData+Type")
    with pytest.raises(crp.CrpError,
                       match=r"decoded 2722 of 2880 bytes \(158 unread\)"):
        decode.decode_asset(package8, asset, TypeIndex(removed))


# ---------------------------------------------------------------------------
# 03-value-dispatch.md §3.4/§3.5 -- dropped classes and the empty index
# ---------------------------------------------------------------------------


def test_a_dropped_class_consumes_zero_bytes_on_the_wire(index):
    """§3.4: `00 <type> <name>` and then the *next* field's header, no value."""
    payload = (struct.pack("<i", 2)
               + _single("NetInfo+MeshKey", "key")
               + _single("System.Int32", "n", struct.pack("<i", 7)))
    cur = crp.Cursor(payload)
    fields = body.read_fields(cur, "T2", index)
    assert fields == {"n": 7, "key": {"__dropped__": "NetInfo+MeshKey"}}
    assert cur.tell() == len(payload)

    # the index says NetInfo+MeshKey has two real serializable fields, so the
    # reader offers `structural` first and only then falls back to `none`
    assert index.is_structural("NetInfo+MeshKey")
    assert [(s.category, s.detail) for s in
            body._candidates("NetInfo+MeshKey", "key", index, 6)] == [
        ("structural", "NetInfo+MeshKey"), ("none", "NetInfo+MeshKey")]


def test_no_field_in_the_shipped_package_is_dropped(decoded8):
    """§3.4: the 0-byte case is synthetic only -- zero `__dropped__` on real data."""
    dropped: list[str] = []

    def walk(node):
        if isinstance(node, dict):
            for key, value in node.items():
                if key == "__dropped__":
                    dropped.append(value)
                else:
                    walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    for decoded in decoded8["decoded"].values():
        data = getattr(getattr(decoded, "body", None), "data", None)
        if data is not None:
            walk(data)
    assert dropped == []
    assert len(decoded8["decoded"]) == 56 and decoded8["failures"] == {}


def test_without_the_index_eight_assets_fail_with_the_documented_bytes(package8):
    """§3.5: empty index -> every enum is 0 bytes -> 8 of 56 bodies under-consume."""
    result = decode.decode_all(package8, TypeIndex({"types": {}}))
    assert len(result["decoded"]) == 48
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
    # the doc's table, message for message
    expected = {
        "GO MP36 Classic 8-Car":
            "CrpError: CustomAssetMetaData 'GO MP36 Classic 8-Car': "
            "decoded 1835 of 2880 bytes (1045 unread)",
        "GO MP36 Classic 8-Car_trailer0":
            "CrpError: CustomAssetMetaData 'GO MP36 Classic 8-Car_trailer0': "
            "decoded 1533 of 2578 bytes (1045 unread)",
        "GO MP36 Classic 8-Car_trailer1":
            "CrpError: CustomAssetMetaData 'GO MP36 Classic 8-Car_trailer1': "
            "decoded 1533 of 2578 bytes (1045 unread)",
        "GO MP36 Classic 8-Car_trailer2":
            "CrpError: CustomAssetMetaData 'GO MP36 Classic 8-Car_trailer2': "
            "decoded 1533 of 2578 bytes (1045 unread)",
        "GO MP36 Classic 8-Car_Data":
            "CrpError: UnityEngine.GameObject 'GO MP36 Classic 8-Car_Data': "
            "decoded 3408 of 4804 bytes (1396 unread)",
        "TrailerGO MP36 Classic 8-Car0":
            "CrpError: UnityEngine.GameObject 'TrailerGO MP36 Classic 8-Car0': "
            "decoded 3093 of 549570 bytes (546477 unread)",
        "TrailerGO MP36 Classic 8-Car1":
            "CrpError: UnityEngine.GameObject 'TrailerGO MP36 Classic 8-Car1': "
            "decoded 3093 of 550786 bytes (547693 unread)",
        "TrailerGO MP36 Classic 8-Car2":
            "CrpError: UnityEngine.GameObject 'TrailerGO MP36 Classic 8-Car2': "
            "decoded 3093 of 548146 bytes (545053 unread)",
    }
    assert result["failures"] == expected


def test_a_naive_structural_check_breaks_four_assets_with_the_wrong_error(package8,
                                                                        index):
    """§3.5: dropping `classify() == NONE` from `is_structural` is not a soft failure.

    `System.Single` then offers `structural` first; the reader consumes the next
    field's header as a field count and runs off the end. `Cursor._take` raises
    `CrpError`, not `Undecodable`, so nothing rewinds and the error names no type.
    """
    original = TypeIndex.is_structural

    def naive(self, type_name):
        entry = self.types.get(type_name)
        if not entry or entry.get("kind") != "class":
            return False
        return not entry.get("unityObject", False)

    TypeIndex.is_structural = naive
    try:
        assert [s.category for s in
                body._candidates("System.Single", "x", index, 6)] == [
            "structural", "inline", "none"]
        broken = decode.decode_all(package8, index)
    finally:
        TypeIndex.is_structural = original

    assert len(broken["decoded"]) == 52
    assert len(broken["failures"]) == 4
    messages = sorted(broken["failures"].values())
    assert all("read past end" in m for m in messages), messages
    assert all("unread)" not in m for m in messages), messages
    assert sorted(broken["failures"]) == [
        "GO MP36 Classic 8-Car_Data",
        "TrailerGO MP36 Classic 8-Car0",
        "TrailerGO MP36 Classic 8-Car1",
        "TrailerGO MP36 Classic 8-Car2",
    ]


# ---------------------------------------------------------------------------
# 04-two-serializers.md §4.1 -- routing by asset type, never by sniffing
# ---------------------------------------------------------------------------


def test_asset_type_numbers_and_the_routing_set(package8):
    """§4.1: Locale is 80, LocaleOverride 81, and this package has exactly one."""
    assert decode.LOCALE_ASSET_TYPES == {80, 81}
    locales = [(entry.name, entry.type) for entry in package8 if entry.type in (80, 81)]
    assert locales == [(LOCALE_ASSET, 80)]


def test_exactly_one_payload_goes_to_the_dataserializer(package8, index, monkeypatch):
    """§4.1: `decode_asset` routes by `entry.type`; only the 221-byte locale goes."""
    sizes: list[int] = []
    original = dataserializer.decode_locale

    def recording(payload, version=6):
        sizes.append(len(payload))
        return original(payload, version)

    monkeypatch.setattr(dataserializer, "decode_locale", recording)
    result = decode.decode_all(package8, index)
    assert sizes == [LOCALE_SIZE]
    assert len(result["decoded"]) == 56 and result["failures"] == {}


# ---------------------------------------------------------------------------
# 04-two-serializers.md §4.3 -- the DataSerializer payload
# ---------------------------------------------------------------------------


def test_locale_payload_bytes_match_the_documented_walk(package8):
    """§4.3: 221 bytes at 15,408,964, version 3 in *big-endian*, big-endian bounds."""
    asset = package8.by_name(LOCALE_ASSET)
    assert (asset.type, asset.size) == (80, LOCALE_SIZE)
    assert package8.data_start + asset.offset == LOCALE_OFFSET
    payload = package8.payload(asset)
    assert payload[:9] == LOCALE_PREFIX
    assert len(payload) == LOCALE_SIZE

    # big-endian version word, and the uint16 pair the C# reader actually consumes
    assert struct.unpack_from(">I", payload, 0)[0] == 3
    assert struct.unpack_from(">HH", payload, 0) == (0, 3)
    assert struct.unpack_from("<H", payload, 2)[0] == 768, "little-endian reads 768"

    # root marker, type marker, then a 24-bit length with the 8-bit-delta flag
    assert payload[4] == 0xFE and payload[5] == 0xFE
    assert int.from_bytes(payload[6:9], "big") == 0x800000 | len(LOCALE_TYPE_STRING)


def test_no_string_in_the_locale_payload_is_literal(package8):
    """§4.3: the shared table is the point -- every char is a delta from U+0080."""
    payload = package8.payload(package8.by_name(LOCALE_ASSET))
    for text in (LOCALE_TYPE_STRING, "VEHICLE_TITLE", "GO MP36 Classic 8-Car_Data",
                 "Locale,", "ColossalFramework"):
        assert payload.count(text.encode()) == 0, text

    # the first two deltas of the encoded type name: 'C' then 'o'
    assert payload[9] == (ord("C") - 0x80) % 0x100 == 195
    assert payload[10] == ord("o") - ord("C") == 44
    # 3-byte length prefix + one byte per char, because every char is < U+0100
    assert 6 + 3 + len(LOCALE_TYPE_STRING) == 119


def test_locale_decodes_to_the_documented_tree(package8):
    """§4.3: version 3, one object, one type, two shared strings, exact consumption."""
    payload = package8.payload(package8.by_name(LOCALE_ASSET))
    result = dataserializer.decode_locale(payload)
    assert (result["version"], result["altVersion"]) == (3, 0)
    assert (result["consumed"], result["size"]) == (LOCALE_SIZE, LOCALE_SIZE)
    assert result["types"] == [LOCALE_TYPE_STRING]
    assert result["strings"] == LOCALE_STRINGS
    assert len(result["objects"]) == 1
    assert result["root"]["__type__"] == LOCALE_TYPE_STRING

    locale = result["root"]["__body__"]
    assert locale["nativeName"] == "???" and locale["englishName"] == "(O_o)"
    assert locale["steamAppID"] == 0
    assert locale["appendOverride"] is True          # version 3 reads it from the stream
    assert locale["strings"] == [{
        "key": {"identifier": "VEHICLE_TITLE", "index": 0,
                "key": "GO MP36 Classic 8-Car_Data"},
        "value": "GO MP36 Classic 8-Car",
    }]


def test_truncating_the_locale_is_reported_not_swallowed(package8):
    """§4.3: `decode_locale` requires exact consumption, like the reflection reader."""
    payload = package8.payload(package8.by_name(LOCALE_ASSET))
    for cut, offset in ((1, 0xDC), (2, 0xDB), (5, 0xD8)):
        with pytest.raises(dataserializer.DataSerializerError) as excinfo:
            dataserializer.decode_locale(payload[:-cut])
        assert str(excinfo.value) == f"read past end at 0x{offset:x} of 0x{offset:x}"


# ---------------------------------------------------------------------------
# 04-two-serializers.md §4.5/§4.6 -- the two wrong-reader diagnostics
# ---------------------------------------------------------------------------


def test_locale_through_the_reflection_reader_gives_the_empty_type_diagnostic(package8,
                                                                           index):
    """§4.5: the count is `0x80fefe03` read little-endian, and the type name is ''.

    The blank type in the message is itself the tell: a real reflection payload
    always names its type (`AssemblyQualifiedName` is never empty).
    """
    payload = package8.payload(package8.by_name(LOCALE_ASSET))
    assert struct.unpack_from("<i", payload, 3)[0] == FIELD_COUNT_FROM_MISPARSE
    assert struct.unpack_from(">i", payload, 0)[0] == 3, "the reader that works"

    with pytest.raises(body.Undecodable) as excinfo:
        body.decode_payload(payload, index, package8.version)
    # note the leading colon: the type name is the empty string
    assert str(excinfo.value) == f": implausible field count {FIELD_COUNT_FROM_MISPARSE}"
    assert isinstance(excinfo.value, crp.CrpError)


def test_the_misparse_is_a_three_byte_header_then_a_four_byte_count(package8):
    """§4.5: `00 isNull`, `00` empty type, `00` empty name, then the count."""
    payload = package8.payload(package8.by_name(LOCALE_ASSET))
    cur = crp.Cursor(payload)
    assert body.read_header(cur) == ("", "")        # isNull 00, two empty strings
    assert cur.tell() == 3
    assert cur.i32() == FIELD_COUNT_FROM_MISPARSE
    # and the four bytes of that count are the tail of the version word + markers
    assert payload[3:7] == b"\x03\xfe\xfe\x80"


def test_reflection_payload_through_the_locale_reader_names_the_bad_index(package8):
    """§4.6: the mirror image -- `object index 26996`, i.e. `"it"` from `Unity`."""
    mesh = next(iter(package8))
    payload = package8.payload(mesh)
    assert (mesh.type, mesh.size) == (4, 126_163)
    assert payload[:8] == b"\x00\x54\x55\x6e\x69\x74\x79\x45"
    assert struct.unpack_from(">H", payload, 0)[0] == 0x54
    assert struct.unpack_from(">H", payload, 4)[0] == 26_996        # "it"

    with pytest.raises(dataserializer.DataSerializerError) as excinfo:
        dataserializer.decode_locale(payload)
    assert str(excinfo.value) == "object index 26996 out of range (table has 0)"


def test_the_version_word_has_three_branches_and_locale_uses_the_first(index):
    """§4.4: `Deserialize` reads two uint16s; `lo <= 322 and hi <= 6` is the pair form."""
    def decode_version(word: bytes) -> tuple[int, int]:
        stream = dataserializer.DataSerializerStream(word + b"\xff")
        result = stream.decode()
        return result["version"], result["altVersion"]

    # (hi, lo) both small -> (altVersion, version) = (hi, lo)
    assert decode_version(b"\x00\x00\x00\x03") == (3, 0)
    assert decode_version(b"\x00\x02\x00\x01") == (1, 2)

    # hi has 0x8000 set -> version = (hi<<16|lo) & 0x7FFFFFFF, altVersion read next
    stream = dataserializer.DataSerializerStream(
        b"\x80\x00\x00\x07" + b"\x00\x00\x00\x09" + b"\xff")
    result = stream.decode()
    assert (result["version"], result["altVersion"]) == (7, 9)

    # neither -> plain big-endian version
    assert decode_version(b"\x00\x07\x00\x08") == (0x70008, 0)
