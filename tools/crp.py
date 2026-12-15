"""
Reader for Cities: Skylines 1 `.crp` asset packages (ColossalFramework.Packaging.Package).

Format reverse-engineered from the shipped managed assembly
`Cities_Data/Managed/ColossalManaged.dll`
  -> ColossalFramework.Packaging/Package.cs : ReadIndexTable()
  -> ColossalFramework.Packaging/PackageSerializer.cs / AssetSerializer.cs
  -> ColossalFramework.Security/SecurityHelper.cs (MD5 checksum)

Container layout (all integers little-endian):

    char[4]   'CRAP'
    uint16    format version            (shipped is 13; this pack is 6)
    string    package name              (workshop id / asset name)
    string    author                    (AES-encrypted if non-empty, see SimpleAES)
    uint32    package version
    string    main asset name
    int32     asset count
    int64     data start offset         (absolute)
    repeat asset count:
        string  asset name
        string  checksum                (lowercase hex MD5 of the asset payload)
        int32   asset type
        int64   offset  (relative to data start)
        int64   size
    <data region>

`string` is .NET BinaryWriter encoding: 7-bit-encoded byte length, then UTF-8.

Every asset payload begins with an AssetSerializer header:
    bool    isNull
    string  assembly-qualified type name
    string  asset name
then a type-specific body (see body.py).

No third-party dependencies; Python 3.9+.
"""

from __future__ import annotations

import hashlib
import struct
from dataclasses import dataclass, field
from typing import Iterator, Optional

MAGIC = b"CRAP"

# ColossalFramework.Packaging.Package.AssetType
ASSET_TYPES = {
    0: "Unknown",
    1: "Object",
    2: "Material",
    3: "Texture",
    4: "StaticMesh",
    50: "Text",
    51: "Assembly",
    52: "Data",
    53: "Package",
    80: "Locale",
    81: "LocaleOverride",
    100: "User",
}

# UserAssetType (Assembly-CSharp) continues from User = 100
USER_ASSET_TYPES = {
    100: "MapMetaData",
    101: "SaveGameMetaData",
    102: "SystemMapMetaData",
    103: "CustomAssetMetaData",
    104: "ColorCorrection",
    105: "DistrictStyleMetaData",
    106: "MapThemeMetaData",
    107: "MapThemeMapMetaData",
    108: "ScenarioMetaData",
}


def type_name(value: int) -> str:
    return ASSET_TYPES.get(value) or USER_ASSET_TYPES.get(value) or f"Type{value}"


class CrpError(Exception):
    pass


class Cursor:
    """Little-endian reader over a bytes buffer with .NET BinaryReader semantics."""

    __slots__ = ("buf", "pos")

    def __init__(self, buf: bytes, pos: int = 0):
        self.buf = buf
        self.pos = pos

    def tell(self) -> int:
        return self.pos

    def remaining(self) -> int:
        return len(self.buf) - self.pos

    def _take(self, n: int) -> bytes:
        end = self.pos + n
        if end > len(self.buf):
            raise CrpError(
                f"read past end: want {n} bytes at 0x{self.pos:x}, have {self.remaining()}"
            )
        out = self.buf[self.pos:end]
        self.pos = end
        return out

    def unpack(self, fmt: str):
        size = struct.calcsize(fmt)
        return struct.unpack(fmt, self._take(size))[0]

    def u8(self) -> int:
        return self._take(1)[0]

    def bool(self) -> bool:
        return self.u8() != 0

    def i16(self) -> int:
        return self.unpack("<h")

    def u16(self) -> int:
        return self.unpack("<H")

    def i32(self) -> int:
        return self.unpack("<i")

    def u32(self) -> int:
        return self.unpack("<I")

    def i64(self) -> int:
        return self.unpack("<q")

    def u64(self) -> int:
        return self.unpack("<Q")

    def f32(self) -> float:
        return self.unpack("<f")

    def chars(self, n: int) -> str:
        return self._take(n).decode("latin-1")

    def bytes(self, n: int) -> bytes:
        return self._take(n)

    def dotnet_string(self) -> str:
        length = 0
        shift = 0
        while True:
            b = self.u8()
            length |= (b & 0x7F) << shift
            shift += 7
            if not b & 0x80:
                break
        return self._take(length).decode("utf-8", "replace")

    def byte_array(self) -> bytes:
        return self.bytes(self.i32())


