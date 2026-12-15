"""
Write and read Cities: Skylines II `.cok` asset packages.

Why hand-authoring is legitimate (verified by decompile, not assumed)
--------------------------------------------------------------------
A `.cok` is a ZIP whose entry names carry an asset id, and the game resolves
*packaged* assets purely from that id -- it never recomputes one:

  * `Colossal.IO.AssetDatabase.FileSystemDataSource` walks the zip entries and
    takes each asset's `Hash128` from the sibling `<entry>.cid` file
    (`dictionary.TryGetValue(item.Name + ".cid")` then `Hash128.TryParse`),
    falling back to `default(Hash128)` when there is none.
  * The recomputing path (`LoadOrCreateGuid`, which derives the id from the
    source path) is guarded by `if (!fi.isPackaged)`.
  * Non-`Stored` entries are rejected: the reader logs "uses compression method
    {3} that is not supported", so every entry must be `ZIP_STORED`.

Consequence: any id we choose is valid as long as every `$fstrref:"CID:<id>"`
inside our prefab JSON names a `.cid` we actually wrote. `verify()` checks that.

What CANNOT be hand-authored
---------------------------
Virtual texturing. `Game.UI.Editor.PackageHelper.BuildVT` runs
`AssetImportPipeline.ConvertSurfacesToVT(...)` + `BuildMidMipsCache(...)` and
then deletes the source textures; the shipped reference pack accordingly holds
`StreamingData~/VT/*.VTTexture`, a `.VTSurface` per surface and
`TS512_MB3.MidMips`, and every `.Surface` in it has `isVTMaterial = 1`. Those
artefacts come from native code (tile size 512, 3 mid-mips). This writer
therefore emits **non-VT surfaces** (`isVTMaterial = 0`), which is a supported
on-disk state because the loader only dereferences the VT header when the flag
is set -- but it is not what the shipped pack looks like, so it has to be
validated in game rather than assumed.

Id derivation, for when you want to match the editor exactly
------------------------------------------------------------
    CID = XXH3-128(UTF-16LE(rootPath + "/" + assetName + "." + extension))

printed as four little-endian uint32 lanes, 8 hex digits each -- from
`Colossal.Hash128.Calculate(string)` (`length = data.Length * 2`) plus
`HashUtils.GetHash(obj, rootPath)`. The `importSeed` from
`Game.Settings.EditorSettings` is NOT part of this; it only names the
`ImportedData/<seed>/...` folder.
"""

from __future__ import annotations

import hashlib
import io
import json
import re
import struct
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Optional

# ZipPackageWriter pins every entry to this timestamp, so output is reproducible.
PACKAGE_DATETIME = (2023, 10, 24, 0, 0, 0)

# Asset extensions that carry a .cid sidecar in a package.
ASSET_EXTENSIONS = (".Prefab", ".Geometry", ".Surface", ".Texture", ".loc", ".png")


# ---------------------------------------------------------------- id helpers


def hash128_lanes(text_value: str) -> str:
    """`Colossal.Hash128` of a string, in the exact form `ToString()` prints.

    `Calculate(string)` hashes `data.Length * 2` bytes over the raw UTF-16LE
    character data, so this is xxHash3-128 over that encoding -- not over UTF-8.
    The result is four little-endian u32 lanes, each printed as 8 hex digits.
    """
    import xxhash

    digest = xxhash.xxh3_128(text_value.encode("utf-16-le")).digest()
    out = []
    for lane in range(4):
        value = struct.unpack_from("<I", digest, lane * 4)[0]
        out.append(f"{value:08x}")
    return "".join(out)


def asset_cid(root_path: str, asset_name: str, extension: str) -> str:
    """The id the editor would assign: hash of `<rootPath>/<name><ext>`."""
    ext = extension if extension.startswith(".") else "." + extension
    return hash128_lanes(f"{root_path}/{asset_name}{ext}")


