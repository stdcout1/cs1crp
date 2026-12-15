# 4. The two serializers — reflection stream versus `DataSerializer`

Expands `docs/HOW-TO-DUMP-CS1.md` §12. A `.crp` holds two completely different
binary formats, and the only thing that tells them apart is the asset's `type`
integer. They disagree on byte order, framing, and how a type name reaches the
reader. Getting one for the other produces a specific, memorable number:
`-2130772477`.

Every claim below is pinned by `tests/test_dump_doc_b.py`.

## 4.1 The two, side by side

|  | reflection stream (`tools/body.py`) | `DataSerializer` (`tools/dataserializer.py`) |
|---|---|---|
| writes | meshes, materials, textures, GameObjects, prefab metadata | `AssetType.Locale` (80) and `LocaleOverride` (81) |
| byte order | **little-endian** (`PackageWriter : BinaryWriter`) | **big-endian** (`WriteUInt32` writes high byte first) |
| framing | `(isNull, type, name)` header, then a body of per-field `(isNull, type, name)` headers | a 4-byte version word, then a shared string / shared type / object table |
| types | spelled out in full at every field, resolved with `Type.GetType` | spelled out **once**, then referenced by index |
| string encoding | 7-bit byte length + UTF-8 | 24-bit length + delta-coded chars; repeats by index |
| writer | `PackageSerializer` / `AssetSerializer` | `DataSerializer.Serialize(stream, Mode.Memory, 3u, locale)` |
| selected by | the asset's `type` integer — never by sniffing bytes | |

The routing is four lines in `tools/decode.py:37-50`:

```python
LOCALE_ASSET_TYPES = {80, 81}

def decode_asset(package, entry, index):
    payload = package.payload(entry)
    if entry.type in LOCALE_ASSET_TYPES:
        return dataserializer.decode_locale(payload)
    return decode_payload(payload, index, package.version)
```

It mirrors `Package.Instantiate` (`decomp/.../Package.cs:946-963`), which sends
`type >= UnityTypeStart && <= UnityTypeEnd` (i.e. `Object` = 1) or `>= User` (100)
through `PackageDeserializer`, and `Locale`/`LocaleOverride` through
`DataSerializer.Deserialize<Locale>`. There is no magic number to sniff: the
first four bytes of a reflection payload are `isNull, typeLen, type[0], type[1]`
and the first four of a locale are `00 00 00 03`. Both are legal starts for the
other format, so the type integer is the only honest discriminator.

`AssetType` (`Package.cs:50-62`) fixes the numbers: `Object = 1`,
`Material = 2`, `Texture = 3`, `StaticMesh = 4`, `Text = 50`, `Assembly = 51`,
`Data = 52`, `Package = 53`, **`Locale = 80`, `LocaleOverride = 81`**,
`User = 100`. This package has exactly one asset of type 80 and none of type 81.

## 4.2 The reflection stream, in one line of accounting

`PackageSerializer.Serialize` (`PackageSerializer.cs:253-284`) writes the field
count, then for each serializable field a full header and a value:

```
int32  fieldCount
per field:
    bool    isNull           1 byte; if 1, nothing else follows
    string  type             AssemblyQualifiedName -- 1..n bytes of prefix + name
    string  name
    [int32 arrayLength]      only when the declared type is T[]
    value                    as SerializeSingleObject decided (§3)
```

Two costs follow, and both are measurable on real bytes. The type name is
repeated in full for every single field, and it is the *assembly-qualified* name:

```
System.Single, mscorlib, Version=2.0.0.0, Culture=neutral, PublicKeyToken=b77a5c561934e089
└ 90 chars, 1 + 90 = 91 bytes on the wire, per occurrence ┘
```

That exact string occurs **64 times** in the 8-Car. The names are not the longest
part either — `VehicleInfo+VehicleTrailer[], Assembly-CSharp, Version=0.0.0.0,
Culture=neutral, PublicKeyToken=null` is 101 bytes, written once per field that
declares it.

