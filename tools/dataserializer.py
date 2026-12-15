"""
Reader for ColossalFramework.IO.DataSerializer streams, as used inside `.crp`
`Locale` and `LocaleOverride` assets.

Why this is a separate module from `crp.py`
-------------------------------------------
A `Locale` asset is the one payload in a `.crp` that is NOT written by
`PackageSerializer`. `Package.AddAsset(string, Locale, ...)`
(decomp: ColossalManaged/ColossalFramework.Packaging/Package.cs:776-781) does:

    DataSerializer.Serialize(memoryStream, DataSerializer.Mode.Memory, 3u, locale)

and `Package.Instantiate` (same file, 955-960) reads it back with
`DataSerializer.Deserialize<Locale>(stream, Mode.Memory)`. So the bytes are a
big-endian, variable-length "shared string / object table" stream, and reading them
with the CRAP reflection reader desynchronises immediately (the observed symptom is
`implausible field count -2130772477`, which is the ASCII of "NG…" read as an int32).

Every rule here is transcribed from
  decomp/ColossalManaged/ColossalFramework.IO/DataSerializer.cs
  decomp/ColossalManaged/ColossalFramework.Globalization/Locale.cs

Stream layout
-------------
    uint16  hi                  \  Deserialize: if hi <= 6 and lo <= 322 the pair is
    uint16  lo                  /  (altVersion, version); else version = hi<<16|lo
    object  root                ReadObject<T>: 0xFF null | 0xFE + shared type |
                                /  0x00-0xFD + 2-byte index into the object table
    ...     one body per entry of the object table, in creation order

All integers are BIG endian (`WriteUInt32` writes the high byte first), which is the
opposite of every other field in a `.crp`; see `BeCursor`.
"""

from __future__ import annotations

from typing import Any, Optional

from crp import CrpError

# Locale.Key and Locale are the only IDataContainer types a crp Locale asset holds.
LOCALE_TYPES = {
    "ColossalFramework.Globalization.Locale",
    "ColossalFramework.Globalization.Locale+Key",
}


class DataSerializerError(CrpError):
    pass


class BeCursor:
    """Big-endian cursor over a bytes object, with DataSerializer's primitives."""

    def __init__(self, buf: bytes, pos: int = 0):
        self.buf = buf
        self.pos = pos

    # ---- raw ----------------------------------------------------------

    def tell(self) -> int:
        return self.pos

    def remaining(self) -> int:
        return len(self.buf) - self.pos

    def u8(self) -> int:
        if self.pos >= len(self.buf):
            raise DataSerializerError(
                f"read past end at 0x{self.pos:x} of 0x{len(self.buf):x}")
        value = self.buf[self.pos]
        self.pos += 1
        return value

    def u16(self) -> int:
        return (self.u8() << 8) | self.u8()

    def u24(self) -> int:
        return (self.u8() << 16) | (self.u8() << 8) | self.u8()

    def u32(self) -> int:
        return (self.u8() << 24) | (self.u8() << 16) | (self.u8() << 8) | self.u8()

    def i32(self) -> int:
        value = self.u32()
        return value - (1 << 32) if value & 0x80000000 else value

    def bool(self) -> bool:
        # WriteBool is WriteUInt8(0/1); ReadBool is `ReadUInt8() != 0`.
        return self.u8() != 0

    # ---- strings ------------------------------------------------------

    def unique_string(self) -> Optional[str]:
        """ReadUniqueString: 24-bit length|0x800000 flag, delta-coded chars.

        Flag set  -> 8-bit deltas, so every char is < U+0100.
        Flag clear-> 16-bit deltas.
        Both start from the previous char seeded at U+0080, which is why the
        encoder subtracts and the decoder adds.
        """
        n = self.u24()
        if n == 0xFF:
            return None
        seed = 0x80
        if n & 0x800000:
            n &= ~0x800000 & 0xFFFFFFFF
            chars = []
            for _ in range(n):
                seed = (seed + self.u8()) & 0xFF
                chars.append(chr(seed))
            return "".join(chars)
        n &= 0xFFFFFF
        chars = []
        for _ in range(n):
            seed = (seed + self.u16()) & 0xFFFF
            chars.append(chr(seed))
        return "".join(chars)

    def shared_string(self, table: list[str]) -> Optional[str]:
        """ReadSharedString: 0xFF null | 0xFE + unique string | 2-byte table index."""
        marker = self.u8()
        if marker == 0xFF:
            return None
        if marker == 0xFE:
            value = self.unique_string()
            table.append(value)
            return value
        index = (marker << 8) | self.u8()
        if index >= len(table):
            raise DataSerializerError(
                f"shared string index {index} out of range (table has {len(table)})")
        return table[index]

    # ---- objects ------------------------------------------------------

    def object_ref(self, objects: list[Any], types: list[str],
                    table: list[str]) -> Any:
        """ReadObject: 0xFF null | 0xFE new (shared type) | 2-byte index."""
        marker = self.u8()
        if marker == 0xFF:
            return None
        if marker == 0xFE:
            type_name = self.shared_type(types, table)
            obj = {"__type__": type_name, "__body__": {}}
            objects.append(obj)
            return obj
        index = (marker << 8) | self.u8()
        if index >= len(objects):
            raise DataSerializerError(
                f"object index {index} out of range (table has {len(objects)})")
        return objects[index]

    def shared_type(self, types: list[str], table: list[str]) -> str:
        marker = self.u8()
        if marker == 0xFF:
            raise DataSerializerError("null shared type inside a non-null object")
        if marker == 0xFE:
            name = self.unique_string() or ""
            types.append(name)
            return name
        index = (marker << 8) | self.u8()
        if index >= len(types):
            raise DataSerializerError(f"shared type index {index} out of range")
        return types[index]


