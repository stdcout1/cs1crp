# 3. Value dispatch — what a declared type tells you, and what it does not

Expands `docs/HOW-TO-DUMP-CS1.md` §11. Every field block on the wire carries a
**declared type name** — `System.Single, mscorlib, Version=2.0.0.0, …` — and that
name is the only thing the stream says about the value. It is not enough. The
writer chose one of four encodings by *reflection* on the CLR type, and two of
those choices can only be recovered from a type table that is not in the file.
That table is `cs1types.json`, and this section is why it is not optional.

Every claim below is pinned by `tests/test_dump_doc_b.py`.

## 3.1 The decision the writer makes

One method decides, for every field, how many bytes follow:

```
decomp/ColossalManaged/ColossalFramework.Packaging/PackageSerializer.cs:228-251
    internal static void SerializeSingleObject(Package package, string name, Type type,
                                               object value, PackageWriter writer)
    {
        if (!hasCustomSerializer || !customSerializer(package, value, writer))
        {
            if (typeof(ScriptableObject).IsAssignableFrom(type))
            { writer.Write(package.AddAsset(name, (ScriptableObject)value, uniqueName: true)); }
            else if (typeof(GameObject).IsAssignableFrom(type))
            { writer.Write(package.AddAsset(name, (GameObject)value, uniqueName: true)); }
            else if (IsUnityType(type))
            { writer.WriteUnityType(value); }
            else
            {
                CODebugBase<InternalLogChannel>.Error(InternalLogChannel.Serialization,
                    "Unsupported type for serialization: [" + type.Name + "] " + name);
            }
        }
    }
```

Read the last branch carefully: there is **no else-write**. The field's
`(isNull, type, name)` header has already been written by the caller
(`AssetSerializer.SerializeHeader`, called from `PackageSerializer.Serialize` at
`:253-284`), so an unsupported type leaves a header with nothing behind it and
the stream simply continues at the next field's header. The game logs an error
and ships the file anyway. The four outcomes, in order:

1. **custom serializer** — `PackageHelper.CustomSerialize` owns the type and
   writes whatever it likes (`ModInfo` is `string + uint64`; see §6 of this
   directory);
2. **`ScriptableObject` / `GameObject` subclass** — the asset checksum string;
3. **`PackageSerializer.IsUnityType(type)`** — inline bytes via
   `PackageWriter.WriteUnityType`;
4. **anything else** — zero bytes.

`tools/typeindex.py:161-181` (`TypeIndex.classify`) mirrors that order, with one
correction in the middle: `IsUnityType` (`PackageSerializer.cs:172-178`) lists
`bool`, `byte`, `int`, `uint`, `long`, `ulong`, `float`, `string`, their arrays,
`DateTime`, `Package.Asset`, `GameObject`, `Texture2D`, and the Unity structs
(`Vector2/3/4`, `Color`, `Color32`, `Matrix4x4`, `Quaternion`) plus their array
forms. `tools/typeindex.py:36-49` is that list copied out, because those types
are mscorlib/UnityEngine TypeDefinitions that do not all appear in the index.

Two rows of the resulting table are counter-intuitive, and both are load-bearing:

| declared type | `classify()` | bytes | why |
|---|---|---|---|
| `UnityEngine.Texture2D` | `inline`, `UnityEngine.Texture2D` | a length-prefixed byte array | the index marks it `unityObject: true`, but it is **not** a `GameObject`, so branch 3 wins over the checksum path |
| `UnityEngine.GameObject` | `assetref` | 32 hex chars, length-prefixed | branch 2, checked before `IsUnityType` |
| `ColossalFramework.Packaging.Package+Asset` | `inline`, `AssetChecksum` | 32 hex chars, length-prefixed | `Write(Package.Asset)` writes `asset.checksum` (`PackageWriter.cs:178-186`); the wire shape is the same as `assetref`, the branch is not |

## 3.2 `System.Single` is a class in the index and four bytes on the wire

`System.Single` is a TypeDefinition, so the index records it as
`{"kind": "class", "unityObject": false, "serializable": false, "fields": []}` —
exactly like the genuine `[Serializable]` classes the reader *does* expand into a
field block. 7,697 of the 8,645 non-Unity classes in `cs1types.json` look like
that, because they are framework types with no serializable fields.

