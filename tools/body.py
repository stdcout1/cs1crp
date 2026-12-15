"""
Asset-body parser for CS1 `.crp` packages.

`crp.py` decodes the container and hands back opaque payloads. This module decodes
the payloads themselves. Every rule implemented here is transcribed from the
decompiled game assemblies; `CRP_FORMAT.md` is the prose version with the source
method name behind each rule.

Two things make a byte-exact parser possible at all
--------------------------------------------------
1. **The payload length is known.** The container index stores `size` and an MD5
   checksum per asset, so "did I consume exactly the bytes that belong to this
   asset" is a real oracle rather than a hope. A body either decodes completely or
   is reported undecodable with the offending field named.

2. **The dispatch order is deterministic.** `PackageSerializer.SerializeSingleObject`
   tries, in order: the custom serializer (`PackageHelper.CustomSerialize`, 47 game
   types with hand-written layouts), then `IsUnityType` (inline bytes), then
   `ScriptableObject`/`GameObject` subclasses (asset checksum), and finally writes
   *nothing at all* for anything else.

Why there is a type index
-------------------------
The stream carries a field's declared type name but not its byte width. An enum
occupies its underlying width; a plain `[Serializable]` class the serializer does
not know occupies zero bytes. Both are just `(isNull=false, typeName, fieldName)`,
so the stream alone cannot distinguish "4 bytes follow" from "nothing follows".
`cs1types.json`, built from the game's own assemblies by `tools/typeindex`, supplies
the distinction (enum width, Unity-type membership, and each class's field list).

Why there is still backtracking on top of that
--------------------------------------------
A `.crp` written by an older CS1 build can disagree with the installed assemblies.
This pack is a concrete case: `CustomAssetMetaData.mods` is recorded as
`ModInfo[]`, and `ModInfo` has since lost `[Serializable]` — so relative to the
installed assembly the field would be "dropped", yet the bytes plainly contain a
structural array. The resolver therefore tries each field's plausible
interpretations in priority order, rewinds on failure, and only accepts a branch
that parses to the exact end of the payload.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from crp import Cursor, CrpError
from typeindex import ARRAY, ASSET_REF, ENUM, INLINE, NONE, FieldSpec, TypeIndex

# ---------------------------------------------------------------------------
# inline layouts -- PackageWriter.WriteUnityType / PackageReader.ReadUnityType
# ---------------------------------------------------------------------------

SCALAR_READERS: dict[str, Callable[[Cursor], Any]] = {
    "System.Boolean": lambda c: c.bool(),
    "System.Byte": lambda c: c.u8(),
    "System.SByte": lambda c: c.unpack("<b"),
    "System.Int16": lambda c: c.i16(),
    "System.UInt16": lambda c: c.u16(),
    "System.Int32": lambda c: c.i32(),
    "System.UInt32": lambda c: c.u32(),
    "System.Int64": lambda c: c.i64(),
    "System.UInt64": lambda c: c.u64(),
    "System.Single": lambda c: c.f32(),
    "System.Double": lambda c: c.unpack("<d"),
    "System.String": lambda c: c.dotnet_string(),
    # DateTime is written ToString("O"): a round-trippable ISO-8601 string
    "System.DateTime": lambda c: c.dotnet_string(),
}

STRUCT_READERS: dict[str, Callable[[Cursor], Any]] = {
    "UnityEngine.Vector2": lambda c: (c.f32(), c.f32()),
    "UnityEngine.Vector3": lambda c: (c.f32(), c.f32(), c.f32()),
    "UnityEngine.Vector4": lambda c: (c.f32(), c.f32(), c.f32(), c.f32()),
    # quaternion is stored x, y, z, w
    "UnityEngine.Quaternion": lambda c: (c.f32(), c.f32(), c.f32(), c.f32()),
    # Color is 4 floats, Color32 is 4 bytes -- different widths, do not merge them
    "UnityEngine.Color": lambda c: (c.f32(), c.f32(), c.f32(), c.f32()),
    "UnityEngine.Color32": lambda c: (c.u8(), c.u8(), c.u8(), c.u8()),
    # 16 floats in Unity mat[i] column-major order
    "UnityEngine.Matrix4x4": lambda c: tuple(c.f32() for _ in range(16)),
    # boneIndex0, weight0, boneIndex1, weight1, boneIndex2, weight2, boneIndex3, weight3
    "UnityEngine.BoneWeight": lambda c: (
        c.i32(), c.f32(),
        c.i32(), c.f32(),
        c.i32(), c.f32(),
        c.i32(), c.f32(),
    ),
}

# inline element types for a `T[]` that is a Unity type (count-prefixed array)
ARRAY_ELEMENT_READERS: dict[str, Callable[[Cursor], Any]] = {
    "System.Boolean": lambda c: c.bool(),
    "System.Byte": lambda c: c.u8(),
    "System.Int32": lambda c: c.i32(),
    "System.Single": lambda c: c.f32(),
    "System.String": lambda c: c.dotnet_string(),
}

ENUM_READERS: dict[str, Callable[[Cursor], Any]] = {
    "U8": lambda c: c.u8(),
    "I8": lambda c: c.unpack("<b"),
    "I16": lambda c: c.i16(),
    "U16": lambda c: c.u16(),
    "I32": lambda c: c.i32(),
    "U32": lambda c: c.u32(),
    "I64": lambda c: c.i64(),
    "U64": lambda c: c.u64(),
}

# Package.Asset is written as a bare checksum string, no count, no anything else
ASSET_CHECKSUM_KEYS = {"AssetChecksum", "ColossalFramework.Packaging.Package+Asset"}

# PackageDeserializer.Deserialize dispatches on `type == typeof(Texture2D) || type ==
# typeof(Image)`. Note the second name spells the type that lives in
# ColossalFramework.Importers -- writing packs that carried a preview image record it
# as the bare "ColossalFramework.Importers.Image" rather than Unity's Texture2D, so the
# dispatch has to accept that spelling too or the body is walked as a field block.
TEXTURE_TYPES = frozenset({
    "UnityEngine.Texture2D",
    "UnityEngine.Image",
    "ColossalFramework.Importers.Image",
})


class Undecodable(CrpError):
    """This interpretation of the payload does not fit; backtrack and try another.

    Distinguished from CrpError so the resolver can tell "wrong branch, keep
    looking" (Undecodable) from "this asset cannot be decoded at all"
    (CrpError, raised only when every branch has been exhausted).
    """


# ---------------------------------------------------------------------------
# decoded model
# ---------------------------------------------------------------------------


@dataclass
class MeshPayload:
    vertices: list[tuple[float, float, float]]
    colors: list[tuple[float, float, float, float]]
    uv: list[tuple[float, float]]
    normals: list[tuple[float, float, float]]
    tangents: list[tuple[float, float, float, float]]
    bone_weights: list[tuple[float, ...]]
    bindposes: list[tuple[float, ...]]
    triangles: list[list[int]]

    @property
    def vertex_count(self) -> int:
        return len(self.vertices)

    @property
    def triangle_count(self) -> int:
        return sum(len(t) for t in self.triangles) // 3

    def bounds(self) -> tuple[tuple[float, float, float], tuple[float, float, float]]:
        if not self.vertices:
            return ((0.0, 0.0, 0.0), (0.0, 0.0, 0.0))
        xs = [v[0] for v in self.vertices]
        ys = [v[1] for v in self.vertices]
        zs = [v[2] for v in self.vertices]
        return ((min(xs), min(ys), min(zs)), (max(xs), max(ys), max(zs)))


@dataclass
class TexturePayload:
    """DeserializeTexture: bool linear, int32 anisoLevel (v>=6), byte[] encoded.

    The encoded payload is whatever Unity's `Image` decoded; in shipped packs that
    is DDS for assets superseding the old compressed storage, and PNG otherwise.
    """

    force_linear: bool
    aniso_level: int
    data: bytes

    @property
    def is_dds(self) -> bool:
        return self.data[:4] == b"DDS "

    @property
    def magic(self) -> str:
        if self.data[:4] == b"DDS ":
            return "dds"
        if self.data[:8] == b"\x89PNG\r\n\x1a\n":
            return "png"
        return "unknown"

    def dds_size(self) -> Optional[tuple[int, int]]:
        """(width, height) straight out of the DDS header, if this is a DDS."""
        if not self.is_dds or len(self.data) < 20:
            return None
        height = int.from_bytes(self.data[12:16], "little")
        width = int.from_bytes(self.data[16:20], "little")
        return width, height


@dataclass
class MaterialPayload:
    shader: str
    properties: list[dict[str, Any]]

    def texture_refs(self) -> dict[str, Optional[str]]:
        return {p["name"]: p["value"] for p in self.properties if p["kind"] == "texture"}

    def floats(self) -> dict[str, float]:
        return {p["name"]: p["value"] for p in self.properties if p["kind"] == "float"}

    def colors(self) -> dict[str, tuple[float, float, float, float]]:
        return {p["name"]: p["value"] for p in self.properties if p["kind"] == "color"}


@dataclass
class ObjectPayload:
    """A decoded body of a type that is not a mesh/material/texture.

    `kind` is the runtime type name from the header. For a GameObject, `data`
    holds tag/layer/activeSelf/components; for anything else it holds the field
    dict (or, for a recognised custom-serialized type, the positional values).
    """

    kind: str
    data: Any

    def find_component(self, kind: str) -> Optional["ObjectPayload"]:
        if self.kind != "GameObject":
            return None
        for comp in self.data.get("components", []):
            if comp.kind == kind:
                return comp
        return None

    def component(self, kind: str) -> dict[str, Any]:
        comp = self.find_component(kind)
        return comp.data if comp is not None else {}


@dataclass
class ParseTrace:
    """How an asset body was interpreted, for auditing a dump."""

    type_name: str
    size: int
    consumed: int = 0
    decisions: list[str] = field(default_factory=list)
    padding: int = 0   # trailing nulls from a v4/v5 power-of-two payload

    @property
    def exact(self) -> bool:
        return self.size == self.consumed


# ---------------------------------------------------------------------------
# headers
# ---------------------------------------------------------------------------


def bare_type(assembly_qualified: str) -> str:
    """'System.String, mscorlib, Version=...' -> 'System.String'."""
    return assembly_qualified.split(",")[0].strip()


def read_header(cur: Cursor, with_name: bool = True) -> Optional[tuple[str, str]]:
    """AssetSerializer.DeserializeHeader.

    Two write overloads exist and they differ only by whether a name follows:

        SerializeHeader(string name, object obj, writer)   -> 3 fields
            used for whole assets and for object/ScriptableObject/MonoBehaviour
            *fields*:   bool isNull, type, name
        SerializeHeader(object obj, writer)                -> 2 fields
            used for GameObject components: bool isNull, type

    Confusing them desynchronises the rest of the stream. The symptom of using the
    3-field form for a component is a GameObject whose `tag` is binary noise and
    whose component count is about 1.7 billion.
    """
    if cur.bool():
        return None
    type_name = bare_type(cur.dotnet_string())
    if with_name:
        return type_name, cur.dotnet_string()
    return type_name, ""


def _counted(cur: Cursor, reader: Callable[[Cursor], Any]) -> list[Any]:
    """int32 element count, then that many values. Used by every array."""
    n = cur.i32()
    if not 0 <= n <= 4_000_000:
        raise Undecodable(f"implausible array length {n}")
    return [reader(cur) for _ in range(n)]


# ---------------------------------------------------------------------------
# fixed-layout bodies: mesh, material, texture
# ---------------------------------------------------------------------------


def read_texture(cur: Cursor, version: int = 6) -> TexturePayload:
    """DeserializeTexture. The asset header already consumed the texture name."""
    force_linear = cur.bool()
    aniso = cur.i32() if version >= 6 else 1
    return TexturePayload(force_linear, aniso, cur.byte_array())


def read_material(cur: Cursor) -> MaterialPayload:
    """DeserializeMaterial: name (already read), shader, then tagged properties."""
    shader = cur.dotnet_string()
    count = cur.i32()
    if not 0 <= count <= 4096:
        raise Undecodable(f"implausible material property count {count}")
    props: list[dict[str, Any]] = []
    for _ in range(count):
        kind = cur.i32()
        name = cur.dotnet_string()
        if kind == 0:
            props.append({"kind": "color", "name": name,
                          "value": (cur.f32(), cur.f32(), cur.f32(), cur.f32())})
        elif kind == 1:
            props.append({"kind": "vector", "name": name,
                          "value": (cur.f32(), cur.f32(), cur.f32(), cur.f32())})
        elif kind == 2:
            props.append({"kind": "float", "name": name, "value": cur.f32()})
        elif kind == 3:
            # bool: true means "explicitly null texture", false means a reference
            if cur.bool():
                props.append({"kind": "texture", "name": name, "value": None})
            else:
                props.append({"kind": "texture", "name": name,
                              "value": cur.dotnet_string()})
        else:
            raise Undecodable(f"unknown material property kind {kind} for {name!r}")
    return MaterialPayload(shader, props)


def read_mesh(cur: Cursor) -> MeshPayload:
    """DeserializeMesh. Fixed order, no field names, count on every stream.

    `colors` is always present even when empty, which costs exactly 4 bytes.
    """
    vertices = _counted(cur, STRUCT_READERS["UnityEngine.Vector3"])
    colors = _counted(cur, STRUCT_READERS["UnityEngine.Color"])
    uv = _counted(cur, STRUCT_READERS["UnityEngine.Vector2"])
    normals = _counted(cur, STRUCT_READERS["UnityEngine.Vector3"])
    tangents = _counted(cur, STRUCT_READERS["UnityEngine.Vector4"])
    bone_weights = _counted(cur, STRUCT_READERS["UnityEngine.BoneWeight"])
    bindposes = _counted(cur, STRUCT_READERS["UnityEngine.Matrix4x4"])
    sub_count = cur.i32()
    if not 0 <= sub_count <= 1024:
        raise Undecodable(f"implausible submesh count {sub_count}")
    triangles = [_counted(cur, lambda c: c.i32()) for _ in range(sub_count)]
    return MeshPayload(vertices, colors, uv, normals, tangents,
                       bone_weights, bindposes, triangles)


# ---------------------------------------------------------------------------
# custom-serialized types -- PackageHelper.CustomDeserialize
# ---------------------------------------------------------------------------
#
# A row is the ordered byte sequence of one type's body. Tokens:
#
#   str            string
#   i32 u64 bool   fixed widths (also u8 for a byte)
#   vec2 vec3 vec4
#   csum           Package.Asset read as a checksum string
#   netlaneprops   recursive NetLaneProps
#   array:x        int32 count, then count x (token x); x may be a token name
#   colored:n      int32 count, then count x (vector of n floats)
#
# A value of the form ("gate", "version>=N", then_tokens, else_tokens) applies the
# version gate from the decompiled code. A None row means the type reads nothing
# (`AudioInfo` genuinely does `return null` without consuming a byte).

VersionGate = tuple[str, str, list[str], list[str]]

CUSTOM_LAYOUTS: dict[str, Any] = {
    # --- prefab / class references, one string each -------------------------
    "TransportInfo": ["str"],
    "ItemClass": ["str"],
    "NetInfo": ["str"],
    "BuildingInfo": ["str"],
    "PropInfo": ["str"],
    "CitizenInfo": ["str"],
    "VehicleInfo": ["str"],          # only reads when version >= 12
    "AudioInfo": None,               # returns null, consumes nothing

    # --- small data structs -------------------------------------------------
    "RaceEventAI.TierInfo": ["i32", "i32"],
    "CitizenColors.ColorSet": ["str", "array:color"],
    "PropInfo.Variation": ["str", "i32"],
    "TreeInfo.Variation": ["str", "i32"],
    "ModInfo": ["str", "u64"],
    "DisasterProperties.DisasterSettings": ["str", "i32"],
    "MessageInfo": ["str", "str", "str", "str"],
    "DepotAI.SpawnPoint": ["vec3", "vec3"],
    "BuildingAI.SpawnPoint": ["vec3", "vec3", "i32", "i32"],
    "PropInfo.ParkingSpace": ["vec3", "vec3", "vec3"],
    "PropInfo.SpecialPlace": ["i32", "vec3", "vec3"],
    "PropInfo.Effect": ["str", "vec3", "vec3"],
    "VehicleInfo.VehicleDoor": ["i32", "vec3"],

    # --- placement structs --------------------------------------------------
    "BuildingInfo.Prop": ["str", "str", "vec3", "f32", "i32", "bool"],
    "ParadeGroupInfo.Prop": ["str", "vec3", "f32"],
    "ParadeGroupInfo.Performer": ["str", "vec3", "f32", "str"],
    "ParadeGroupInfo.Vehicle": ["str", "vec3", "f32"],
    "BuildingInfo.SubInfo": ["str", "vec3", "f32", "bool"],

    # --- vehicle ------------------------------------------------------------
    "VehicleInfo.Effect": [
        "str", "i32", "i32", "i32", "i32",
        ("gate", "version>=10", ["i32", "i32"], []),
    ],
    "VehicleInfo.VehicleTrailer": ["str", "i32", "i32"],
    "VehicleInfo.MeshInfo": ["csum", "i32", "i32", "i32", "i32"],

    # --- building mesh ------------------------------------------------------
    "BuildingInfo.MeshInfo": [
        "csum", "i32", "i32",
        ("gate", "version>=9", ["i32"], []),
        "vec3", "f32",
    ],

    # --- road / path --------------------------------------------------------
    "BuildingInfo.PathInfo": [
        "str", "array:vec3", "array:vec3", "bool", "f32",
        ("gate", "version>=5", ["array:bool", "array:i32", "array:bool"], []),
        ("gate", "version>=11", ["bool", "bool"], []),
    ],

    # --- net ----------------------------------------------------------------
    "NetLaneProps": ["array:netlane_prop"],
    "NetLaneProps.Prop": [
        "i32", "i32", "i32", "i32", "i32", "i32", "i32",
        "str", "str",
        "vec3", "f32", "f32", "f32", "f32", "f32", "i32",
        ("gate", "version>=8", ["bool"], []),
        ("gate", "version>=9", ["i32", "i32", "i32", "i32"], []),
    ],
    "NetInfo.Lane": [
        "f32", "f32", "f32", "f32", "f32",
        "i32", "i32", "i32", "i32",
        "netlaneprops",
        "bool", "bool", "bool", "bool",
        ("gate", "version>=9", ["i32", "i32"], []),
    ],
    "NetInfo.Segment": [
        "csum", "csum", "csum", "csum",
        "i32", "i32", "i32", "i32",
        ("gate", "version>=11", ["i32", "i32", "i32", "i32"], []),
        "bool", "bool",
    ],
    "NetInfo.Node": [
        "csum", "csum", "csum", "csum",
        "i32", "i32", "i32", "bool", "bool",
        ("gate", "version>=9",
         ["i32", "i32", "array:str", "array:str", "bool", "u8", "u8", "u8", "u8"],
         []),
    ],

    # --- flags enums widened to int32 (custom serializer overrides the width) --
    "Building.Flags": ["i32"],
    "Building.Flags2": ["i32"],
    "Vehicle.Flags": ["i32"],
    "VehicleParked.Flags": ["i32"],
    "NetNode.Flags": ["i32"],
    "NetNode.Flags2": ["i32"],
    "VehicleInfo.VehicleCategoryPart1": ["i32"],
    "VehicleInfo.VehicleCategoryPart2": ["i32"],
    "SteamHelper.ModderPackBitMask": ["i32"],

    # --- atlas ---------------------------------------------------------------
    # PackageHelper.CustomSerialize(UITextureAtlas) writes the whole atlas, not a
    # checksum: name, PNG length + bytes, shader name, padding, then the sprite
    # regions as 4 floats each followed by the sprite name.
    "UITextureAtlas": ["str", "png_bytes", "str", "i32", "array:region_name"],

    # --- dictionary ---------------------------------------------------------
    "Dictionary<string, byte[]>": ["array:kv_bytes"],
}

# .NET nested types are written with '+' in an AssemblyQualifiedName
# ("VehicleInfo+VehicleDoor") but with '.' in the C# source the layouts were typed
# from. Every lookup must go through _layout() so the two spellings agree; a
# mismatch is silent for enums and fatal for structs, because a struct that is not
# matched here is read as a field block or dropped.
_NESTED = str.maketrans({"+": "."})


def layout_for(type_name: str) -> Any:
    """The custom layout for a type name, in either nesting spelling.

    Three spellings reach this function for the same type:
      * the C# source spelling the table is written in  ("VehicleInfo.VehicleDoor")
      * the AssemblyQualifiedName spelling             ("VehicleInfo+VehicleDoor")
      * the fully qualified spelling                   ("ColossalFramework.UI.UITextureAtlas")
    The last one matters for `PackageHelper.CustomSerialize`'s two entries that live
    outside the global namespace, `UITextureAtlas` in particular: without the suffix
    match an atlas field falls through to the reflection path, its sprite-list length
    is read as a field count, and the PNG behind it is walked as a string.
    """
    if type_name in CUSTOM_LAYOUTS:
        return CUSTOM_LAYOUTS[type_name]
    translated = type_name.translate(_NESTED)
    if translated in CUSTOM_LAYOUTS:
        return CUSTOM_LAYOUTS[translated]
    # fully qualified spelling: accept a unique suffix match only, so that an
    # unrelated type that merely ends in a shared short name can never match.
    matches = [
        layout for key, layout in (((k.translate(_NESTED), v) for k, v in CUSTOM_LAYOUTS.items()))
        if translated.endswith("." + key)
    ]
    if len(matches) == 1:
        return matches[0]
    return _MISSING


def has_layout(type_name: str) -> bool:
    return layout_for(type_name) is not _MISSING


_VERSION_RE = None


def _version_of(literal: str) -> int:
    # "version>=10" -> 10
    return int(literal.split(">=")[1])


def _read_custom(cur: Cursor, type_name: str, version: int,
                 index: TypeIndex) -> Any:
    """Read one custom-serialized body, or raise Undecodable if not handled."""
    layout = layout_for(type_name)
    if layout is _MISSING:
        raise Undecodable(f"no custom layout for {type_name!r}")
    if layout is None:
        return {"__custom__": type_name, "fields": {}}

    out: dict[str, Any] = {"__custom__": type_name}
    values: list[Any] = []
    _read_tokens(cur, layout, version, index, values, type_name)
    out["values"] = values
    return out


_MISSING = object()


def _read_tokens(cur: Cursor, tokens: list[Any], version: int, index: TypeIndex,
                 into: list[Any], owner: str) -> None:
    for token in tokens:
        if isinstance(token, tuple) and token and token[0] == "gate":
            _, literal, then_tokens, else_tokens = token
            branch = then_tokens if version >= _version_of(literal) else else_tokens
            _read_tokens(cur, branch, version, index, into, owner)
            continue
        into.append(_read_token(cur, token, version, index, owner))


def _read_token(cur: Cursor, token: str, version: int, index: TypeIndex,
                owner: str) -> Any:
    if token == "str":
        return cur.dotnet_string()
    if token == "csum":
        return {"__asset_ref__": cur.dotnet_string()}
    if token == "i32":
        return cur.i32()
    if token == "u64":
        return cur.u64()
    if token == "u8":
        return cur.u8()
    if token == "bool":
        return cur.bool()
    if token == "f32":
        return cur.f32()
    if token == "vec2":
        return STRUCT_READERS["UnityEngine.Vector2"](cur)
    if token == "vec3":
        return STRUCT_READERS["UnityEngine.Vector3"](cur)
    if token == "vec4":
        return STRUCT_READERS["UnityEngine.Vector4"](cur)
    if token == "netlaneprops":
        return _read_custom(cur, "NetLaneProps", version, index)
    if token.startswith("array:"):
        element = token.split(":", 1)[1]
        n = cur.i32()
        if not 0 <= n <= 1_000_000:
            raise Undecodable(f"{owner}: implausible array length {n}")
        return [_read_token(cur, element, version, index, owner) for _ in range(n)]
    if token == "png_bytes":
        # int32 length then the raw PNG. Bounded: a preview is a few hundred KB.
        n = cur.i32()
        if not 0 <= n <= 64 * 1024 * 1024:
            raise Undecodable(f"{owner}: implausible png length {n}")
        return {"__png__": cur.bytes(n)}
    if token == "region_name":
        return {
            "region": (cur.f32(), cur.f32(), cur.f32(), cur.f32()),
            "name": cur.dotnet_string(),
        }
    if token == "color":
        return STRUCT_READERS["UnityEngine.Color"](cur)
    if token == "kv_bytes":
        key = cur.dotnet_string()
        n = cur.i32()
        if not 0 <= n <= 64 * 1024 * 1024:
            raise Undecodable(f"{owner}: implausible byte length {n}")
        return (key, cur._take(n))
    if token == "netlane_prop":
        return _read_custom(cur, "NetLaneProps.Prop", version, index)
    raise Undecodable(f"{owner}: unknown layout token {token!r}")


# ---------------------------------------------------------------------------
# the reflection-driven reader
# ---------------------------------------------------------------------------


def read_fields(cur: Cursor, type_name: str, index: TypeIndex, version: int = 6,
                trace: Optional[ParseTrace] = None) -> dict[str, Any]:
    """A MonoBehaviour / ScriptableObject / object body.

    Format: int32 fieldCount, then per field
        (bool isNull, string typeName, string fieldName, value)
    with an `int32 count` inserted before the value when the type is an array.
    """
    count = cur.i32()
    if not 0 <= count <= 4096:
        raise Undecodable(f"{type_name}: implausible field count {count}")
    return _read_field_list(cur, type_name, 0, count, index, version, trace)


def _read_field_list(cur: Cursor, type_name: str, i: int, count: int,
                     index: TypeIndex, version: int,
                     trace: Optional[ParseTrace]) -> dict[str, Any]:
    if i == count:
        return {}

    start = cur.tell()
    # A null field writes ONLY the isNull bool: SerializeHeader returns before
    # writing the type or field name, so nothing else follows.
    if cur.bool():
        return _read_field_list(cur, type_name, i + 1, count, index, version, trace)

    declared = bare_type(cur.dotnet_string())
    field_name = cur.dotnet_string()

    last_error: Optional[Exception] = None
    for spec in _candidates(declared, field_name, index, version):
        cur.pos = start
        cur.bool()
        cur.dotnet_string()
        cur.dotnet_string()
        try:
            value = read_value(cur, spec, index, version)
            remainder = _read_field_list(cur, type_name, i + 1, count,
                                         index, version, trace)
            result: dict[str, Any] = dict(remainder)
            result[field_name] = value
            if trace is not None and spec.category != index.classify(declared)[0]:
                trace.decisions.append(
                    f"{type_name}.{field_name} ({declared}) via {spec.category}"
                )
            return result
        except Undecodable as exc:
            last_error = exc

    cur.pos = start
    raise Undecodable(
        f"{type_name}.{field_name} of type {declared!r} at 0x{start:x} matched no "
        f"interpretation; last error: {last_error}"
    )


def _candidates(declared: str, field_name: str, index: TypeIndex,
                version: int) -> list[FieldSpec]:
    """Interpretations to try for one field, most likely first.

    Priority follows PackageSerializer.SerializeSingleObject exactly:
        custom serializer  >  IsUnityType (inline)  >  structural  >  dropped
    """
    out: list[FieldSpec] = []

    # custom-serialized types get a hand-written layout and win outright
    if has_layout(declared):
        return [FieldSpec(field_name, declared, "custom", declared)]

    if declared.endswith("[]"):
        element_type = declared[:-2]
        if has_layout(element_type):
            return [FieldSpec(
                field_name, declared, ARRAY, element_type,
                FieldSpec("[]", element_type, "custom", element_type),
            )]
        structural = FieldSpec(
            field_name, declared, ARRAY, element_type,
            FieldSpec("[]", element_type, *index.classify(element_type)),
        )
        # if the index knows this class and it is not a Unity type, it is written
        # structurally (a [Serializable] class); try that before "dropped".
        # Enums are excluded: they are an integer, never a field block, and
        # treating one as structural reads the enum value as a field count.
        if index.is_structural(element_type):
            out.append(FieldSpec(
                field_name, declared, ARRAY, element_type,
                FieldSpec("[]", element_type, "structural", element_type),
            ))
        out.append(structural)
        out.append(FieldSpec(field_name, declared, NONE, element_type))
        return out

    category, detail = index.classify(declared)

    # a class the index knows, which is not a Unity object: written structurally.
    # Enums must not take this path -- see the array branch above.
    if index.is_structural(declared):
        out.append(FieldSpec(field_name, declared, "structural", declared))

    out.append(FieldSpec(field_name, declared, category, detail))

    # last resort: the serializer wrote nothing for this field
    if category == INLINE or category == ASSET_REF or category == ENUM:
        out.append(FieldSpec(field_name, declared, NONE, detail))
    return out


def read_value(cur: Cursor, spec: FieldSpec, index: TypeIndex,
               version: int = 6) -> Any:
    """Read one field value using its resolved category."""
    if spec.category == "custom":
        return _read_custom(cur, spec.type_name, version, index)

    if spec.category == ARRAY:
        n = cur.i32()
        if not 0 <= n <= 1_000_000:
            raise Undecodable(f"{spec.name}: implausible array length {n}")
        element = spec.element
        if element is None:
            raise Undecodable(f"{spec.name}: array without an element type")
        return [read_value(cur, element, index, version) for _ in range(n)]

    if spec.category == ENUM:
        reader = ENUM_READERS.get(spec.detail)
        if reader is None:
            raise Undecodable(f"{spec.name}: no reader for enum width {spec.detail}")
        raw = reader(cur)
        return {"__enum__": spec.type_name, "value": raw,
                "name": index.enum_name(spec.type_name, raw)}

    if spec.category == ASSET_REF:
        return {"__asset_ref__": cur.dotnet_string()}

    if spec.category == "structural":
        return {"__struct__": spec.type_name,
                "fields": read_fields(cur, spec.type_name, index, version)}

    if spec.category == NONE:
        return {"__dropped__": spec.type_name}

    if spec.category == INLINE:
        return _read_inline(cur, spec.detail or spec.type_name, version, index)

    raise Undecodable(f"{spec.name}: unknown category {spec.category!r}")


def _read_inline(cur: Cursor, type_name: str, version: int, index: TypeIndex) -> Any:
    if type_name in ASSET_CHECKSUM_KEYS:
        return {"__asset_ref__": cur.dotnet_string()}
    if type_name in TEXTURE_TYPES:
        return read_texture(cur, version)
    if type_name == "UnityEngine.GameObject":
        return {"__asset_ref__": cur.dotnet_string()}
    if type_name in SCALAR_READERS:
        return SCALAR_READERS[type_name](cur)
    if type_name in STRUCT_READERS:
        return STRUCT_READERS[type_name](cur)
    if type_name.endswith("[]"):
        element = type_name[:-2]
        if element in ARRAY_ELEMENT_READERS:
            return _counted(cur, ARRAY_ELEMENT_READERS[element])
        if element in STRUCT_READERS:
            return _counted(cur, STRUCT_READERS[element])
    raise Undecodable(f"no inline layout for {type_name!r} at 0x{cur.tell():x}")


# ---------------------------------------------------------------------------
# GameObjects and components
# ---------------------------------------------------------------------------


def read_component(cur: Cursor, type_name: str, index: TypeIndex,
                   version: int = 6) -> ObjectPayload:
    """One component body, with its header already consumed."""
    if type_name == "UnityEngine.Transform":
        return ObjectPayload("Transform", {
            "localPosition": STRUCT_READERS["UnityEngine.Vector3"](cur),
            "localRotation": STRUCT_READERS["UnityEngine.Quaternion"](cur),
            "localScale": STRUCT_READERS["UnityEngine.Vector3"](cur),
        })
    if type_name == "UnityEngine.MeshFilter":
        return ObjectPayload("MeshFilter", {"mesh": cur.dotnet_string()})
    if type_name == "UnityEngine.MeshRenderer":
        n = cur.i32()
        if not 0 <= n <= 4096:
            raise Undecodable(f"implausible MeshRenderer material count {n}")
        return ObjectPayload("MeshRenderer",
                             {"materials": [cur.dotnet_string() for _ in range(n)]})
    if type_name == "UnityEngine.SkinnedMeshRenderer":
        n = cur.i32()
        if not 0 <= n <= 4096:
            raise Undecodable(f"implausible SkinnedMeshRenderer material count {n}")
        materials = [cur.dotnet_string() for _ in range(n)]
        return ObjectPayload("SkinnedMeshRenderer",
                             {"materials": materials, "mesh": cur.dotnet_string()})
    if type_name == "UnityEngine.Animator":
        return ObjectPayload("Animator", {
            "applyRootMotion": cur.bool(),
            "updateMode": cur.i32(),
            "cullingMode": cur.i32(),
        })
    # Any other component is a MonoBehaviour: a reflective field block.
    #
    # The custom serializer does NOT apply here, even for types it handles. Compare
    # the two writer paths in PackageSerializer:
    #   Serialize(package, MonoBehaviour)  -> field loop, no custom check   (components)
    #   Serialize(package, object)         -> customSerializer first       (fields)
    # So a VehicleInfo as a component on a GameObject carries its full 32-field
    # block, while a VehicleInfo *field* of another object is a single name string.
    return ObjectPayload(type_name, read_fields(cur, type_name, index, version))


def read_game_object(cur: Cursor, index: TypeIndex, version: int = 6) -> ObjectPayload:
    """DeserializeGameObject: name (already read), tag, layer, active, components."""
    tag = cur.dotnet_string()
    layer = cur.i32()
    active = cur.bool()
    count = cur.i32()
    if not 0 <= count <= 1024:
        raise Undecodable(f"implausible component count {count}")
    components: list[ObjectPayload] = []
    for _ in range(count):
        header = read_header(cur, with_name=False)
        if header is None:
            continue
        components.append(read_component(cur, header[0], index, version))
    return ObjectPayload("GameObject", {
        "tag": tag, "layer": layer, "activeSelf": active, "components": components,
    })


# ---------------------------------------------------------------------------
# entry points
# ---------------------------------------------------------------------------


def parse_body(type_name: str, cur: Cursor, index: TypeIndex,
               version: int = 6) -> Any:
    """Dispatch on the runtime type name from the asset header.

    Ordering mirrors PackageDeserializer.Deserialize: GameObject, Mesh, Material,
    Texture, then ScriptableObject/object.

    The asset `name` is NOT part of any body here. On disk a top-level asset is
    written as SerializeHeader(name, obj) (isNull, type, name) and read back by
    DeserializeHeader(out type) (isNull, type) followed by a body whose first
    field is the name; both walk the same bytes. The caller's read_header() has
    already consumed the name, so the bodies below must start at their first
    real field.
    """
    if type_name == "UnityEngine.GameObject":
        return read_game_object(cur, index, version)
    if type_name == "UnityEngine.Mesh":
        return read_mesh(cur)
    if type_name == "UnityEngine.Material":
        return read_material(cur)
    if type_name in TEXTURE_TYPES:
        return read_texture(cur, version)
    if has_layout(type_name):
        return ObjectPayload(type_name, _read_custom(cur, type_name, version, index))
    # ScriptableObject / plain object: the field block, name already consumed by
    # the caller's header read.
    return ObjectPayload(type_name, read_fields(cur, type_name, index, version))


@dataclass
class DecodedAsset:
    """A decoded asset body plus the proof that it decoded exactly."""

    header_type: str
    header_name: str
    body: Any
    trace: ParseTrace

    @property
    def exact(self) -> bool:
        return self.trace.exact


def decode_payload(payload: bytes, index: TypeIndex, version: int = 6) -> DecodedAsset:
    """Decode one asset payload, requiring exact byte consumption."""
    cur = Cursor(payload)
    header = read_header(cur)
    if header is None:
        raise CrpError("asset payload is null")
    header_type, header_name = header
    trace = ParseTrace(header_type, len(payload))
    body = parse_body(header_type, cur, index, version)
    trace.consumed = cur.tell()
    if trace.consumed != trace.size:
        # .crp container v4 and v5 pad every payload up to the next power of two with
        # nulls; v6 and v7 do not. Measured across the workshop packs: toronto t1 is v5
        # and 25 of its 39 assets are power-of-two sized with the failure count
        # identical (25), mci d4 go and ddgo are v4 with 9 of 17, while the v6 MP36 pack
        # has 0 of 56 and the two v7 packs 1 of 30 and 0 of 17.
        #
        # So the tolerance is a property of the CONTAINER VERSION, and only that. A v6
        # or v7 payload with an unread tail still fails exactly as before, byte for byte,
        # which keeps the documented diagnostics and the tests that pin them honest:
        # padding is never inferred from bytes alone.
        tail = payload[trace.consumed:]
        if version >= 6 or tail.strip(b"\x00"):
            raise CrpError(
                f"{header_type} {header_name!r}: decoded {trace.consumed} of "
                f"{trace.size} bytes ({trace.size - trace.consumed} unread)"
            )
        trace.padding = len(tail)
        trace.consumed = trace.size
    return DecodedAsset(header_type, header_name, body, trace)
