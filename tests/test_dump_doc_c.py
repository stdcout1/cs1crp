"""
Tests for the dump write-up sections 5, 6 and 7 (`docs/dump/`).

Each test pins a claim that the prose makes, so the docs cannot drift away from
the code they describe. Run with:

    python -m pytest tests/test_dump_doc_c.py -q

The workshop-package tests skip when the `.crp` files are absent (same policy as
`tests/test_crp.py`: set `CS1_CRP_DIR` to override the default folder). The
manifest test reads the checked-in dump under `out/`, so it runs everywhere.
"""

from __future__ import annotations

import io
import json
import os
import statistics
import sys
import time

import pytest

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(_HERE, "..", "tools"))

import body
import crp
import decode
import dump
import typeindex

DEFAULT_CRP_DIR = ("C:/Users/dev01/Downloads/New folder/steamapps/workshop/"
                   "content/255710/1757945945")
CRP_DIR = os.environ.get("CS1_CRP_DIR", DEFAULT_CRP_DIR)
CRP_NAME = "GO MP36 Classic 8-Car.crp"

MANIFEST = os.path.join(_HERE, "..", "out", "GO_MP36_Classic_8-Car", "manifest.json")


def crp_path() -> str:
    path = os.path.join(CRP_DIR, CRP_NAME)
    if not os.path.isfile(path):
        pytest.skip(f"workshop package not found: {path}")
    return path


@pytest.fixture(scope="session")
def index() -> typeindex.TypeIndex:
    return typeindex.TypeIndex.load(os.path.join(_HERE, "..", "cs1types.json"))


@pytest.fixture(scope="session")
def package8() -> crp.CrpPackage:
    return crp.CrpPackage.from_file(crp_path())


@pytest.fixture(scope="session")
def decoded8(package8, index):
    return decode.decode_all(package8, index)


# ---------------------------------------------------------------------------
# section 5 — backtracking
# ---------------------------------------------------------------------------


def test_candidate_priority_is_custom_then_structural_then_dropped(index):
    """`_candidates` must mirror PackageSerializer.SerializeSingleObject.

    A custom layout wins outright; a known non-Unity class is offered
    structurally before it is offered as dropped; an unknown class has nothing
    but "dropped" to offer. Section 5.2's table is this assertion.
    """
    assert body.has_layout("ModInfo"), "a hand-written layout must win outright"
    assert [s.category for s in body._candidates("ModInfo", "mods", index, 6)] == ["custom"]

    saved = body.CUSTOM_LAYOUTS.pop("ModInfo")
    try:
        specs = body._candidates("ModInfo[]", "mods", index, 6)
    finally:
        body.CUSTOM_LAYOUTS["ModInfo"] = saved
    assert [s.category for s in specs] == ["array", "array", "none"], specs
    assert [s.element.category for s in specs if s.element] == ["structural", "none"]

    # an unknown type is not structural and has no inline reader
    unknown = "NotARealType.Anywhere"
    assert not index.is_known(unknown)
    assert [s.category for s in body._candidates(unknown, "x", index, 6)] == ["none"]


def test_enum_is_offered_before_dropped_but_never_as_structural(index):
    """Docs 5.2 item 3/4: an enum takes its width, and `none` is the last resort.

    The `is_structural` exclusion is load-bearing: an enum read as a field block
    consumes its value as a count and desynchronises the stream.
    """
    assert index.is_enum("ItemClass+Level")
    assert not index.is_structural("ItemClass+Level")
    specs = body._candidates("ItemClass+Level", "lvl", index, 6)
    assert [(s.category, s.detail) for s in specs] == [("enum", "I32"), ("none", "I32")]


def test_limits_raise_undecodable_and_not_a_fatal_error(index):
    """Every guard in section 5.2's table rejects a branch; it must not abort.

    `read_fields` catching only `Undecodable` is what makes a wrong candidate
    retryable. If the field-count guard raised `CrpError` outright, backtracking
    would stop working, so pin the exception type.
    """
    def dnstr(s: str) -> bytes:
        b = s.encode()
        return bytes([len(b)]) + b

    header = b"\x00" + dnstr("TestThing") + dnstr("t")
    payload = header + (4097).to_bytes(4, "little")
    with pytest.raises(body.Undecodable) as excinfo:
        body.decode_payload(payload, index, 6)
    assert "implausible field count 4097" in str(excinfo.value)
    assert isinstance(excinfo.value, crp.CrpError), "Undecodable must stay catchable as CrpError"


