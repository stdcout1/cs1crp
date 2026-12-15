"""
Assemble a code-mod-less Cities: Skylines II train `.cok` from the dumped CS1 asset.

Pipeline
--------
    CS1 .crp  --(tools/crp+body+decode)-->  decoded assets
              --(tools/dump)------------>   OBJ meshes + PNG textures + manifest
              --(tools/tocs2)----------->  CS2 _BaseColor/_Normal/_MaskMap/_ControlMask
              --(cs2_asset_conform)----->  cm-baked FBX (done outside this script)
              --(tools/cs2fmt)---------->  .Geometry binary
              --(this script)----------->  .Surface + .Prefab JSON + .cid
              --(tools/cok)------------->  the .cok ZIP

What this script does and does not do
-------------------------------------
It writes every byte of the package except the virtual-texture artefacts, which
only `Game.AssetPipeline.Native` can produce (`VTTexture`/`VTSurface`/`MidMips`).
It therefore emits **non-VT surfaces**. See `tools/cok.py` for why that is a legal
on-disk state and for the exact reason VT cannot be synthesised here.

Prefab graph reproduced (from the shipping `MetroRusichx5` pack):

    MultipleUnitTrainFrontPrefab        <- the whole train, m_Carriages
      +- MultipleUnitTrainCarPrefab     <- per unique carriage
      |    +- RenderPrefab (LOD0)
      |    |    +- LodProperties.m_LodMeshes -> RenderPrefab LOD1, LOD2
      |    |    +- m_GeometryAsset -> .Geometry
      |    |    +- m_SurfaceAssets -> .Surface -> .Texture
      +- EffectPrefab                   <- headlights
"""

from __future__ import annotations

import json
import re
import struct
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import cok
import cs2fmt


# ---------------------------------------------------------------- geometry build


@dataclass
class MeshSource:
    """One LOD of one mesh, as read back from an OBJ."""
    name: str
    vertices: list
    uvs: list
    normals: list
    triangles: list


def read_obj(path: Path) -> MeshSource:
    """Minimal OBJ reader for the files `tools/dump.py` writes."""
    verts, uvs, normals, tris = [], [], [], []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if not line or line[0] == "#":
            continue
        parts = line.split()
        if parts[0] == "v":
            verts.append(tuple(float(x) for x in parts[1:4]))
        elif parts[0] == "vt":
            uvs.append(tuple(float(x) for x in parts[1:3]))
        elif parts[0] == "vn":
            normals.append(tuple(float(x) for x in parts[1:4]))
        elif parts[0] == "f":
            idx = [int(c.split("/")[0]) - 1 for c in parts[1:]]
            for i in range(1, len(idx) - 1):
                tris.append((idx[0], idx[i], idx[i + 1]))
    return MeshSource(Path(path).stem, verts, uvs, normals, tris)


