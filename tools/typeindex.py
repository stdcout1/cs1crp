"""
Type resolution for .crp bodies, driven by `cs1types.json`.

The .crp body stream is reflection-driven and records only a *type name* per
field. Two different things can follow that name and they are indistinguishable
from the bytes alone:

  * an enum        -> its underlying width (PackageWriter.WriteUnityType)
  * a Unity type   -> a known fixed layout
  * an object type -> an Asset checksum string
  * a [Serializable] data class the serializer refuses
                   -> NOTHING, and CS1 logs "Unsupported type for serialization"

`cs1types.json` is produced by tools/typeindex (see its Program.cs header for the
exact PackageSerializer rules it mirrors). This module turns that index into the
per-field decisions the body reader needs.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from typing import Optional

# Field value categories, matching PackageSerializer.SerializeSingleObject.
INLINE = "inline"        # written by PackageWriter.WriteUnityType
ASSET_REF = "assetref"   # written as an Asset checksum string
ENUM = "enum"            # written as the enum's underlying integer
NONE = "none"            # nothing on disk; the serializer refused this type
ARRAY = "array"          # int32 length, then N elements of the element category

# PackageSerializer.IsUnityType -> PackageWriter.WriteUnityType, i.e. written inline.
# Copied from the decompiled IsUnityType() so resolve never depends on types that
# happen to exist in the index (primitives and their arrays are not TypeDefinitions).
INLINE_UNITY_TYPES = {
    "System.Boolean", "System.Byte", "System.Int32", "System.UInt32",
    "System.Int64", "System.UInt64", "System.Single", "System.String",
    "System.Boolean[]", "System.Byte[]", "System.Int32[]", "System.Single[]",
    "System.String[]",
    "System.DateTime",
    "UnityEngine.Vector2", "UnityEngine.Vector3", "UnityEngine.Vector4",
    "UnityEngine.Color", "UnityEngine.Color32", "UnityEngine.Matrix4x4",
    "UnityEngine.Quaternion",
    "UnityEngine.Vector2[]", "UnityEngine.Vector3[]", "UnityEngine.Vector4[]",
    "UnityEngine.Color[]", "UnityEngine.Matrix4x4[]", "UnityEngine.Quaternion[]",
    "UnityEngine.Texture2D",
}

DEFAULT_INDEX_PATHS = [
    os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "cs1types.json"),
]


class TypeIndexError(Exception):
    pass


@dataclass(frozen=True)
class FieldSpec:
    name: str
    type_name: str
    category: str          # inline | assetref | enum | none | array
    detail: str            # element type for arrays, underlying width for enums
    element: Optional["FieldSpec"] = None


class TypeIndex:
    """The CS1 type metadata needed to parse reflection-driven bodies."""

    def __init__(self, data: dict):
        self.raw = data
        self.types: dict[str, dict] = data.get("types", {})

    # ---- loading -------------------------------------------------------

    @classmethod
    def load(cls, path: Optional[str] = None) -> "TypeIndex":
        candidates = [path] if path else []
        for candidate in candidates + DEFAULT_INDEX_PATHS:
            if candidate and os.path.exists(candidate):
                with open(candidate, "r", encoding="utf-8") as fh:
                    return cls(json.load(fh))
        raise TypeIndexError(
            "cs1types.json not found; build it with tools/typeindex, e.g.\n"
            '  dotnet run --project tools/typeindex -- '
            '"<Cities_Skylines>/Cities_Data/Managed" cs1types.json'
        )

    # ---- queries -------------------------------------------------------

    def is_known(self, type_name: str) -> bool:
        return type_name in self.types

    def describe(self, type_name: str) -> Optional[dict]:
        return self.types.get(type_name)

    def is_enum(self, type_name: str) -> bool:
        entry = self.types.get(type_name)
        return bool(entry and entry.get("kind") == "enum")

    def enum_width(self, type_name: str) -> str:
        entry = self.types.get(type_name) or {}
        return (entry.get("enum") or {}).get("underlying", "I32")

    def enum_values(self, type_name: str) -> list[str]:
        entry = self.types.get(type_name) or {}
        return list((entry.get("enum") or {}).get("values") or [])

    def enum_name(self, type_name: str, value: int) -> str:
        values = self.enum_values(type_name)
        if 0 <= value < len(values):
            return values[value]
        return f"value_{value}"

    def is_unity_object(self, type_name: str) -> bool:
        entry = self.types.get(type_name)
        return bool(entry and entry.get("unityObject"))

    def is_structural(self, type_name: str) -> bool:
        """True when the writer emits an int32 field count and field blocks.

        That happens for a [Serializable] class the serializer accepts, and never
        for an enum (an enum is one integer) or a Unity object (written as an
        Asset checksum). Getting this wrong is silent: an enum read as a field
        block consumes its value as a count and desynchronises the stream.
        """
        entry = self.types.get(type_name)
        if not entry or entry.get("kind") != "class":
            return False
        if entry.get("unityObject", False):
            return False
        # Anything the serializer writes through WriteUnityType (primitives,
        # strings, Unity structs, enums) is inline bytes, never a field block.
        # mscorlib structs such as System.Single are TypeDefinitions of kind
        # "class", so without this check they are read as a field count.
        return self.classify(type_name)[0] == NONE

    def fields(self, type_name: str) -> list[FieldSpec]:
        """The serializable field list, in the order the writer emitted it."""
        entry = self.types.get(type_name)
        if not entry:
            return []
        out: list[FieldSpec] = []
        for f in entry.get("fields") or []:
            category = f.get("value") or NONE
            element_type = f.get("detail") or ""
            if category.startswith("array:"):
                inner = category.split(":", 1)[1]
                element = FieldSpec(
                    name="[]",
                    type_name=element_type,
                    category=inner,
                    detail=element_type,
                )
                out.append(FieldSpec(f["name"], f["type"], ARRAY, element_type, element))
            else:
                out.append(FieldSpec(f["name"], f["type"], category, element_type))
        return out

    def classify(self, type_name: str) -> tuple[str, str]:
        """(category, detail) for a bare type name, mirroring SerializeSingleObject.

        Order matters and follows the decompiled code:
          enum                    -> underlying width
          IsUnityType(type)       -> inline bytes
          ScriptableObject/GameObject subclass -> Asset checksum string
          anything else           -> nothing at all
        """
        if self.is_enum(type_name):
            return ENUM, self.enum_width(type_name)
        if type_name in INLINE_UNITY_TYPES:
            return INLINE, type_name
        if type_name == "ColossalFramework.Packaging.Package+Asset":
            return INLINE, "AssetChecksum"
        if type_name == "UnityEngine.GameObject":
            return ASSET_REF, type_name
        entry = self.types.get(type_name)
        if entry and entry.get("unityObject"):
            return ASSET_REF, type_name
        return NONE, type_name

    def stats(self) -> str:
        kinds: dict[str, int] = {}
        for entry in self.types.values():
            kinds[entry.get("kind", "?")] = kinds.get(entry.get("kind", "?"), 0) + 1
        generated = self.raw.get("generatedUtc", "?")
        return (
            f"{len(self.types)} types "
            f"({', '.join(f'{v} {k}' for k, v in sorted(kinds.items()))}) "
            f"generated {generated}"
        )