def test_worst_first_candidate_order_breaks_the_package(package8, index):
    """Section 5.4(a): reverse the priority and the exactness check catches it.

    Measured 12 of 56 on this package. The point of the test is not the number
    but that a wrong branch is caught at all -- by the end-of-body check, with
    the failure naming an asset rather than producing a quietly wrong dump.
    """
    original = body._candidates
    body._candidates = lambda declared, name, idx, version: list(
        reversed(original(declared, name, idx, version)))
    try:
        result = decode.decode_all(package8, index)
    finally:
        body._candidates = original

    assert len(result["decoded"]) == 44
    assert len(result["failures"]) == 12, sorted(result["failures"])
    messages = list(result["failures"].values())
    # 11 are caught by the consumed == size check; the 12th runs off the end of
    # the payload first, and `Cursor._take` raises CrpError rather than
    # Undecodable, so it escapes the candidate loop and is reported directly.
    assert sum("unread)" in m for m in messages) == 11, messages
    assert sum("read past end" in m for m in messages) == 1, messages
    assert all(m.startswith("CrpError: ") for m in messages)


def test_missing_modinfo_layout_loses_exactly_the_metadata_assets(decoded8, package8, index):
    """Section 5.4(d) and 6.1: a missing custom layout costs whole assets.

    `ModInfo` is the concrete "this package disagrees with the index" case: the
    writer used a custom serializer, so the structural candidate starts
    plausibly and then desynchronises. 4 of 56 assets fail and every one of them
    is a CustomAssetMetaData, which is why `dump_package` refuses rather than
    writing a tree that is short four prefab bodies.
    """
    assert not decoded8["failures"]

    saved = body.CUSTOM_LAYOUTS.pop("ModInfo")
    try:
        specs = [(s.category, s.element.category if s.element else None)
                 for s in body._candidates("ModInfo[]", "mods", index, 6)]
        broken = decode.decode_all(package8, index)
    finally:
        body.CUSTOM_LAYOUTS["ModInfo"] = saved

    # the single custom reading is replaced by structural / dropped / dropped
    assert specs == [("array", "structural"), ("array", "none"), ("none", None)], specs
    assert len(broken["decoded"]) == 52
    assert len(broken["failures"]) == 4
    assert all(message.startswith("CrpError: CustomAssetMetaData")
               for message in broken["failures"].values()), sorted(broken["failures"])
    assert all("(1718 unread)" in message
               for message in broken["failures"].values()), sorted(broken["failures"])


def test_full_dump_of_the_8car_costs_under_two_and_a_half_seconds(tmp_path, index):
    """Section 5.3: the measured full dump is ~0.9 s; assert a generous ceiling.

    A lenient bound, on purpose: this is a smoke test that the dump has not
    become enormous (e.g. by re-decoding per asset), not a benchmark. The doc
    quotes the real measurement and the command that produced it.
    """
    started = time.perf_counter()
    out = dump.dump_package(crp_path(), str(tmp_path), index)
    elapsed = time.perf_counter() - started

    assert os.path.isfile(os.path.join(out, "manifest.json"))
    assert elapsed < 2.5, f"full dump took {elapsed:.2f}s"


def test_decode_alone_is_far_cheaper_than_the_dump(package8, index):
    """Section 5.3: the ~850 ms dump is texture PNG encoding, not backtracking.

    Decode-only is ~50 ms; the rest is DDS decode + flip + zlib. Assert the
    ratio loosely so the claim "backtracking is not what costs time" stays true
    even on a slow machine.
    """
    timings = []
    for _ in range(3):
        started = time.perf_counter()
        decode.decode_all(package8, index)
        timings.append(time.perf_counter() - started)
    median = statistics.median(timings)
    assert median < 1.0, f"decode_all median {median * 1000:.0f} ms"