class DataSerializerStream:
    """Decodes a whole DataSerializer stream, mirroring Deserialize<T>.

    The object table is filled while the root object is read; each new object is
    handed back to this class once by the caller loop (`while i < objectList`), so
    an object's body may create further objects that are serialized after it.
    """

    def __init__(self, payload: bytes):
        self.cur = BeCursor(payload)
        self.size = len(payload)
        self.version = 0
        self.alt_version = 0
        self.strings: list[str] = []
        self.types: list[str] = []
        self.objects: list[Any] = []

    # ---- entry point --------------------------------------------------

    def decode(self) -> dict[str, Any]:
        hi = self.cur.u16()
        lo = self.cur.u16()
        combined = (hi << 16) | lo
        if lo <= 322 and hi <= 6:
            # the writer's 4-byte WriteUInt32(version) reads back as two uint16s;
            # the first is the "alternate version" slot
            self.alt_version, self.version = hi, lo
        elif hi & 0x8000:
            self.alt_version = self.cur.u32()
            self.version = combined & 0x7FFFFFFF
        else:
            self.alt_version = 0
            self.version = combined

        root = self.cur.object_ref(self.objects, self.types, self.strings)
        self._drain()
        return {
            "version": self.version,
            "altVersion": self.alt_version,
            "root": root,
            "objects": self.objects,
            "types": self.types,
            "strings": self.strings,
            "consumed": self.cur.tell(),
            "size": self.size,
        }

    def _drain(self) -> None:
        i = 0
        while i < len(self.objects):
            self._read_body(self.objects[i])
            i += 1

    # ---- bodies -------------------------------------------------------

    def _read_body(self, obj: dict[str, Any]) -> None:
        bare = obj["__type__"].split(",")[0].strip()
        if bare == "ColossalFramework.Globalization.Locale":
            obj["__body__"] = self._locale(obj["__type__"])
            return
        if bare == "ColossalFramework.Globalization.Locale+Key":
            obj["__body__"] = self._locale_key()
            return
        raise DataSerializerError(f"no body reader for IDataContainer {bare!r}")

    def _locale_key(self) -> dict[str, Any]:
        """Locale.Key.Deserialize: sharedString, int32 index, sharedString."""
        return {
            "identifier": self.cur.shared_string(self.strings),
            "index": self.cur.i32(),
            "key": self.cur.shared_string(self.strings),
        }

    def _locale(self, type_name: str) -> dict[str, Any]:
        """Locale.Deserialize, transcribed version branch by version branch."""
        body: dict[str, Any] = {}
        if self.version < 1:
            return body
        body["nativeName"] = self.cur.unique_string()
        body["englishName"] = self.cur.unique_string()
        body["steamAppID"] = self.cur.u32() if self.version >= 2 else 0

        # `(s.mode & DataSerializer.Mode.Header) == 0` -- a Locale asset is written
        # with Mode.Memory, so the dictionaries are always present.
        count = self.cur.i32()
        if not 0 <= count <= 1_000_000:
            raise DataSerializerError(f"implausible count dictionary size {count}")
        counts: list[dict[str, Any]] = []
        for _ in range(count):
            # Locale.Key is a plain struct: `Key key = default(Key); key.Deserialize(s)`
            # reads it in place, NOT through ReadObject. Reading it as an object
            # reference consumes a dictionary value as an object marker instead.
            counts.append({"key": self._locale_key(), "value": self.cur.i32()})

        count = self.cur.i32()
        if not 0 <= count <= 1_000_000:
            raise DataSerializerError(f"implausible string dictionary size {count}")
        strings: list[dict[str, Any]] = []
        for _ in range(count):
            strings.append({"key": self._locale_key(), "value": self.cur.unique_string()})

        body["count"] = counts
        body["strings"] = strings
        body["appendOverride"] = True if self.version < 3 else self.cur.bool()
        return body


def decode_locale(payload: bytes, version: int = 6) -> dict[str, Any]:
    """Decode one Locale/LocaleOverride asset payload, requiring exact consumption.

    `version` is the .crp container version, and it is the only thing that licensing
    trailing nulls depends on: v4/v5 pad every payload up to the next power of two and
    v6/v7 do not (see `body.decode_payload`, which applies the same rule to the
    reflection stream). Measured Locale tails: toronto t1 40 nulls, mci d4 go 36, ddgo
    46 -- all pure padding on v4/v5 packs.
    """
    stream = DataSerializerStream(payload)
    result = stream.decode()
    if result["consumed"] != result["size"]:
        tail = payload[result["consumed"]:]
        if version >= 6 or tail.strip(b"\x00"):
            raise DataSerializerError(
                f"Locale decoded {result['consumed']} of {result['size']} bytes "
                f"({result['size'] - result['consumed']} unread)")
        result["padding"] = len(tail)
        result["consumed"] = result["size"]
    return result