`TypeIndex.is_structural` (`tools/typeindex.py:120-137`) is what stops the reader
from treating `System.Single` as a field block:

```python
    if not entry or entry.get("kind") != "class":
        return False
    if entry.get("unityObject", False):
        return False
    # Anything the serializer writes through WriteUnityType (primitives,
    # strings, Unity structs, enums) is inline bytes, never a field block.
    # mscorlib structs such as System.Single are TypeDefinitions of kind
    # "class", so without this check they are read as a field count.
    return self.classify(type_name)[0] == NONE
```

The guard costs 17 entries: the 17 non-Unity class entries in the index whose
`classify` is *not* `none` (9 `System.*` primitives, 7 `UnityEngine.*` structs,
plus `ColossalFramework.Packaging.Package+Asset`) are the ones it rewrites from
"structural" to "inline". Removing
it is not a small error; see §3.5.

In the real package the value is four bytes. The `VehicleInfo` component of
`GO MP36 Classic 8-Car_Data` is a `4804`-byte `GameObject` body at file offset
`14921165` (`0xe3adcd`); its first float field starts at payload offset `1061`:

| rel | file | bytes | field |
|---|---|---|---|
| `1061` | `14922226` | `00` | `isNull` = false |
| `1062` | `14922227` | `5a` = 90 | type length |
| `1063` | `14922228` | 90 bytes | `System.Single, mscorlib, Version=2.0.0.0, Culture=neutral, PublicKeyToken=b77a5c561934e089` |
| `1153` | `14922318` | `0e` = 14 | name length |
| `1154` | `14922319` | 14 bytes | `m_acceleration` |
| `1168` | `14922333` | `00 00 80 3f` | the value: `1.0` as an IEEE-754 float32, little-endian |
| `1172` | `14922337` | `00` | next field's `isNull` |

107 bytes of header for 4 bytes of value. That ratio is not a quirk of this
field: of the 2,880 bytes of that same `CustomAssetMetaData` body, 2,309 (80.2%)
are field headers and 571 (19.8%) are values; in the `_Data` GameObject body it
is 3,539 of 4,804 (73.7%) headers, 1,265 (26.3%) values. There is no type table
here — the full 90-byte string is rewritten per field, 11 times inside that one
4,804-byte `_Data` payload (11 × 91 = 1,001 bytes, 20.8% of it) and 64 times
across the package. §4 is what a stream looks like that fixed this.

The value is little-endian because `PackageWriter` extends `BinaryWriter`
(`PackageWriter.cs:7`), so `Write(float)` is the .NET default. Reading these four
bytes as a `double` — the other plausible width — gives `2.68e+276`, which is
obvious garbage, but the reader never gets to guess: 4 vs 8 bytes is decided by
the type name, and `System.Double` is never written (it is not in `IsUnityType`).

## 3.3 An enum takes its underlying width

`WriteUnityType` handles enums before anything else
(`PackageWriter.cs:14-40`):

```csharp
    if (val.GetType().IsEnum)
    {
        Type underlyingType = Enum.GetUnderlyingType(val.GetType());
        if (underlyingType == typeof(int))      { Write((int)val);  return; }
        if (underlyingType == typeof(byte))     { Write((byte)val); return; }
        if (underlyingType == typeof(sbyte))    { Write((sbyte)val);return; }
        if (underlyingType == typeof(short))    { Write((short)val);return; }
        if (underlyingType == typeof(ushort))   { Write((ushort)val);return; }
        if (underlyingType == typeof(uint))     { Write((uint)val); return; }
        if (underlyingType == typeof(long))     { Write((long)val); return; }
        if (underlyingType != typeof(ulong))
        {
            throw new MissingMethodException("Dunno what to do with " + val.GetType().Name +
                "(Did you forget to add this type to WriteUnityType()?)");
        }
        Write((ulong)val);
    }
```

So an enum is 1, 2, 4 or 8 bytes, and the declared type name — which is the enum
name, e.g. `ItemClass+Level, Assembly-CSharp, …` — does not say which. The index
does: `cs1types.json` carries `enum.underlying` for all 1,371 enums —

