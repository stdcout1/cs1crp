"""`.crp` container v4/v5 pad every payload to a power of two; v6/v7 do not.

Found while scoping the five-vehicle port wave: three of the five workshop packs
are v4/v5 and 25, 9 and 9 assets failed to decode with a trailing "N unread"
tail. The unread bytes were all nulls and each payload size was exactly the next
power of two above the real body, so the tail was container padding rather than
unparsed data -- the decoder was right to demand exact consumption of an object
and wrong to treat padding as part of it.

The rule is pinned to the CONTAINER VERSION rather than sniffed from the bytes,
because a v6/v7 payload with an unread tail is a real parse failure and must keep
failing. `test_a_v6_tail_is_still_an_error` is the guard that keeps the tolerance
from spreading.
"""
from __future__ import annotations

import os
import struct

import pytest

import body
import crp
import dataserializer
import decode
from typeindex import TypeIndex

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
WORKSHOP = r"C:\Users\dev01\Downloads\New folder\steamapps\workshop\content\255710"


@pytest.fixture(scope="session")
def index() -> TypeIndex:
    """The same session-scoped index `test_crp.py` exposes; this module owns its own
    so it can run alone without importing a sibling test module."""
    return TypeIndex.load(os.path.join(ROOT, "cs1types.json"))

# (folder, file, container version, assets) -- measured, not assumed.
PACKS = [
    ("1757945945", "GO MP36 Classic 8-Car.crp", 6, 56),
    (os.path.join("toronto t1"), "TTCT1SubwayTrain.crp", 5, 39),
    (os.path.join("mci d4 go"), "GO_Enviro_update.crp", 4, 17),
    ("ddgo", "mci-d4505-go.crp", 4, 17),
    ("novabus", "TTCNovaLFS60.crp", 7, 30),
    ("orion", "TTCOrionVII.crp", 7, 17),
]


def _pack(folder, name):
    path = os.path.join(WORKSHOP, folder, name)
    if not os.path.isfile(path):
        pytest.skip(f"workshop pack not present: {path}")
    return path


@pytest.mark.parametrize("folder,name,version,count", PACKS)
def test_container_version_and_asset_count(folder, name, version, count):
    """The version word is what the padding rule keys on, so pin it per pack."""
    pkg = crp.CrpPackage.from_file(_pack(folder, name))
    assert pkg.version == version
    assert len(pkg.assets) == count


@pytest.mark.parametrize("folder,name,version,count", PACKS)
def test_every_asset_decodes(index, folder, name, version, count):
    """Every pack in the wave must decode with zero failures.

    Before the padding fix this was 25 / 9 / 9 failures on the v4 and v5 packs,
    which silently made three of the five port targets unportable.
    """
    pkg = crp.CrpPackage.from_file(_pack(folder, name))
    result = decode.decode_all(pkg, index)
    assert result["failures"] == {}, result["failures"]
    assert len(result["decoded"]) == count


@pytest.mark.parametrize("folder,name,version,count", PACKS)
def test_only_v4_and_v5_payloads_carry_padding(index, folder, name, version, count):
    """Padding appears exactly where the format says it does, and nowhere else."""
    pkg = crp.CrpPackage.from_file(_pack(folder, name))
    result = decode.decode_all(pkg, index)
    padded = [
        key for key, asset in result["decoded"].items()
        if getattr(getattr(asset, "trace", None), "padding", 0)
        or getattr(asset, "padding", 0)
    ]
    if version >= 6:
        assert padded == [], f"v{version} pack reported padding on {padded}"
    else:
        assert padded, f"v{version} pack reported no padding at all"


def test_a_v6_tail_is_still_an_error(index):
    """The guard: the tolerance must never fire on a v6/v7 payload.

    A v6 payload with a non-null tail is a real parse failure and the exact-
    consumption check has to keep rejecting it, or the whole dump pipeline loses
    the property that "decoded" means the bytes were understood.
    """
    pkg = crp.CrpPackage.from_file(_pack("1757945945", "GO MP36 Classic 8-Car.crp"))
    entry = pkg.by_name("GO MP36 Classic 8-Car")

    # Append a non-null byte and re-decode at v6: the check must fire.
    payload = pkg.payload(entry)
    with pytest.raises(crp.CrpError, match=r"unread"):
        body.decode_payload(payload + b"\x00", index, 6)

    # Same bytes, declared v4: the (all-null) tail is padding and is tolerated.
    relaxed = body.decode_payload(payload + b"\x00", index, 4)
    assert relaxed.trace.padding == 1
    assert relaxed.trace.exact is True


def test_a_v4_payload_with_a_non_null_tail_is_still_an_error(index):
    """Relaxing for v4 must not mean accepting arbitrary junk on v4."""
    pkg = crp.CrpPackage.from_file(_pack("1757945945", "GO MP36 Classic 8-Car.crp"))
    payload = pkg.payload(pkg.by_name("GO MP36 Classic 8-Car"))
    with pytest.raises(crp.CrpError, match=r"unread"):
        body.decode_payload(payload + b"\xff", index, 4)


def test_locale_padding_follows_the_same_rule():
    """The DataSerializer path needs the rule too: it has its own exact check.

    Measured tails on v4/v5 packs: toronto t1 40 nulls, mci d4 go 36, ddgo 46.
    """
    for folder, name, version in [
        ("toronto t1", "TTCT1SubwayTrain.crp", 5),
        ("mci d4 go", "GO_Enviro_update.crp", 4),
        ("ddgo", "mci-d4505-go.crp", 4),
    ]:
        path = os.path.join(WORKSHOP, folder, name)
        if not os.path.isfile(path):
            pytest.skip(f"workshop pack not present: {path}")
        pkg = crp.CrpPackage.from_file(path)
        locale = [e for e in pkg.assets if e.type in (80, 81)]
        assert len(locale) == 1, f"{name}: {len(locale)} locale assets"
        result = dataserializer.decode_locale(pkg.payload(locale[0]), version)
        assert result["padding"] > 0, f"{name}: expected padding on the locale"
        assert result["consumed"] == result["size"]

    # and a v6 locale with a junk tail still fails
    pkg = crp.CrpPackage.from_file(_pack("1757945945", "GO MP36 Classic 8-Car.crp"))
    locale = [e for e in pkg.assets if e.type in (80, 81)][0]
    with pytest.raises(dataserializer.DataSerializerError, match=r"unread"):
        dataserializer.decode_locale(pkg.payload(locale) + b"junk", 6)