def stable_cid(seed: str) -> str:
    """A deterministic stand-in id when you do not want to imitate the editor."""
    return hashlib.md5(seed.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------- prefab JSON

_FSTRREF = re.compile(r'\$fstrref:"([^"]+)"')


@dataclass
class PrefabDocument:
    """A `.Prefab` text, keeping what a rewriter needs.

    The dialect is JSON plus unquoted `$fstrref:"CID:..."` tokens and *positional*
    members for value types (`{ "$type": "..Quaternion..", 0, 0, 0, 1 }`). Both
    break `json.loads`, so the raw text is authoritative and all reference
    rewriting happens on the text.
    """
    text: str
    references: list = field(default_factory=list)
    prefab_type: str = ""
    name: str = ""

    @classmethod
    def parse(cls, text: str) -> "PrefabDocument":
        doc = cls(text=text)
        doc.references = sorted(set(_FSTRREF.findall(text)))
        m = re.search(r'"\$type":\s*"0\|([^"]+)"', text)
        if m:
            doc.prefab_type = m.group(1).split(",")[0].strip()
        m = re.search(r'"name":\s*"([^"]*)"', text)
        if m:
            doc.name = m.group(1)
        return doc

    def remap(self, mapping: dict) -> str:
        """Rewrite `CID:<old>` references through `mapping`."""
        def swap(match):
            ref = match.group(1)
            if ref.startswith("CID:"):
                return '$fstrref:"CID:%s"' % mapping.get(ref[4:], ref[4:])
            return match.group(0)

        return _FSTRREF.sub(swap, self.text)


# ------------------------------------------------------------- package writer


@dataclass
class PackageEntry:
    name: str
    data: bytes
    cid: Optional[str] = None     # None for non-asset entries (MidMips, deps, ...)

    @property
    def is_asset(self) -> bool:
        return any(self.name.endswith(ext) for ext in ASSET_EXTENSIONS)


class CokPackage:
    """A `.cok` under construction."""

    def __init__(self) -> None:
        self.entries = {}

    # ---- population ---------------------------------------------------

    def add(self, name: str, data, cid=None) -> None:
        # Accept str payloads for prefab JSON convenience, but always store bytes
        # so every consumer (verify, write, zipfile) sees one type.
        if isinstance(data, str):
            data = data.encode("utf-8")
        self.entries[name] = PackageEntry(name, data, cid)

    def add_file(self, path: Path, name=None, cid=None) -> None:
        self.add(name or path.name, path.read_bytes(), cid)

    def add_asset(self, stem: str, extension: str, data: bytes, cid: str) -> str:
        """Add `<stem>.<ext>` plus its `.cid` sidecar. Returns the entry name."""
        ext = extension if extension.startswith(".") else "." + extension
        name = f"{stem}{ext}"
        self.add(name, data, cid)
        self.add(name + ".cid", cid.encode("utf-8"), None)
        return name

    def add_package_deps(self, mod_dependencies=(), dlc_dependencies=(),
                         previews=()) -> None:
        payload = {
            "modDependencies": list(mod_dependencies),
            "dlcDependencies": list(dlc_dependencies),
            "previews": list(previews),
        }
        # The real file is UTF-8 with a BOM (81 bytes for the empty case).
        self.add("package.deps",
                 b"\xef\xbb\xbf" + json.dumps(payload, separators=(",", ":")).encode("utf-8"))

    # ---- writing ------------------------------------------------------

    def write(self, path: Path) -> Path:
        """Write the package. Every entry is STORED and timestamps are pinned."""
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_STORED) as zf:
            for name in sorted(self.entries):
                info = zipfile.ZipInfo(name, date_time=PACKAGE_DATETIME)
                info.compress_type = zipfile.ZIP_STORED
                info.external_attr = 0
                zf.writestr(info, self.entries[name].data)
        path.write_bytes(buffer.getvalue())
        return path

    # ---- verification -------------------------------------------------

    def verify(self) -> list:
        """Check what the format requires. Empty list means clean.

        Each check maps to a real failure mode:
          * a compressed entry is rejected outright by the loader,
          * a missing `.cid` makes the asset resolve to the null Hash128,
          * a `.cid` body that disagrees with the entry name makes the two id
            sources disagree (the shipped pack has this, so the body is treated
            as authoritative and a mismatch is reported, not fatal),
          * a `CID:` reference with no matching asset is a dangling dependency.
        """
        problems = []
        for name, entry in self.entries.items():
            if len(entry.data) == 0:
                problems.append(f"{name}: empty entry")
            if entry.cid is None:
                continue
            if len(entry.cid) != 32:
                problems.append(f"{name}: cid {entry.cid!r} is not 32 chars")
            if name.endswith(".cid"):
                continue
            sidecar = self.entries.get(name + ".cid")
            if sidecar is None:
                problems.append(f"{name}: missing .cid sidecar")
            elif sidecar.data.decode("utf-8", "replace").strip() != entry.cid:
                problems.append(f"{name}: .cid body disagrees with the entry cid")

        known = {e.cid for e in self.entries.values() if e.cid}
        for name, entry in self.entries.items():
            if not name.endswith(".Prefab"):
                continue
            raw = entry.data
            text = raw.decode("utf-8-sig") if isinstance(raw, (bytes, bytearray)) else str(raw)
            doc = PrefabDocument.parse(text)
            for ref in doc.references:
                if ref.startswith("CID:") and ref[4:] not in known:
                    problems.append(f"{name}: dangling reference {ref}")
        return problems


def read_package(path: Path) -> CokPackage:
    """Read a `.cok` back into a `CokPackage` (for tests and for re-packing)."""
    package = CokPackage()
    with zipfile.ZipFile(path) as zf:
        names = set(zf.namelist())
        for info in zf.infolist():
            data = zf.read(info.filename)
            cid = None
            if not info.filename.endswith(".cid"):
                sidecar = info.filename + ".cid"
                if sidecar in names:
                    cid = zf.read(sidecar).decode("utf-8").strip()
            package.add(info.filename, data, cid)
    return package


def repack(source: Path, target: Path) -> list:
    """Read a `.cok` and write it back. Returns the verification problems."""
    package = read_package(source)
    problems = package.verify()
    package.write(target)
    return problems