@dataclass
class AssetEntry:
    name: str
    checksum: str
    type: int
    offset: int          # relative to data start
    size: int
    index: int

    @property
    def type_name(self) -> str:
        return type_name(self.type)


@dataclass
class CrpPackage:
    path: str
    data: bytes
    version: int
    name: str
    author_encrypted: str
    package_version: int
    main_asset: str
    data_start: int
    assets: list[AssetEntry] = field(default_factory=list)

    # ---- construction -------------------------------------------------

    @classmethod
    def from_file(cls, path: str) -> "CrpPackage":
        with open(path, "rb") as fh:
            return cls.from_bytes(fh.read(), path)

    @classmethod
    def from_bytes(cls, data: bytes, path: str = "<memory>") -> "CrpPackage":
        cur = Cursor(data)
        if cur.bytes(4) != MAGIC:
            raise CrpError(f"{path}: not a CRAP package")
        pkg = cls(
            path=path,
            data=data,
            version=cur.u16(),
            name=cur.dotnet_string(),
            author_encrypted=cur.dotnet_string(),
            package_version=cur.u32(),
            main_asset=cur.dotnet_string(),
            data_start=0,  # read after the asset count, see below
        )
        count = cur.i32()
        pkg.data_start = cur.i64()
        for i in range(count):
            pkg.assets.append(
                AssetEntry(
                    name=cur.dotnet_string(),
                    checksum=cur.dotnet_string(),
                    type=cur.u32(),
                    offset=cur.i64(),
                    size=cur.i64(),
                    index=i,
                )
            )
        expected = cur.tell()
        if expected != pkg.data_start:
            raise CrpError(
                f"{path}: index ends at 0x{expected:x} but data start is "
                f"0x{pkg.data_start:x}"
            )
        return pkg

    # ---- access --------------------------------------------------------

    def payload(self, asset: AssetEntry) -> bytes:
        start = self.data_start + asset.offset
        end = start + asset.size
        if end > len(self.data):
            raise CrpError(
                f"{self.path}: asset {asset.name!r} runs to 0x{end:x}, file is "
                f"0x{len(self.data):x}"
            )
        return self.data[start:end]

    def __iter__(self) -> Iterator[AssetEntry]:
        return iter(self.assets)

    def __len__(self) -> int:
        return len(self.assets)

    def by_name(self, name: str) -> Optional[AssetEntry]:
        for asset in self.assets:
            if asset.name == name:
                return asset
        return None

    def of_type(self, t: int) -> list[AssetEntry]:
        return [a for a in self.assets if a.type == t]

    # ---- verification --------------------------------------------------

    def verify(self) -> list[str]:
        """Re-hash every asset and compare against the index checksum.

        Returns a list of human-readable problems; empty means every asset's
        MD5 matches the checksum recorded in the index.
        """
        problems: list[str] = []
        for asset in self.assets:
            digest = hashlib.md5(self.payload(asset)).hexdigest()
            if digest != asset.checksum:
                problems.append(
                    f"{asset.name!r} [{asset.type_name}]: index checksum "
                    f"{asset.checksum} != payload md5 {digest}"
                )
        if self.data_start + sum(a.size for a in self.assets) > len(self.data):
            problems.append(
                "asset extents run past the end of the file "
                f"(data start 0x{self.data_start:x}, "
                f"assets {sum(a.size for a in self.assets)} bytes, "
                f"file {len(self.data)} bytes)"
            )
        return problems
