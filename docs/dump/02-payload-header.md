# 2. The payload header — `(bool isNull, string type, string name)`

The container index says *where* each payload is; it says nothing about what is in
it. Every payload that the reflection serializer wrote begins with the same three
fields:

```
bool    isNull         1 byte; if 1, the payload ends here
string  type           AssemblyQualifiedName of the object's CLR type
string  name
```

A `string` is a 7-bit byte-length prefix followed by that many UTF-8 bytes, the same
encoding as the container's strings (§01.3). After the third field the type-specific
body starts.

All offsets below are from the same package used throughout, and every claim is
pinned by `tests/test_dump_doc_a.py`.

## 2.1 Worked example — payload 0, the Bombardier mesh

The index's first entry has `offset = 0` and `size = 126163`, so its payload is the
bytes `[6865, 6865+126163)` = `[0x1ad1, 0x207a4)`. The header is the first 183
bytes of that:

| file offset | rel | bytes | field | value |
|---|---|---|---|---|
| `0x1ad1` | 0 | 1 | `isNull` | `00` — not null, so the payload has a body |
| `0x1ad2` | 1 | 1 | `type` length | `54` = 84 |
| `0x1ad3` | 2 | 84 | `type` | `UnityEngine.Mesh, UnityEngine, Version=0.0.0.0, Culture=neutral, PublicKeyToken=null` |
| `0x1b27` | 98 | 1 | `name` length | `60` = 96 |
| `0x1b28` | 99 | 96 | `name` | `Bombardier_EXPORT_Bombardier2SWLGOTrain_0GO MP36 Classic 8-CarGO MP36 8-CarGO MP36 Classic 8-Car` |
| `0x1b88` | 183 | — | **body starts here** | `ca 06 00 00` → `int32` 1738 = vertex count |

Byte accounting: `1 + 1 + 84 + 1 + 96 = 183` bytes of header, and the first body
field is the `int32` at `0x1b88`, which `PackageDeserializer.cs:450` reads as
`mesh.vertices`. 1738 vertices × 12 bytes each (three `float32`) = 20,856 bytes,
which is why the very next thing in the file is vertex data and not text.

Reproduce it:

```python
import sys; sys.path.insert(0, "tools")
import crp

pkg = crp.CrpPackage.from_file(crp_path)
cur = crp.Cursor(pkg.data, pkg.data_start + pkg.assets[0].offset)
assert cur.tell() == 0x1ad1
print("isNull", cur.bool(), "at 0x%x" % (cur.tell() - 1))
t = cur.dotnet_string(); print("type  %2d bytes, ends 0x%x" % (len(t), cur.tell()))
n = cur.dotnet_string(); print("name  %2d bytes, ends 0x%x" % (len(n), cur.tell()))
print("body starts 0x%x -> int32 %d" % (cur.tell(), crp.Cursor(pkg.data, cur.tell()).i32()))
```

The three other payload kinds in this package have the same shape with different
widths — the sizes all fall straight out of the string lengths:

| asset | type | payload start | `isNull` | type len | name len | header bytes | body starts |
|---|---|---|---|---|---|---|---|
| 1 `_MainTex` | `UnityEngine.Texture2D` | `0x207a4` | `00` | 89 | 8 | 100 | `0x20808` |
| 4 `Material #30 …` | `UnityEngine.Material` | `0x220a91` | `00` | 88 | 155 (2-byte prefix) | 247 | `0x220b88` |
| 5 `TrailerGO…` | `VehicleInfoGen` | `0x220e1d` | `00` | 86 | 29 | 118 | `0x220e93` |

Asset 4 is the useful reminder that the prefix itself can be two bytes: its name is
155 bytes, so `0x220aeb` holds `9b 01`, i.e. `(0x1b) | (0x01 << 7)` = 155, and the
name's first byte is at `0x220aed`. A reader that treats the prefix as one byte
always loses 155-byte names and no others — which is exactly the kind of bug that
looks like "this one material is corrupt".

## 2.2 The name is on disk exactly once

`name` occurs once in payload 0:

```python
pay = pkg.payload(pkg.assets[0])
pay.count(b"Bombardier_EXPORT_Bombardier2SWLGOTrain_0")   # -> 1
```

There is no second copy for the body to re-read. (The *container index* holds a
related name at `0x3a` — but that is the index entry, read from a known offset
before any payload is touched, and it is the header name with ` - <checksum>`
appended: 131 bytes vs the header's 96. It is a different structure, not a spare
copy.)

This matters because the game has **two header overloads** and they differ in
exactly this one field:

```csharp
// AssetSerializer.cs:8
SerializeHeader(string name, object obj, PackageWriter w)   // 3 fields: isNull, type, name
// AssetSerializer.cs:21
SerializeHeader(object obj, PackageWriter w)                // 2 fields: isNull, type
```