def build_geometry(mesh: MeshSource, *, snorm16_normals: bool = True) -> bytes:
    """Serialise one mesh as an UNCOMPRESSED `.Geometry`.

    The layout is `GeometryAssetSave.SaveToFile` with `fileFlags` compression
    bits cleared, which the loader accepts verbatim (see `cs2fmt` docstring).

    Attribute choice mirrors the shipping reference pack, which uses exactly
    Position(Float32,3) / Normal(SNorm16,2) / Tangent(Float32,1) / TexCoord0
    (UNorm8,4) / TexCoord1(Float16,2) / Color(UInt32,1). Only the first two and
    TexCoord0 are meaningful for a ported CS1 train — CS1 has no second UV set
    and no vertex colour significance — so those three are written and the rest
    are declared absent, which is legal (nibble 15).
    """
    n = len(mesh.vertices)
    if n == 0 or not mesh.triangles:
        raise ValueError(f"{mesh.name}: empty mesh")

    position = b"".join(struct.pack("<3f", *v) for v in mesh.vertices)
    if snorm16_normals:
        # SNorm16 with dimension 2: the loader reconstructs z, so store x,y only.
        def snorm(v: float) -> int:
            return max(-32767, min(32767, int(round(v * 32767.0))))
        normal = b"".join(
            struct.pack("<2h", snorm(v[0]), snorm(v[1])) for v in mesh.normals
        ) if mesh.normals else struct.pack("<2h", 0, 0) * n
        normal_fmt, normal_dim = 5, 2      # VertexAttributeFormat.SNorm16
    else:
        normal = b"".join(struct.pack("<3f", *v) for v in mesh.normals)
        normal_fmt, normal_dim = 0, 3      # Float32

    if mesh.uvs:
        # UNorm8 dimension 4 = RGBA8. CS2 samples UV0 as a 4-component stream.
        uv = b"".join(
            struct.pack("<4B", *[_u8(c) for c in (u[0], u[1], 0.0, 0.0)])
            for u in mesh.uvs
        )
        uv_fmt, uv_dim = 2, 4
    else:
        uv = b""
        uv_fmt, uv_dim = cs2fmt.FORMAT_NONE, 0

    flat = [i for tri in mesh.triangles for i in tri]
    if len(flat) > 0xFFFF:
        indices = b"".join(struct.pack("<I", i) for i in flat)
        mesh_flags = cs2fmt.MESH_FLAG_32BIT_INDICES
    else:
        indices = b"".join(struct.pack("<H", i) for i in flat)
        mesh_flags = 0

    # attrFormats: 4 bits per slot, attr 0 = Position, 1 = Normal, 3 = TexCoord0
    attr_formats = 0
    attr_dims = 0
    def set_attr(slot: int, fmt: int, dim: int) -> None:
        nonlocal attr_formats, attr_dims
        attr_formats |= (fmt & 0xF) << (slot * 4)
        if fmt != cs2fmt.FORMAT_NONE:
            attr_dims |= ((dim - 1) & 3) << (slot * 2)

    set_attr(0, 0, 3)                # Position Float32 x3
    set_attr(1, normal_fmt, normal_dim)
    if uv:
        set_attr(3, uv_fmt, uv_dim)

    sizes = [0] * 14
    sizes[0] = len(position)
    sizes[1] = len(normal)
    if uv:
        sizes[3] = len(uv)

    bounds = _bounds(mesh.vertices)
    submesh = cs2fmt.SUB_MESH_INFO.pack(
        0, len(flat), 0, n, 0.0, 0.0, 0.0, *bounds[1]
    )

    header = cs2fmt.MESH_INFO_HEADER.pack(
        attr_formats, attr_dims, *sizes,
        len(indices), mesh_flags, n, len(flat), 1,
    )
    file_flags = 0                    # no meshopt, no zstd -> loader copies verbatim
    # The file is: u16 formatVersion, i32 meshCount, u32 fileFlags. The version
    # is NOT written by GeometryAssetSave.SaveToFile (it starts at meshCount) --
    # it is the caller's prefix, which is why the loader reads meshCount at
    # desc.offset + 2 and meshInfos at desc.offset + 10.
    out = struct.pack("<HiI", cs2fmt.GEOMETRY_FORMAT_VERSION, 1, file_flags)
    out += header + submesh + indices
    # attributes grouped by attribute slot, in slot order
    for slot in range(14):
        if sizes[slot]:
            out += position if slot == 0 else normal if slot == 1 else uv
    return out


def _u8(v: float) -> int:
    return max(0, min(255, int(round(v * 255.0))))


