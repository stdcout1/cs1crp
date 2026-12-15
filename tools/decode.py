"""
One entry point that decodes any asset in a `.crp`, whatever serializer wrote it.

Three payload kinds exist inside a package and the type of the payload is decided by
the *asset type* recorded in the index, not by the bytes:

  * AssetType.Locale (80), AssetType.LocaleOverride (81)
        `Package.AddAsset(string, Locale, ...)` runs
        `DataSerializer.Serialize(stream, Mode.Memory, 3u, locale)`
        (decomp: ColossalManaged/ColossalFramework.Packaging/Package.cs:776-781).
        There is no CRAP header on these payloads -- they open with a 4-byte version
        word -- so walking them with `body` desynchronises on the first field. Decode
        them with `dataserializer`.

  * everything else that has a payload
        `AssetSerializer.SerializeHeader` + `PackageSerializer.Serialize`, i.e. the
        reflection-driven format `body.py` implements.

  * AssetType.Assembly / Package / Text / Data with no payload
        Recorded with a payload, but nothing worth decoding.

`decode_asset` returns a `DecodedAsset` for the first two and refuses loudly for a
payload it cannot account for, so a caller can treat "decoded" as proof.
"""

from __future__ import annotations

from typing import Any, Optional

import crp
import dataserializer
from body import DecodedAsset, decode_payload
from crp import CrpError
from typeindex import TypeIndex

# ColossalFramework.Packaging.Package.AssetType values for the DataSerializer payloads
LOCALE_ASSET_TYPES = {80, 81}


class UnsupportedAsset(CrpError):
    """An asset whose payload this reader has no decode path for."""


def decode_asset(package: crp.CrpPackage, entry: crp.AssetEntry,
                 index: TypeIndex) -> DecodedAsset:
    """Decode one asset of a package, choosing the reader by asset type."""
    payload = package.payload(entry)
    if entry.type in LOCALE_ASSET_TYPES:
        return dataserializer.decode_locale(payload, package.version)
    return decode_payload(payload, index, package.version)


def decode_all(package: crp.CrpPackage, index: TypeIndex) -> dict[str, Any]:
    """Decode every asset, returning the successes and the failures separately."""
    decoded: dict[str, Any] = {}
    failures: dict[str, str] = {}
    for entry in package:
        try:
            decoded[entry.name] = decode_asset(package, entry, index)
        except CrpError as exc:
            failures[entry.name] = f"{type(exc).__name__}: {exc}"
    return {"decoded": decoded, "failures": failures}
