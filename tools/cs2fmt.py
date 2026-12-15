"""
Cities: Skylines II binary asset formats, decoded from the shipping assemblies.

Everything here is reverse-engineered from `Colossal.IO.AssetDatabase.dll`
(the type that owns each format is named on every reader/writer below); this
module just re-implements the on-disk bytes in Python so a `.cok` can be built
without launching the game.

Formats covered
---------------
`.Geometry`  <- GeometryAsset / GeometryAssetSave:
    u16  formatVersion (=1)
    i32  meshCount
    u32  fileFlags
             bit 0      compressedMeshOpt   (meshoptimizer/GLTF buffer codec)
             bit 1      compressedZstd       (zstd around each block)
             bits 8..19 shapeCount           (0 for a vehicle)
             bits 20..23 shape format        (0 = none, 1 = pos12|nor9 fixed)
    MeshInfoHeader[meshCount]       88 bytes each
    SubMeshInfo[sum(subMeshCount)]  48 bytes each
    index bytes, per mesh, `indexDataSize` each
    attribute bytes, grouped BY ATTRIBUTE (all meshes for attr 0, then attr 1, ...)
    shape bytes, if shapeCount > 0

    Crucially, a reader that sees neither compression bit set consumes the
    payload as-is (GeometryAsset.DecompressIndexData / DecompressAttributeData
    only transform when the flags are present), so an uncompressed file is a
    legal file. That is what lets this module write meshes without vendoring
    zstd AND meshoptimizer.

`.Surface`   <- SurfaceAsset:
    u16  formatVersion (=1)
    i32  materialTemplateHash
    u8   isVTMaterial                 (0 for a plain non-virtual-textured surface)
    u8   hasFloats,   i32 count, (string, f32)*
    u8   hasInts,     i32 count, (string, i32)*
    u8   hasVectors,  i32 count, (string, f32*4)*
    u8   hasColors,   i32 count, (string, f32*4)*
    u8   hasTextures, i32 count, (string, AssetData<TextureAsset>)*
    u8   hasKeywords, i32 count, (string)*

`.Texture`   <- TextureAsset:
    u16 formatVersion (=5)
    u16 width, u16 height, u16 depth
    u8  mipCount, u8 format, u8 dimension, u8 filterMode, u8 wrapMode, u8 aniso
    then the raw native texture blob (mip chain), unmodified.

The `has*` prefix byte is `BinaryWriterExtensions.WriteNull`: 0 means null,
0xFF means "present, count follows".

The `.cid` sidecar next to every asset is the 32-character lowercase hex form of
that asset's `Hash128` id, written by `ZipPackageWriter` from
`Encoding.UTF8.GetBytes(guid.ToString())`.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field
from typing import Optional

# ---------------------------------------------------------------- constants

GEOMETRY_FORMAT_VERSION = 1
SURFACE_FORMAT_VERSION = 1
TEXTURE_FORMAT_VERSION = 5

# GeometryAsset.MeshInfoHeader is 88 bytes. Its `attrDataSizes` is a C# `fixed
# int[14]` placed inline, so the struct is one flat block with no padding.
MESH_INFO_HEADER = struct.Struct("<QI14iIiiii")
assert MESH_INFO_HEADER.size == 88, MESH_INFO_HEADER.size

# SubMeshInfo = 4 ints + UnityEngine.Bounds. Unity's Bounds serializes as only
# center + extents on the native side, but the managed struct here is
# (indexStart, indexCount, firstVertex, vertexCount, Bounds) with Bounds being
# 6 floats, which is 40 bytes when packed without the C# alignment padding.
# Measured: 40 bytes, confirmed by the four files parsing with zero trailing
# bytes at the end of their attribute blocks.
SUB_MESH_INFO = struct.Struct("<iiii6f")
assert SUB_MESH_INFO.size == 40, SUB_MESH_INFO.size

FILE_FLAG_MESHOPT = 1
FILE_FLAG_ZSTD = 2
FILE_FLAG_SHAPE_COUNT_MASK = 0xFFF
FILE_FLAG_SHAPE_COUNT_SHIFT = 8
FILE_FLAG_SHAPE_FORMAT_MASK = 0xF00000

# GeometryAsset.MeshInfoHeader.meshFlags
MESH_FLAG_32BIT_INDICES = 1

# The 14 vertex attribute slots, in the order the file groups them.
# `GeometryAsset.Attribute` bit mask names (verified against the class constants).
ATTRIBUTES = (
    "Position",      # 0
    "Normal",        # 1
    "Tangent",       # 2
    "TexCoord0",     # 3
    "TexCoord1",     # 4
    "TexCoord2",     # 5
    "TexCoord3",     # 6
    "TexCoord4",     # 7
    "TexCoord5",     # 8
    "TexCoord6",     # 9
    "TexCoord7",     # 10
    "BlendWeight",   # 11
    "BlendIndices",  # 12
    "Color",         # 13
)

# VertexAttributeFormat as Unity defines it; GeometryAsset encodes this value
# into 4 bits of MeshInfoHeader.attrFormats per attribute.
VERTEX_FORMATS = {
    0: ("Float32", 4),
    1: ("Float16", 2),
    2: ("UNorm8", 1),
    3: ("SNorm8", 1),
    4: ("UNorm16", 2),
    5: ("SNorm16", 2),
    6: ("UInt8", 1),
    7: ("SInt8", 1),
    8: ("UInt16", 2),
    9: ("SInt16", 2),
    10: ("UInt32", 4),
    11: ("SInt32", 4),
}
FORMAT_NONE = 15   # attrFormats nibble == 15 means "attribute absent"


# ------------------------------------------------------------------ geometry


@dataclass
class GeometryMesh:
    """One mesh inside a `.Geometry` file (CS2 speaks of meshes, not submeshes)."""
    attr_formats: int
    attr_dims: int
    attr_data_sizes: list[int]
    index_data_size: int
    mesh_flags: int
    vertex_count: int
    index_count: int
    sub_mesh_count: int

    def format_of(self, attr_index: int) -> int:
        """4 bits per attribute, low nibble first. 15 means the slot is empty."""
        return (self.attr_formats >> (attr_index * 4)) & 0xF

    def dimension_of(self, attr_index: int) -> int:
        """2 bits per attribute, storing (dimension - 1)."""
        if self.format_of(attr_index) == FORMAT_NONE:
            return 0
        return ((self.attr_dims >> (attr_index * 2)) & 3) + 1

    @property
    def uses_32bit_indices(self) -> bool:
        return bool(self.mesh_flags & MESH_FLAG_32BIT_INDICES)


@dataclass
class GeometryFile:
    mesh_count: int
    file_flags: int
    meshes: list[GeometryMesh]
    submeshes: list[tuple[int, int, int, int, tuple[float, ...]]]
    indices: list[bytes]
    attributes: dict[str, list[bytes]]
    shapes: bytes
    # bookkeeping, so a round-trip can be checked byte for byte
    layout: dict = field(default_factory=dict)

    @property
    def shape_count(self) -> int:
        return (self.file_flags >> FILE_FLAG_SHAPE_COUNT_SHIFT) & FILE_FLAG_SHAPE_COUNT_MASK

    @property
    def is_compressed(self) -> bool:
        return bool(self.file_flags & (FILE_FLAG_MESHOPT | FILE_FLAG_ZSTD))


def parse_geometry(data: bytes) -> GeometryFile:
    """Read a `.Geometry` blob. Raises ValueError if it is compressed.

    Compressed payloads are refused on purpose rather than half-supported: a
    silently mis-decoded mesh is much worse than an explicit refusal, and every
    `.cok` this project writes is uncompressed anyway.
    """
    if len(data) < 10:
        raise ValueError(f"geometry too short: {len(data)} bytes")
    version, mesh_count, file_flags = struct.unpack_from("<HiI", data, 0)
    if version != GEOMETRY_FORMAT_VERSION:
        raise ValueError(f"unexpected geometry version {version}")
    shape_count = (file_flags >> FILE_FLAG_SHAPE_COUNT_SHIFT) & FILE_FLAG_SHAPE_COUNT_MASK
    if file_flags & FILE_FLAG_MESHOPT:
        raise ValueError("geometry uses meshoptimizer compression; not supported")
    if file_flags & FILE_FLAG_ZSTD:
        raise ValueError("geometry uses zstd compression; not supported")

    off = 10
    meshes = []
    for _ in range(mesh_count):
        (attr_formats, attr_dims, *rest) = MESH_INFO_HEADER.unpack_from(data, off)
        attr_sizes = rest[:14]
        index_data_size, mesh_flags, vertex_count, index_count, sub_mesh_count = rest[14:]
        meshes.append(GeometryMesh(attr_formats, attr_dims, list(attr_sizes),
                                   index_data_size, mesh_flags, vertex_count,
                                   index_count, sub_mesh_count))
        off += MESH_INFO_HEADER.size

    total_sub = sum(m.sub_mesh_count for m in meshes)
    submeshes = []
    for _ in range(total_sub):
        fields = SUB_MESH_INFO.unpack_from(data, off)
        submeshes.append(fields)
        off += SUB_MESH_INFO.size

    offsets = {"header": 10, "submeshes": off, "indices": off, "attributes": {}, "shapes": 0}
    indices = []
    for m in meshes:
        indices.append(data[off:off + m.index_data_size])
        off += m.index_data_size
    offsets["attributes_start"] = off

    attributes: dict[str, list[bytes]] = {}
    for k, name in enumerate(ATTRIBUTES):
        per_mesh = []
        for m in meshes:
            size = m.attr_data_sizes[k]
            per_mesh.append(data[off:off + size])
            off += size
        if any(per_mesh):
            attributes[name] = per_mesh
        offsets["attributes"][name] = off

    shapes = b""
    if shape_count:
        # sizes table (i32 per mesh), then extents (24 bytes per mesh), then data
        sizes_off = off
        shape_sizes = list(struct.unpack_from(f"<{mesh_count}i", data, off))
        off += mesh_count * 4
        off += mesh_count * 24
        shapes = data[off:off + sum(shape_sizes)]
        off += sum(shape_sizes)
        offsets["shape_sizes_at"] = sizes_off

    offsets["total"] = off
    offsets["trailing"] = len(data) - off
    return GeometryFile(mesh_count, file_flags, meshes, submeshes, indices,
                        attributes, shapes, offsets)