The top level of an asset uses the **2-field** form: `PackageDeserializer.Deserialize`
(`PackageDeserializer.cs:88-91`) calls the 2-field `AssetSerializer.DeserializeHeader(out Type, PackageReader)`
(`AssetSerializer.cs:70`), and the name is then the body's first `ReadString` —
`mesh.name` at `PackageDeserializer.cs:449`, the texture name at
`PackageDeserializer.cs:249`, `material.name` at `PackageDeserializer.cs:265`, and
`new GameObject(reader.ReadString())` at `PackageDeserializer.cs:189`.

Both readings consume **the same three fields at the same offsets**. The 3-field
read calls field 3 a header field; the 2-field read calls it the body's first field.
`tools/body.py:265` implements the 3-field form (`read_header`), and its
`parse_body` does not read a name again — which is the correct pairing. The bug is
mixing the two: reading three fields in the header *and* a name at the top of the
body.

## 2.3 Re-reading the name desynchronises everything after it

Suppose a reader takes the 3-field header (so it has already consumed the 96-byte
name) and then calls a body reader that also starts with `ReadString()` — the
mesh's `name` read at `PackageDeserializer.cs:449`.

The cursor is at `0x1b88`, where the body's real first field is `int32 1738` =
`ca 06 00 00`. `0xca` has bit 7 set, so the string reader treats it as a
continuation byte and consumes **two** prefix bytes:

```
0x1b88  ca 06   ->  (0x4a) | (0x06 << 7)  =  842
```

It then consumes 842 more bytes as "string data", 844 bytes in total, and lands
at `0x1ed4` — 844 bytes past where the body actually starts, with 842 bytes of
vertex data silently swallowed as text:

```python
cur = crp.Cursor(pay); body.read_header(cur)     # 3-field: ends at rel 183
assert cur.tell() == 183
dup = cur.dotnet_string()                        # the phantom "name"
assert len(dup) == 818                           # 842 bytes -> 818 chars
assert cur.tell() == 183 + 844 == 1027           # 0x1b88 -> 0x1ed4
```

The length alone gives it away: every name in this format is ASCII, so a decoded
length of 818 against a prefix of 842 means the "string" was not UTF-8 text — the
`errors="replace"` decoder collapsed a dozen multi-byte sequences of vertex data.
A reader that validates the decoded name (ASCII, or round-trips to the same byte
count) catches the desync at the point it happens instead of 844 bytes later.

The stream is then read 844 bytes late, so **every** subsequent field is garbage.
The mesh's next field is its `vertices` array count, and instead of 1738 it finds:

```python
struct.unpack("<i", pay[1027:1031])[0]   # -> 1059313261
```

`tools/body.py` rejects that rather than allocating 4 GB:

```
Undecodable: implausible array length 1059313261
```

How loudly it fails depends entirely on what the body's first field happens to be.
Three payloads in this package, one extra `ReadString`, three different outcomes:

* **The mesh** fails outright with `implausible array length 1059313261`.
  (This package has no `GameObject` payload to try it on — its object assets are
  `VehicleInfoGen`, custom-serialized — but `CRP_FORMAT.md:81-85` records
  the same bug on a GameObject: `tag` reads as binary noise and the component
  count comes out around 1.7 billion.)
* **A texture** (payload 1, body at `0x20808`) fails *quietly*: its first body byte
  is `00`, a zero-length string, so the double read consumes one byte and reports
  success. `forceLinear` then reads `04` (true, wrong), `anisoLevel` reads
  `939524096` instead of 4, and `byteCount` reads `1140853419` instead of 699192.
  Nothing raises; you get a 1 GB texture that will not decode.
* **A material** (payload 4, body at `0x220b88`) has `shaderName` as its first body
  string, so the double read swallows `Custom/Vehicles/Vehicle/Train` (29 bytes,
  cursor `247 → 277`). The *real* `propertyCount` 18 at rel 277 is then read as a
  string (`\x00\x00…\x06_Color…`), and the `propertyCount` after it comes out as
  `1057254285`.

The failure is *not* always loud, which is why "the assert fired" is the only
reliable signal. `tools/body.py:901` `decode_payload` requires the parse to consume
the payload **exactly** (`trace.consumed == trace.size`) and `tools/dump.py:216-220`
refuses to write a partial package, so a desync is reported as an undecodable
payload with the offending field named rather than a silently wrong dump.

## 2.4 The rule

Read the header once, and let exactly one side own the name. In practice:

* container index → payload offset and size (trusted; it is checksummed);
* payload → `isNull`; if true, stop;
* payload → `type`, via the 7-bit length prefix;
* payload → `name` — **once**;
* body → the type-specific layout, starting at the first byte after the name.

Then verify: `consumed == size`. The payload length is known from the index, so
"did I stop exactly at the end" is a real oracle. A reader that only checks
"didn't crash" will accept the texture case above and hand you a corrupt texture.