| underlying | enums | width |
|---|---|---|
| `I32` | 1300 | 4 |
| `U8` | 31 | 1 |
| `U16` | 12 | 2 |
| `U64` | 11 | 8 |
| `U32` | 10 | 4 |
| `I64` | 4 | 8 |
| `I16` | 3 | 2 |

Every enum that actually occurs in this package is `I32`, so all of them are 4
bytes. `CustomAssetMetaData.type` at payload offset `1050` is the clean example
(the same field `HOW-TO-DUMP-CS1.md` §11 uses): `03 00 00 00` = 3 = `Vehicle`,
file offset `15407134`, and the next field's `isNull` is the very next byte at
`1054`. `ItemClass+Level` at `1630` is `ff ff ff ff` = `-1`, which has no name,
so the reader reports `value_-1`.

The `U8`/`U16` widths are index-only in this package — no field on the wire
carries them — but they are what the widths have to be, and one synthetic
payload is enough to prove the reader honours them (`HOW-TO-DUMP-CS1.md` §11's
`test_doc_value_dispatch_byte_widths_on_the_wire`: `DistrictPark+ParkType`
consumes 1 byte, `CitizenUnit+Flags` 2).

**What a wrong width costs.** Tell the index the truth is `U8` and decode the
main metadata asset:

```
CrpError: CustomAssetMetaData 'GO MP36 Classic 8-Car': decoded 2723 of 2880 bytes (157 unread)
```

Three bytes short per occurrence, and the exactness check catches it. Delete the
entry entirely and every occurrence loses four bytes:

```
CrpError: CustomAssetMetaData 'GO MP36 Classic 8-Car': decoded 2722 of 2880 bytes (158 unread)
```

Both are recoverable (§5: the reader backtracks to the 0-byte candidate), but
neither is *right*, and neither produces the value. A wrong width is not a
cosmetic problem: it is a silent shift of everything after it, caught only at the
end of the body.

## 3.4 An unknown `[Serializable]` class takes zero bytes

`IsSerializable(Type)` (`PackageSerializer.cs:180-192`) accepts arrays (by
element), anything `IsUnityType`, and otherwise `type.IsSerializable`. A class
that satisfies none of those is branch 4: header written, value absent, error
logged. On the wire that is two field headers back to back:

```
00 <type "NetInfo+MeshKey"> <name "key">   00 <type "System.Int32"> <name "n"> 07 00 00 00
└────────── header, no value ──────────┘   └──────── value follows ────────┘
```

The reader has no local way to tell that from an enum whose value is zero bytes
wide, or from a nested object whose body happens to start with `00`. Its only
option is to ask the index whether the declared type is one it should expand.
`NetInfo+MeshKey` is `{"kind": "class", "unityObject": false, "fields": [2
fields]}` and `classify` says `none`, so `read_value` returns
`{"__dropped__": "NetInfo+MeshKey"}` and consumes nothing (`tools/body.py:729-760`).

In the shipped 8-Car, **zero** fields are dropped: decoding all 56 assets produces
no `__dropped__` marker anywhere. The 0-byte case is exercised by hand-built
payloads only, which is why §5's backtracking exists rather than being
theoretical: the index says `NetInfo+MeshKey` *is* structural (it has real
serializable fields), so the structural candidate is offered first, reads the
next field's bytes as a field count, is rejected, and the cursor rewinds.

## 3.5 Why `cs1types.json` is mandatory, and exactly what breaks without it

Everything above is knowledge that is **not** recoverable from the payload. The
stream names the type; it never says whether that name means 4 bytes, 1 byte, a
checksum string, or nothing. With an empty index (`TypeIndex({"types": {}})`)
every enum and every class classifies as `none`, so the reader consumes 0 bytes
per enum and per non-Unity class and walks straight through the following
fields' bytes, reading types and names that are values.

Nothing throws at the point of the mistake. The field-count loop runs out of
declared fields, `read_fields` returns, and `decode_payload`
(`tools/body.py:901-916`) compares what was consumed against the payload size:

```
CrpError: CustomAssetMetaData 'GO MP36 Classic 8-Car': decoded 1835 of 2880 bytes (1045 unread)
```

On this package that rejects **8 of 56 assets** — and the set is diagnostic:

| asset | reported as | bytes |
|---|---|---|
| `GO MP36 Classic 8-Car` | `CustomAssetMetaData` | decoded 1835 of 2880 (1045 unread) |
| `…_trailer0` / `1` / `2` | `CustomAssetMetaData` | decoded 1533 of 2578 (1045 unread) |
| `GO MP36 Classic 8-Car_Data` | `UnityEngine.GameObject` | decoded 3408 of 4804 (1396 unread) |
| `TrailerGO MP36 Classic 8-Car0` | `UnityEngine.GameObject` | decoded 3093 of 549570 (546477 unread) |
| `TrailerGO MP36 Classic 8-Car1` | `UnityEngine.GameObject` | decoded 3093 of 550786 (547693 unread) |
| `TrailerGO MP36 Classic 8-Car2` | `UnityEngine.GameObject` | decoded 3093 of 548146 (545053 unread) |

The other 48 — 26 textures, 8 materials, 5 meshes, the `Locale` — carry only
inline fields and decode without the index at all. So the failure set is the set
of assets that contain at least one enum or expandable class, which is exactly
the set you would have to hand-decode.

The failure mode is asymmetric, which is the point worth remembering:

* **too little information** (empty or missing entry) is caught by the exactness
  check, late but reliably;
* **plausible-looking wrong information** is caught only if some guard happens to
  fire. That is what `_candidates` and §5's backtracking are for.

One more consequence, and it is the sharp edge. `is_structural`'s
`classify() == NONE` guard is what keeps `System.Single` out of the structural
path. Drop the guard — i.e. return True for every non-Unity class — and the
candidate list for `System.Single` becomes `[structural, inline, none]` and the
*first* candidate wins often enough to keep going. The package does not decode
with obvious garbage; it fails in 4 places, with the wrong error:

```
CrpError: read past end: want 1 bytes at 0x12c4, have 0
CrpError: read past end: want 1 bytes at 0x862c2, have 0
CrpError: read past end: want 1 bytes at 0x86782, have 0
CrpError: read past end: want 1 bytes at 0x85d32, have 0
```

Decoded 52 of 56, and the four failures are `read past end` — a `CrpError` from
`Cursor._take` (`tools/crp.py:101-106`) that `_read_field_list` does **not**
catch, so no rewind happens. A reader that trusted the index blindly would be
one bad entry away from exactly this.

## 3.6 What the index does not cover

`cs1types.json` is generated by `tools/typeindex` from the installed game
assemblies; it describes types, not serializers. Two things stay outside it:

* **custom layouts.** `PackageHelper.CustomSerialize` intercepts types before
  branch 1 even runs, so `ModInfo` is `string + uint64` no matter what the type
  says. `tools/body.py:378` `CUSTOM_LAYOUTS` is the hand-written companion table
  (47 rows). Missing row → §6.
* **build skew.** A `.crp` written by a different game build can have a field
  list or an enum width the local index does not match. That is what §5's
  backtracking and §6's repair procedure are for; the index is a strong prior,
  not an oracle.

## 3.7 Reproduce the dispatch table

```python
import sys; sys.path.insert(0, "tools")
import crp, body, typeindex

pkg = crp.CrpPackage.from_file(crp_path)
idx = typeindex.TypeIndex.load("cs1types.json")
a = pkg.by_name("GO MP36 Classic 8-Car_Data")
pay, base = pkg.payload(a), pkg.data_start + a.offset

# what the index decides for each declared type
for t in ("System.Single", "ItemClass+Level", "UnityEngine.GameObject",
          "UnityEngine.Texture2D", "NetInfo+MeshKey"):
    print(t, idx.classify(t), idx.is_structural(t))

# the bytes for the first System.Single field
assert pay[1061] == 0 and pay[1062] == 90
assert pay[1063:1153].decode().startswith("System.Single, mscorlib")
print(pay[1154:1168].decode(), pay[1168:1172].hex(" "))   # m_acceleration 00 00 80 3f
```

The declared-type frequency across the whole package (34 distinct types, 0
failures) is the empirical form of §3.1: 64 `System.Single`, 44 `System.Int32`,
32 `System.String`, 8 `SteamHelper+DLC_BitMask`, 36 `ModInfo`, … and every one of
them resolved to the branch the table predicts.