Against the payload sizes:

| asset | payload | field headers | values |
|---|---|---|---|
| `GO MP36 Classic 8-Car` (`CustomAssetMetaData`) | 2,880 | 2,309 (80.2%) | 571 (19.8%) |
| `GO MP36 Classic 8-Car_Data` (`UnityEngine.GameObject`) | 4,804 | 3,539 (73.7%) | 1,265 (26.3%) |

Header bytes here are `isNull + typeLen + type + nameLen + name` summed over
every non-null field block, including nested ones. Three quarters of the file is
the sender re-stating the schema. That is the design `DataSerializer` exists to
avoid: its shared tables are the same idea as a .NET `BinaryFormatter` string
table, and they buy back most of that overhead.

## 4.3 `DataSerializer`, in one table

`DataSerializer` is Colossal's own container serializer
(`decomp/ColossalManaged/ColossalFramework.IO/DataSerializer.cs`). It is
big-endian throughout — `WriteUInt16` (`:181-193`), `WriteUInt32` (`:241-252`),
`WriteLong64` (`:254`), all shifting the high byte out first — because it was
designed for cross-platform save games, not for a Windows-only asset packer.

The stream, as `Locale.Serialize` (`Locale.cs:385-403`) plus
`DataSerializer.Serialize` (`:916-925`) produce it:

```
uint32  version                    contract. 3 for Locale
object  root                       0xFF null | 0xFE + new type | 2-byte object index
...                                 then one body per object, in creation order
```

A string is `WriteUniqueString` (`:380-451`): a 24-bit length whose top bit
selects 8-bit or 16-bit character deltas, then the deltas, seeded at `U+0080`.
A repeated string goes through `WriteSharedString` (`:453-473`): `0xFF` for null,
`0xFE` + a unique string for a first occurrence (appended to a table), a
big-endian `uint16` index for a repeat. A type name is `WriteSharedType`
(`:495-515`), the same shape over `AssemblyQualifiedName`. An object reference is
`WriteObject` (`:552-573`): `0xFF`, `0xFE` + shared type, or a 2-byte index.

The result is that nothing is spelled twice. The payload of
`GO MP36 Classic 8-Car_Locale` is 221 bytes at file offset `15408964`:

```
rel 0    00 00 00 03        version 3
rel 4    fe                 root: new object
rel 5    fe                 its type: new shared type
rel 6    80 00 6e <110 →    unique string, 8-bit deltas
         ColossalFramework.Globalization.Locale, ColossalManaged, Version=0.3.0.0, Culture=neutral, PublicKeyToken=null
rel 119  80 00 03 bf 00 00  nativeName   "???"
rel 125  80 00 05 a8 27 10 10 ba  englishName "(O_o)"
rel 133  00 00 00 00        steamAppID 0
rel 137  00 00 00 00        localizedStringsCount: 0 entries
rel 141  00 00 00 01        localizedStrings: 1 entry
rel 145  fe 80 00 0d …      key.identifier  "VEHICLE_TITLE"   (new shared string)
rel 162  00 00 00 00        key.index 0
rel 166  fe 80 00 1a …      key.key         "GO MP36 Classic 8-Car_Data" (new shared)
rel 196  80 00 15 …         value           "GO MP36 Classic 8-Car"
rel 220  01                 appendOverride true
```

The decisive measurement: **none of those strings appears literally in the
payload.** `payload.count(b"ColossalFramework.Globalization.Locale")` is 0,
`b"VEHICLE_TITLE"` is 0, `b"GO MP36 Classic 8-Car_Data"` is 0, `b"Locale,"` is 0.
Every byte of every string is a delta against the previous character
(`ord('C') - 0x80 = 195 = 0xc3`, the first delta byte at rel 9). Grepping a
`DataSerializer` payload for a name you know is in it returns nothing. Grepping a
reflection payload for the same name works; that is the practical difference.