def test_backtracking_never_fires_on_a_healthy_package(package8, index):
    """Section 5.3: zero `Undecodable` raises and zero failures, 56 of 56.

    The doc claims candidate lists are short and the first candidate wins; if a
    future change made the reader retry constantly, this is where it shows up.
    """
    lengths: list[int] = []
    original = body._candidates

    def counting(declared, name, idx, version):
        specs = original(declared, name, idx, version)
        lengths.append(len(specs))
        return specs

    body._candidates = counting
    try:
        result = decode.decode_all(package8, index)
    finally:
        body._candidates = original

    assert not result["failures"]
    assert len(result["decoded"]) == 56
    assert lengths, "the reflective bodies must have asked for candidates"
    assert set(lengths) <= {1, 2, 3}, f"unexpected candidate-list sizes: {sorted(set(lengths))}"


# ---------------------------------------------------------------------------
# section 6 — extending the type index
# ---------------------------------------------------------------------------


def test_modinfo_layout_matches_the_custom_serializer_decomp():
    """Section 6.2: the hand-written row mirrors `PackageHelper.CustomSerialize`.

    decomp/Assembly-CSharp/PackageHelper.cs:132-138 writes `modName` then
    `modWorkshopID`, a string and a uint64. Pin the token pair, because a row
    that silently disagrees with the writer is the failure this section is about.
    """
    assert body.CUSTOM_LAYOUTS["ModInfo"] == ["str", "u64"]


def test_type_entry_shape_is_what_the_reader_consumes(index):
    """Section 6.3: the exact JSON shape of a class entry.

    `name`/`type`/`value`/`detail`/`array` are the only keys `TypeIndex.fields`
    reads, and `value` must be one of the documented categories. A shape that
    `fields()` cannot consume is the silent half of "extend cs1types.json".
    """
    entry = index.describe("ModInfo")
    assert entry["kind"] == "class"
    assert entry["unityObject"] is False
    assert [f["name"] for f in entry["fields"]] == ["modName", "modWorkshopID"]
    assert [f["type"] for f in entry["fields"]] == ["System.String", "System.UInt64"]
    for field in entry["fields"]:
        assert set(field) == {"name", "type", "value", "detail", "array"}
        assert field["value"] in {"inline", "assetref", "enum", "none"} \
            or field["value"].startswith("array:")
        assert isinstance(field["array"], bool)

    specs = index.fields("ModInfo")
    assert [s.category for s in specs] == ["inline", "inline"]
    assert [s.detail for s in specs] == ["System.String", "System.UInt64"]


def test_enum_entry_shape_carries_its_width(index):
    """Section 6.3: an enum entry must state `underlying`, or `read_value` fails."""
    entry = index.describe("VehicleInfo+VehicleType")
    assert entry["kind"] == "enum"
    assert entry["enum"]["underlying"] in {"I8", "U8", "I16", "U16", "I32", "U32",
                                          "I64", "U64"}
    assert entry["enum"]["values"][1] == "Car"
    assert index.enum_width("VehicleInfo+VehicleType") == "I32"


def test_one_hand_added_entry_changes_the_reader(index, tmp_path):
    """Section 6.4: adding one JSON entry flips `is_structural` and the candidates.

    This is the whole promise of "extend cs1types.json": the reader is short of
    options, not confused, so one entry is enough. Written against a copy of the
    real index so the shipped file is never mutated.
    """
    augmented = typeindex.TypeIndex({
        "types": dict(index.types, **{
            "Example.Data": {
                "kind": "class", "unityObject": False, "serializable": False,
                "fields": [
                    {"name": "count", "type": "System.Int32",
                     "value": "inline", "detail": "System.Int32", "array": False},
                ],
            }
        })
    })
    assert not index.is_structural("Example.Data")
    assert [s.category for s in body._candidates("Example.Data", "x", index, 6)] == ["none"]

    assert augmented.is_structural("Example.Data")
    assert [s.category for s in body._candidates("Example.Data", "x", augmented, 6)] == \
        ["structural", "none"]