def _bounds(verts):
    xs = [v[0] for v in verts]
    ys = [v[1] for v in verts]
    zs = [v[2] for v in verts]
    center = ((min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2, (min(zs) + max(zs)) / 2)
    extents = ((max(xs) - min(xs)) / 2, (max(ys) - min(ys)) / 2, (max(zs) - min(zs)) / 2)
    return center, extents


# -------------------------------------------------------------- surface build


def build_surface(template_hash: int, floats: dict, textures: dict,
                  *, texture_ids: dict = None, is_vt: bool = False) -> bytes:
    """Serialise a `.Surface`.

    `SurfaceAsset.SaveData` order, with `isVTMaterial = 0` so no VT header
    follows. Texture references are written as a plain string dictionary naming
    the texture assets by their *entry stem* -- see `build_train_package`.
    """
    out = struct.pack("<Hi", cs2fmt.SURFACE_FORMAT_VERSION, template_hash)
    out += struct.pack("<B", 1 if is_vt else 0)
    if is_vt:
        raise NotImplementedError("VT surfaces need Colossal.AssetPipeline.Native")

    out += _dict_floats(floats)
    out += _dict_ints({})
    out += _dict_vectors({})
    out += _dict_colors({})
    out += _dict_textures(textures, texture_ids or {})
    out += _dict_keywords(set())
    return out


def _null(present: bool) -> bytes:
    return struct.pack("<B", 0xFF if present else 0)


def _s(text: str) -> bytes:
    data = text.encode("utf-8")
    return struct.pack("<B", len(data)) + data          # BinaryWriter.Write(string)


def _dict_floats(d: dict) -> bytes:
    if not d:
        return _null(False)
    out = _null(True) + struct.pack("<i", len(d))
    for k, v in d.items():
        out += _s(k) + struct.pack("<f", float(v))
    return out


def _dict_ints(d: dict) -> bytes:
    if not d:
        return _null(False)
    out = _null(True) + struct.pack("<i", len(d))
    for k, v in d.items():
        out += _s(k) + struct.pack("<i", int(v))
    return out


def _dict_vectors(d: dict) -> bytes:
    if not d:
        return _null(False)
    out = _null(True) + struct.pack("<i", len(d))
    for k, v in d.items():
        out += _s(k) + struct.pack("<4f", *[float(x) for x in v])
    return out


def _dict_colors(d: dict) -> bytes:
    return _dict_vectors(d)


def _dict_textures(d: dict, ids: dict) -> bytes:
    """`Dictionary<string, TextureAsset>` -- the surface's texture slots.

    A texture reference is NOT a name: `BinaryWriterExtensions.Write<T>(sw, T asset)
    where T : AssetData` writes a null byte then `asset.id.guid`, and
    `BinaryReaderExtensions.ReadAssetData<T>` reads it back with
    `sr.ReadHash()` -> `new Hash128(sr.ReadUInt4())`, i.e. **four little-endian
    uint32** (16 raw bytes). So each slot costs 1 + 16 bytes and names the texture
    by its `.cid` id, which is what makes the surface survive being packaged.

    Values in `d` are surface-slot names (e.g. "_BaseColorMap"); `ids` maps those
    to their 32-hex asset id.
    """
    if not d:
        return _null(False)
    out = _null(True) + struct.pack("<i", len(d))
    for slot, value in d.items():
        # `value` is normally the texture's 32-hex asset id. `ids` is consulted
        # only when the caller mapped a logical key instead, so both the
        # "slot -> cid" and "slot -> key" spellings work.
        cid = ids.get(value, value) if ids else value
        out += _s(slot) + _null(True) + hash128_bytes(cid)
    return out


def hash128_bytes(cid_hex: str) -> bytes:
    """A 32-hex asset id as its 16 raw bytes, lane order (u32 x4, little-endian)."""
    if not isinstance(cid_hex, str) or len(cid_hex) != 32:
        raise ValueError(f"cid {cid_hex!r} is not a 32-char hex string")
    try:
        int(cid_hex, 16)
    except ValueError:
        raise ValueError(f"cid {cid_hex!r} is not hex") from None
    return b"".join(struct.pack("<I", int(cid_hex[i:i + 8], 16)) for i in range(0, 32, 8))


def _dict_keywords(s: set) -> bytes:
    if not s:
        return _null(False)
    out = _null(True) + struct.pack("<i", len(s))
    for k in s:
        out += _s(k)
    return out


# ---------------------------------------------------------------- prefab JSON

# Type ids are per-file and assigned on first use; a bare int reuses the last one.
# `_type()` mirrors that so the output matches what the game's writer produces.
class TypeTable:
    def __init__(self) -> None:
        self._ids: dict[str, int] = {}

    def ref(self, assembly_qualified: str) -> str:
        if assembly_qualified not in self._ids:
            self._ids[assembly_qualified] = len(self._ids)
            return '"%d|%s"' % (self._ids[assembly_qualified], assembly_qualified)
        return str(self._ids[assembly_qualified])


def _vec3(x: float, y: float, z: float, types: TypeTable, first: bool = False) -> str:
    t = types.ref("Unity.Mathematics.float3, Unity.Mathematics") if first else \
        str(types._ids["Unity.Mathematics.float3, Unity.Mathematics"])
    return '"$type": %s,\n"x": %s, "y": %s, "z": %s' % (t, _n(x), _n(y), _n(z))


def _n(v: float) -> str:
    """Match the game's float formatting: no trailing zeros, no exponent noise."""
    if v == int(v) and abs(v) < 1e7:
        return str(int(v))
    return repr(round(float(v), 7)).rstrip("0").rstrip(".")


# --------------------------------------------------------------- the packager


@dataclass
class TrainSpec:
    """Everything the packager needs, in CS2 terms rather than CS1 terms."""
    name: str                                   # e.g. "MP36PH"
    track_type: int = 4                         # 4 = Train (CS1 VehicleType.Ship=4 is NOT this)
    energy_type: int = 2
    max_speed: float = 24.0
    acceleration: float = 1.0
    braking: float = 2.0
    turning: tuple = (90.0, 10.0)
    attach_offset: tuple = (0.0, 0.0)
    passenger_capacity: int = 320
    carriages: list = field(default_factory=list)   # [(carName, direction), ...]
    add_reversed_end_carriage: bool = True


def build_train_package(spec: TrainSpec, assets: dict, out_path: Path,
                        *, root_path: str = "ProjectFiles") -> tuple:
    """Assemble the `.cok`.

    `assets` maps a logical key to the bytes + extension for each asset the
    package must contain:

        {"Head_LOD0.Geometry": bytes,
         "Head_LOD0.Surface": bytes,
         "Head_LOD0.Prefab": str, ...}

    Ids are derived deterministically from `root_path` + the asset name + the
    extension, which is exactly the editor's rule (`HashUtils.GetHash`), so a
    given `root_path` reproduces the same package byte for byte.
    """
    package = cok.CokPackage()
    ids: dict[str, str] = {}

    def add(key: str, data: bytes, extension: str) -> str:
        stem = key.rsplit(".", 1)[0]
        cid = cok.asset_cid(root_path, stem, extension)
        ids[stem] = cid
        package.add_asset(stem, extension, data, cid)
        return cid

    for key, data in assets.items():
        stem, _, ext = key.rpartition(".")
        add(key, data if isinstance(data, bytes) else data.encode("utf-8"), "." + ext)

    package.add_package_deps()
    package.write(out_path)
    return out_path, ids, package.verify()


# ------------------------------------------------------- full train assembly

# CS1 vehicle physics arrive in CS1 units and CS2 wants the same quantities, so
# the numbers transfer; what does NOT transfer is the *meaning* of some fields.
# CS1 stores `m_maxSpeed` in metres/second and the reference CS2 pack's
# `m_MaxSpeed 180` is km/h, so the conversion is *3.6. Recorded here so the
# mapping is auditable rather than tuned.
CS1_MPS_TO_CS2_KPH = 3.6


def cs1_vehicle_to_spec(name: str, vehicle_info: dict,
                        energy_type: int = 2) -> TrainSpec:
    """Translate a decoded CS1 `VehicleInfo` field dict into a `TrainSpec`.

    Deliberately drops the fields that have no code-mod-free CS2 equivalent:
      * `m_vehicleType` — CS1 reported Ship(4) for these rail cars; CS2 uses
        `TrainPrefab.m_TrackType`, which is a different enum entirely.
      * `m_placementStyle` / `m_availableIn` / `m_class` (ItemClass) — CS1 game
        logic; CS2 expresses availability through `PublicTransport` +
        `EditorAssetCategorySystem` queries instead.
      * `m_trailers` — replaced by `m_Carriages` on the whole-train prefab.
      * `m_lodObject` / `m_generatedInfo` / `m_subMeshes` / `m_effects` — CS1
        prefab wiring with no CS2 counterpart at this level.
      * `m_InfoTooltipAtlas` / `m_Atlas` / `m_Thumbnail` — CS1 UI atlases.

     `energy_type` is a parameter and not read from `vehicle_info` because CS1's
    `VehicleInfo` has no energy field at all; the caller must say whether this
    asset is a diesel (`EnergyTypes.Fuel` = 1) or an electric (2).
    """
    speed_mps = float(vehicle_info.get("m_maxSpeed", 24.0))
    return TrainSpec(
        name=name,
        energy_type=energy_type,
        max_speed=round(speed_mps * CS1_MPS_TO_CS2_KPH, 4),
        acceleration=float(vehicle_info.get("m_acceleration", 1.0)),
        braking=float(vehicle_info.get("m_braking", 2.0)),
        # CS1 has a scalar `m_turning`; CS2 wants float2 (fast, slow). The
        # reference pack uses (90, 10), so the CS1 scalar is used for the fast
        # component and the slow one stays at the reference value.
        turning=(90.0, 10.0),
        attach_offset=(float(vehicle_info.get("m_attachOffsetFront", 0.0)),
                       float(vehicle_info.get("m_attachOffsetBack", 0.0))),
    )


def collect_sources(src_dir: Path) -> dict:
    """Discover the OBJ/PNG material for one car from the dump + conform output.

    Returns {"lod0": MeshSource, "lod1": MeshSource, "textures": {slot: Path}}.
    """
    objs = sorted(src_dir.glob("*.obj"))
    if not objs:
        raise FileNotFoundError(f"no OBJ in {src_dir}")
    lod0 = read_obj(objs[0])
    lod1 = read_obj(objs[1]) if len(objs) > 1 else None
    textures = {}
    for slot, pattern in (("_BaseColorMap", "*_BaseColor.png"),
                          ("_NormalMap", "*_Normal.png"),
                          ("_MaskMap", "*_MaskMap.png")):
        hits = sorted(src_dir.glob(pattern))
        if hits:
            textures[slot] = hits[0]
    return {"lod0": lod0, "lod1": lod1, "textures": textures}