`Locale.Deserialize` (`Locale.cs:405-445`) is the reader that
`tools/dataserializer.py` transcribes, including its version gates:
`if (s.version < 1) return;` (nothing at all before version 1),
`steamAppID` only from version 2, `appendOverride` defaults to `true` below
version 3 and is read from the stream at 3+. This payload is version 3, so all
three branches are exercised.

## 4.4 Reading the version word — the one place the two formats touch

`DataSerializer.Deserialize<T>` (`:942-978`) does not read a `uint32` despite
`Serialize` having written one. It reads two `uint16`s and then decides:

```csharp
    uint num  = dataSerializer.ReadUInt16();      // hi
    uint num2 = dataSerializer.ReadUInt16();      // lo
    uint num3 = (num << 16) | num2;
    if (num2 <= 322 && num <= 6)
    {   m_altVersion = num;  m_version = num2;  }
    else if ((num & 0x8000) != 0)
    {   m_altVersion = ReadUInt32();  m_version = num3 & 0x7FFFFFFF;  }
    else
    {   m_altVersion = 0;  m_version = num3;  }
```

On `00 00 00 03` that is `hi = 0`, `lo = 3`, which satisfies the first branch:
version 3, altVersion 0. The legacy second branch is why the reader is not simply
"big-endian uint32" — a stream from an older build can carry a separate
`altVersion` word, and any port must implement all three branches or mis-read
old saves.

`tools/dataserializer.py:187-212` implements exactly this, and `decode_locale`
(`:275`) adds one requirement the game does not need: it refuses a payload it did
not consume exactly. Truncate the 221-byte locale by 1, 2 or 5 bytes and it says
so instead of returning a half-filled object:

```
DataSerializerError: read past end at 0xdc of 0xdc
DataSerializerError: read past end at 0xdb of 0xdb
DataSerializerError: read past end at 0xd8 of 0xd8
```

## 4.5 The failure, worked end to end

This is the diagnostic the whole section exists to explain. Call the *reflection*
reader on the *locale* payload — which is what happens if a tool routes by
sniffing, or by "it's a payload, so use `body.py`":

```
>>> body.decode_payload(locale_payload, index, 6)
Undecodable: ': implausible field count -2130772477'
```

Twenty-two bytes of that message are one number, and it is fully determined by
seven bytes of the file. Byte by byte, in the reflection reader's own grammar
(`body.read_header` → `body.read_fields`, `tools/body.py:265`, `:621-632`):

```
payload+0   00                    isNull = false            (1 byte)
payload+1   00                    type length = 0 -> ""     (1 byte)
payload+2   00                    name length = 0 -> ""     (1 byte)
payload+3   03 fe fe 80           int32 field count, LE = 0x80fefe03
                                  = -2130772477
```

The bytes were not "wrong"; they were the big-endian version word `00 00 00 03`
being consumed as `isNull = 00`, then `type = ""`, then `name = ""`, leaving the
`03` to be the low byte of a little-endian count whose other three bytes are the
`fe fe 80` object markers that follow:

```
bytes on disk   00 00 00 | 03 fe fe 80 …
reflection      └ 3-byte header ┘└ count ┘
DataSerializer  └ version word ┘└ root marker ┘
```

`read_fields` rejects counts outside `0..4096` (`tools/body.py:630-631`):

```python
    count = cur.i32()
    if not 0 <= count <= 4096:
        raise Undecodable(f"{type_name}: implausible field count {count}")
```

and `type_name` is `""` because the empty type string above was passed through
`bare_type`. **That empty type name is itself the tell.** In a real reflection
payload the type is never empty — `AssetSerializer.SerializeHeader`
(`AssetSerializer.cs:8-19`) writes `obj.GetType().AssemblyQualifiedName`, which
is at minimum `System.Int32, mscorlib, …`. So
`Undecodable: ': implausible field count N'` — note the leading colon and the
blank type — can only mean "the header was not a header", and the number is
whatever came next.