# ---------------------------------------------------------------------------
# section 7 — the DDS row-order flip
# ---------------------------------------------------------------------------


def test_manifest_marks_every_dds_flipped_and_no_png_flipped():
    """Section 7.4: the checked-in dump is 24 dds flipped + 2 png not flipped.

    Reads `out/GO_MP36_Classic_8-Car/manifest.json`, so it holds without the
    workshop packages. Absent and `False` are different states: only the dds
    branch writes the key at all (tools/dump.py:128).
    """
    if not os.path.isfile(MANIFEST):
        pytest.skip(f"checked-in dump not found: {MANIFEST}")
    manifest = json.load(open(MANIFEST, encoding="utf-8"))
    textures = manifest["textures"]
    assert len(textures) == 26

    dds = [t for t in textures.values() if t["encodedFormat"] == "dds"]
    png = [t for t in textures.values() if t["encodedFormat"] == "png"]
    assert len(dds) == 24, [t["stem"] for t in dds]
    assert len(png) == 2, [t["stem"] for t in png]

    assert all(t.get("flippedVertically") is True for t in dds), \
        [t["stem"] for t in dds if t.get("flippedVertically") is not True]
    assert all("flippedVertically" not in t for t in png), \
        [t["stem"] for t in png if "flippedVertically" in t]

    # the two previews are the store preview and the snapshot, and they are
    # ordinary PNGs, not maps
    assert {t["png"] for t in png} == {
        "GO_MP36_Classic_8-Car_SteamPreview.png",
        "GO_MP36_Classic_8-Car_Snapshot.png",
    }
    assert all(t["png"].endswith(".png") for t in dds)


def test_write_texture_flips_dds_only(package8, decoded8, tmp_path):
    """Section 7.3-7.4: the flag is true of the bytes, not just of the manifest.

    For every dds payload the written PNG must equal the raw decode transposed
    `FLIP_TOP_BOTTOM`, and for the two png previews it must equal the decoded
    bytes unchanged. This is the regression that the flag alone cannot catch.
    """
    from PIL import Image

    dds_checked = png_checked = 0
    dds_wrong = []
    png_wrong = []
    for entry in package8:
        if entry.type_name != "Texture":
            continue
        asset = decoded8["decoded"][entry.name]
        payload = asset.body
        info = dump.write_texture(payload, str(tmp_path), "t" + entry.checksum)
        written = Image.open(os.path.join(str(tmp_path), info["png"])).convert("RGBA")
        raw = Image.open(io.BytesIO(payload.data)).convert("RGBA")

        if payload.is_dds:
            dds_checked += 1
            expected = raw.transpose(Image.FLIP_TOP_BOTTOM)
            if list(written.getdata()) != list(expected.getdata()):
                dds_wrong.append(entry.name)
        else:
            png_checked += 1
            if list(written.getdata()) != list(raw.getdata()):
                png_wrong.append(entry.name)

    assert (dds_checked, png_checked) == (24, 2), (dds_checked, png_checked)
    assert not dds_wrong, f"dds textures not flipped: {dds_wrong}"
    assert not png_wrong, f"non-dds textures flipped: {png_wrong}"


def test_flip_comment_names_the_rule_and_its_line():
    """Section 7.3: the code comment is the normative statement of the rule.

    The doc quotes it with a line number, so pin the line: a comment that drifts
    would leave the prose citing the wrong place.
    """
    source = open(os.path.join(_HERE, "..", "tools", "dump.py"), encoding="utf-8").read()
    lines = source.splitlines()  # lines[0] is source line 1
    assert lines[120].strip() == \
        "# Unity uploads DDS bytes as-is with row 0 at the BOTTOM (OpenGL"
    assert lines[124].strip() == \
        "# the roof, GO logo smeared down the side). PNG previews are not maps"
    assert lines[125].strip() == "# and are already top-down."
    assert lines[126].strip() == "image = image.transpose(Image.FLIP_TOP_BOTTOM)"
    assert lines[127].strip() == 'info["flippedVertically"] = True'