The value `-2130772477` is therefore not random, not text, and not a
corruption. It is `0x80fefe03`, and `0xFE` is `DataSerializer`'s "new object /
new shared string" marker. Seeing it means: a `DataSerializer` payload was fed
to the reflection reader. Fix the routing, not the bytes.

Two more facts about the number, because both are commonly mis-stated:

* It is **little-endian** `int32` at payload offset 3. `struct.unpack_from(">i",
  payload, 0)` gives `3` — the version, correctly read — and
  `struct.unpack_from("<i", payload, 3)` gives `-2130772477`.
* `tools/dataserializer.py`'s module docstring (`:17`) explains the same number
  as `"NG…"` read as an `int32`. That is the form this symptom takes on a
  Locale asset whose header bytes differ (a different first object); on *this*
  file the four bytes are `03 fe fe 80`, not `NG…`. The diagnostic and the
  parse are the same; the illustrative ASCII is not, so trust the computed value.

## 4.6 The reverse direction, and why it is also a check

Feeding the locale reader a reflection payload is the mirror image. The first
asset in the package is the Bombardier mesh, whose payload begins
`00 54 55 6e 69 74 79 45` = `\x00 T U n i t y E` (type length 0x54 = 84, then
`UnityEngine.Mesh, …`). `DataSerializer` takes the first four bytes as
`hi = 0x0054 = 84`, `lo = 0x556e = 21870`; `lo > 322`, `hi & 0x8000 == 0`, so
`version = (84 << 16) | 21870`, and the next byte `0x69` is read as the high byte
of a 2-byte object index:

```
>>> dataserializer.decode_locale(mesh_payload)
DataSerializerError: object index 26996 out of range (table has 0)
```

`26996 = 0x6974` = `"it"` from `Unity`. Both directions are self-announcing, and
both are immediate — within the first few bytes — which is the useful part: you
do not have to wait for an end-of-payload check to know you have the wrong
reader.

## 4.7 Why there are two at all

The reflection stream is written by `PackageSerializer`, which serializes **live
Unity object graphs** — `Mesh`, `Texture2D`, `Material`, `GameObject` with its
components. Those types already exist and carry their own serialization
opinions, and the writer's job is to reproduce them faithfully, redundantly, and
fast. Nobody outside CS1 reads those bytes.

`DataSerializer` is written for **data that must survive a version boundary** —
localization, save games — by a team that needed stable, compact, version-tagged
records. Hence the explicit `version` word, the shared tables, and big-endian:
all three are save-game-format choices. `Locale` was simply stored as an asset in
the package instead of a save.

The consequence for a dumper is not academic: **one reader cannot parse both**,
and the asset type integer is the only routing key. `decode.decode_asset` is
four lines because the format does not need anything more clever than that — and
because getting it wrong is loud (4.5, 4.6) rather than silent.

## 4.8 Reproduce both

```python
import sys; sys.path.insert(0, "tools")
import crp, body, dataserializer, typeindex

pkg = crp.CrpPackage.from_file(crp_path)
idx = typeindex.TypeIndex.load("cs1types.json")

loc = pkg.by_name("GO MP36 Classic 8-Car_Locale")
pay = pkg.payload(loc)
assert (loc.type, loc.size, pkg.data_start + loc.offset) == (80, 221, 15408964)
assert pay[:9].hex(" ") == "00 00 00 03 fe fe 80 00 6e"
assert pay.count(b"ColossalFramework.Globalization.Locale") == 0     # delta-coded

r = dataserializer.decode_locale(pay)
print(r["version"], r["consumed"], r["size"], r["strings"])
# 3 221 221 ['VEHICLE_TITLE', 'GO MP36 Classic 8-Car_Data']

import struct
assert struct.unpack_from(">i", pay, 0)[0] == 3                       # right reader
assert struct.unpack_from("<i", pay, 3)[0] == -2130772477             # wrong reader
try:
    body.decode_payload(pay, idx, pkg.version)
except body.Undecodable as exc:
    print(exc)        # ': implausible field count -2130772477'
```
