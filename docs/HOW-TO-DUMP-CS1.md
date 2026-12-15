# How to dump a Cities: Skylines 1 `.crp` file

This is the operator's guide. It assumes the CS1 game is installed; nothing else.

§0–§8 are the procedure. §9–§15 are the format write-up: enough byte-level detail
to repair the tool when a package defeats it. Every offset, size and count quoted in
§9–§15 is for `GO MP36 Classic 8-Car.crp` (15,409,185 bytes) and is pinned by a
`test_doc_*` test in `tests/test_crp.py`, so a drift in the tool or the doc fails the
suite.

## Contents

* [0. What a `.crp` is](#0-what-a-crp-is)
* [1. Install the tools](#1-install-the-tools)
* [2. Build the type index (once per game install)](#2-build-the-type-index-once-per-game-install)
* [3. Dump one package](#3-dump-one-package)
* [4. Verify the dump before trusting it](#4-verify-the-dump-before-trusting-it)
* [5. Read the manifest, not the console](#5-read-the-manifest-not-the-console)
* [6. Convert to CS2 texture slots](#6-convert-to-cs2-texture-slots)
* [7. Gotchas that cost real time](#7-gotchas-that-cost-real-time)
* [8. One-liner sanity check](#8-one-liner-sanity-check)
* [9. The container, byte by byte](#9-the-container-byte-by-byte)
* [10. The payload header](#10-the-payload-header)
* [11. The value dispatch and why `cs1types.json` exists](#11-the-value-dispatch-and-why-cs1typesjson-exists)
* [12. The two serializers](#12-the-two-serializers)
* [13. Backtracking](#13-backtracking)
* [14. Textures and the DDS row-order flip](#14-textures-and-the-dds-row-order-flip)
* [15. When a package defeats you](#15-when-a-package-defeats-you)

## 0. What a `.crp` is

A `.crp` is a **CRAP package** — CS1's own container, not a Unity bundle. One file
holds every part of an asset: meshes, textures, materials, the prefab MonoBehaviour
data, a preview image and a locale table. Its structure was recovered from
`Cities_Data/Managed/ColossalManaged.dll` (`ColossalFramework.Packaging`) and
`Assembly-CSharp.dll` (`PackageHelper`).

Two different serializers write into it, and that is the single most important
thing to know before writing a reader:

| payload kind | writer | format |
|---|---|---|
| meshes, materials, textures, prefabs | `PackageSerializer` (reflection) | little-endian field blocks with a `(bool isNull, type, name)` header per field |
| `AssetType.Locale` (80) / `LocaleOverride` (81) | `ColossalFramework.IO.DataSerializer` | **big-endian** shared-string/object table, no header at all |

Reading a Locale payload with the reflection reader produces
`implausible field count -2130772477` — the classic symptom of the wrong reader. The
number is the four bytes `03 fe fe 80` (the low byte of the big-endian version word
followed by the first DataSerializer object markers) read as a little-endian int32;
it is not ASCII of anything. §12 walks it byte by byte.

## 1. Install the tools

Python 3.10+, plus:

```
pip install pillow numpy xxhash
```

`pillow` decodes the DDS textures, `numpy` is used by the texture converter, and
`xxhash` is only needed by the `.cok` writer.

Everything else is in `C:\Users\dev01\projects\cs1crp\tools\`, no install step:

| file | role |
|---|---|
| `crp.py` | container reader (index, payload slicing, MD5 verification) |
| `body.py` | the reflection-stream parser (meshes, materials, textures, prefabs) |
| `typeindex.py` | type metadata lookup, backed by `cs1types.json` |
| `dataserializer.py` | the Locale format |
| `decode.py` | one entry point that picks the right reader per asset |
| `dump.py` | writes the asset tree (OBJ + PNG + manifest) |
| `tocs2.py` | same asset, converted to CS2's texture slots |

## 2. Build the type index (once per game install)

The reflection stream records a field's **type name** but not its byte width. An
enum occupies its underlying width; a plain `[Serializable]` class the serializer
does not know occupies **zero** bytes. The stream alone cannot tell those apart, so
the reader needs the game's own type metadata:

```
cd C:\Users\dev01\projects\cs1crp
dotnet build tools/typeindex -v q
dotnet run --no-build --project tools/typeindex -- \
  "C:\Program Files (x86)\Steam\steamapps\common\Cities_Skylines\Cities_Data\Managed" \
  cs1types.json
```

That writes `cs1types.json` (about 2.2 MB, 11,178 types). Re-run it only if the game
is reinstalled or patched.

## 3. Dump one package

```python
import sys; sys.path.insert(0, 'tools')
import dump, typeindex

index = typeindex.TypeIndex.load('cs1types.json')
out = dump.dump_package(
    r"C:\...\workshop\content\255710\1757945945\GO MP36 Classic 8-Car.crp",
    r"out",                      # output root
    index,
    with_raw=False)              # True keeps the exact payload bytes too
print(out)
```

Result, one folder per package:

```
out/GO_MP36_Classic_8-Car/
    manifest.json           everything numeric/textual, in full
    meshes/*.obj  *.mtl     one OBJ per Unity mesh
    textures/*.png          every texture, DDS decoded to PNG and flipped (see §14)
    materials/*.json        shader + every tagged property
    raw/*.bin               only with with_raw=True
```

`dump_package` **refuses to write a partial package**: if any asset fails to decode
it raises with the offending names rather than silently dropping them. That is on
purpose — a mesh missing from the dump is far more expensive to notice later than an
exception here.

## 4. Verify the dump before trusting it

```
python -m pytest tests/ -q
```

`tests/test_crp.py` (42 tests, of which the 18 `test_doc_*` tests pin §9–§15) and
`tests/test_cs2fmt.py` (35 tests) must pass. The `.crp` tests assert, among other
things:

* every payload is consumed **exactly** (`consumed == size`);
* every payload's MD5 matches the checksum in the container index;
* the container's `data_start` equals `6865` for the 8-Car (`6934` for the 10-Car,
  `7068` for the 12-Car — it grows with the index) and the asset spans tile the data
  section with no gaps;
* the decoded type census matches the expected
  `{"Texture": 26, "Object": 12, "Material": 8, "StaticMesh": 5, ...}`;
* `MP36PH` is one 18.8 m car while the Bombardier mesh is a 24.5 m double-decker.

Point the tests at a different folder with `CS1_CRP_DIR`.

## 5. Read the manifest, not the console

`manifest.json` is the durable record. Useful entry points:

```python
import json
m = json.load(open('out/GO_MP36_Classic_8-Car/manifest.json'))

m['package']            # name, mainAsset, version, packageVersion, dataStart
m['assets']             # per-asset name, type, checksum, offset, size
m['meshes'][name]       # vertices, triangles, submeshes, boundsMin/Max, materials
m['textures'][name]     # width, height, fourCC, mipCount, png filename
m['materials'][name]    # shader, properties, textures, floats, colors, vectors
m['gameObjects'][name]  # tag, layer, activeSelf, components
m['locales'][name]      # the decoded Locale table
```

## 6. Convert to CS2 texture slots

CS1 and CS2 do not share a material layout, so this is a **synthesis**, not a
rename. The CS1 vehicle shader in this pack carries three maps:

| CS1 | meaning | becomes |
|---|---|---|
| `_MainTex` | RGB diffuse, alpha 1.0 | `_BaseColor` |
| `_XYSMap` | R,G = tangent normal x,y (0.5 neutral); B = specular | `_Normal` + `_MaskMap.A` |
| `_ACIMap` | A/C/I | `_ControlMask`, `_Emissive` if lit |

```python
import tocs2
from pathlib import Path

tocs2.convert_texture_set(
    Path('out/.../textures/MainTex_7fe8f609.png'),
    Path('out/.../textures/XYSMap_74018023.png'),
    Path('out/.../textures/ACIMap_c88cafad.png'),
    Path('out/cs2_tex'), 'MP36PH')
```

It writes `_BaseColor`, `_Normal`, `_MaskMap`, `_ControlMask` and reports what it
measured, e.g. `tangentMean [0.5033, 0.4976]` — the proof that the XYS R/G really are
a neutral tangent normal, so a real normal map is recovered instead of a flat one.
`_MaskMap.B` is forced to 0 because CS2 ignores it and a non-zero value reads as a
wrong metallic.

## 7. Gotchas that cost real time

1. **The asset name is on disk once.** The 3-field header read and the
   "2-field header then a body starting with the name" read walk the *same* bytes.
   Re-reading the name after the header desynchronises everything after it.
2. **Enums are not structs.** Treating an enum as a parseable class reads its value
   as a field count.
3. **`System.Single` is inline**, even though it is a `class` TypeDefinition.
4. **Locale is byte-swapped.** Every other field in the file is little-endian; the
   Locale stream is big-endian.
5. **Duplicate names.** This pack has two identically named `MP36PH` meshes and three
   unnamed textures. Without checksum disambiguation you lose 2 meshes and 2 textures
   while the manifest still claims 56 assets.
6. **`triangle_count` counts triangles**, not index entries — the index arrays hold
   3 integers per triangle.
7. **Offsets are relative to `data_start`.** In all three MP36 packages the last
   payload ends exactly at end-of-file (8-Car: `6865 + 15402320 = 15409185`), so there
   is no trailing region; the tests still assert `<=` because the format does not
   promise it.
8. **CP1252 consoles choke on binary.** Set `PYTHONIOENCODING=utf-8`.

## 8. One-liner sanity check

```python
import sys; sys.path.insert(0,'tools')
import crp, decode
from typeindex import TypeIndex
idx = TypeIndex.load('cs1types.json')
p = crp.CrpPackage.from_file(r"...\GO MP36 Classic 8-Car.crp")
print(len(p), "assets;", p.verify() or "all MD5s match")
r = decode.decode_all(p, idx)
print(len(r['decoded']), "decoded,", len(r['failures']), "failed")
assert not r['failures']
```

---

# Format write-up

Everything below is annotated against the real bytes of
`GO MP36 Classic 8-Car.crp`. `CRP_FORMAT.md` is the written spec; where the bytes or
the decompiled game disagree with it, **this document follows the bytes** and says so.
The decompiled sources are under `decomp/ColossalManaged/ColossalFramework.Packaging/`
(`Package.cs`, `AssetSerializer.cs`, `PackageDeserializer.cs`, `PackageWriter.cs`).

The same material also exists in `docs/dump/` as seven standalone long-form files, one
per subject, pinned by `tests/test_dump_doc_{a,b,c}.py`. Where the two disagree, **this
document wins**; §9–§15 are the narrative, `docs/dump/` adds the extra measurements.
The tests that pin the figures quoted below are in `tests/test_crp.py`.

## 9. The container, byte by byte

`crp.CrpPackage.from_bytes` implements `Package.ReadIndexTable`
(`decomp/ColossalManaged/ColossalFramework.Packaging/Package.cs:1024-1069`). The
first 96 bytes of the 8-Car:

```
0000  43 52 41 50 06 00 0a 31 37 35 37 39 34 35 39 34   CRAP...175794594
0010  35 00 00 00 00 00 15 47 4f 20 4d 50 33 36 20 43   5......GO MP36 C
0020  6c 61 73 73 69 63 20 38 2d 43 61 72 38 00 00 00   lassic 8-Car8...
0030  d1 1a 00 00 00 00 00 00 83 01 42 6f 6d 62 61 72   ..........Bombar
0040  64 69 65 72 5f 45 58 50 4f 52 54 5f 42 6f 6d 62   dier_EXPORT_Bomb
0050  61 72 64 69 65 72 32 53 57 4c 47 4f 54 72 61 69   ardier2SWLGOTrai
```

| offset | bytes | field | value |
|---|---|---|---|
| `0x00` (0) | `43 52 41 50` | magic, 4 chars | `CRAP` (`ReadChars(4)`, checked by `ValidateID`) |
| `0x04` (4) | `06 00` | version, **uint16** | 6 |
| `0x06` (6) | `0a` + 10 bytes `0x07..0x10` | package name (string) | `"1757945945"`, the workshop id |
| `0x11` (17) | `00` | author (string) | empty, so it is not AES-decrypted |
| `0x12` (18) | `00 00 00 00` | package version, uint32 | 0 |
| `0x16` (22) | `15` + 21 bytes `0x17..0x2b` | `mainAssetName` (string) | `"GO MP36 Classic 8-Car"`, length byte `0x15` = 21 |
| `0x2c` (44) | `38 00 00 00` | `assetCount`, int32 | 56 |
| `0x30` (48) | `d1 1a 00 00 00 00 00 00` | `dataStartOffset`, int64 | `0x1ad1` = **6865** |
| `0x38` (56) | `83 01` + 131 bytes | first entry: `assetName` | length `0x83 0x01` = (`0x83 & 0x7f`) + (1 << 7) = **131** |
| `0xbd` (189) | `20` + 32 hex chars | `checksum` | MD5 of the payload, `50a59c25…c9673e` |
| `0xde` (222) | `04 00 00 00` | `type`, int32 | 4 = `AssetType.StaticMesh` |
| `0xe2` (226) | `00 × 8` | `offset`, int64, **relative to `dataStartOffset`** | 0 |
| `0xea` (234) | `d3 ec 01 00 00 00 00 00` | `size`, int64 | 126163 |
| `0xf2` (242) | | next entry starts | |

The index is 56 such entries and ends exactly at 6865, where the first payload begins.

A `string` is a 7-bit-encoded length followed by that many UTF-8 bytes. The first
entry's name is the one string in these 96 bytes whose length needs two bytes
(`83 01`); the others are under 128 bytes, one length byte.

**The wrong parse and the right one.** `assetCount` comes **before**
`dataStartOffset`:

| | right | wrong (offset read first) |
|---|---|---|
| bytes read | count `38 00 00 00` at 44, then offset at 48 | an int64 at 44 |
| result | `assetCount = 56`, `dataStart = 6865` | `0x1ad100000038` = 29,484,950,487,096 (the count in the low half, the real offset in the high half) |
| then | entries start at 56 | the "count" read at 52 is 0 |

That `0x1ad100000038` is the number in §8's gotcha list. `from_bytes` ends with a check
that the index finished at `dataStart`, so this error surfaces immediately instead of
decoding garbage.

> **Spec drift (resolved).** `CRP_FORMAT.md` §1 used to describe a different header:
> magic `0x43525031`, an `int64 fileLength` (v6), an `int32 version`, and index entries
> `name, assetTypeName, checksum, size, offset`. None of that is in the file. The real
> header has the `CRAP` magic, a `uint16` version, **two** more strings (package name,
> author) and a `uint32` package version before `mainAssetName`, and entries
> `name, checksum, int32 type, int64 offset, int64 size` — in that order, with `type` an
> integer, not a type-name string. Both the bytes above and `Package.ReadIndexTable`
> agree. `CRP_FORMAT.md` §1 has since been corrected to match
> (`test_doc_container_walk_8car_bytes` pins the real layout; and
> `test_doc_container_hexdump_block_is_the_real_bytes` reparses the hexdump above, so
> the block and the offset table cannot drift apart).

Integrity oracle: `md5(payload) == checksum` for every entry proves the offsets and
sizes were parsed right (`CrpPackage.verify()`). The last payload ends exactly at
end-of-file: `6865 + 15402099 + 221 = 15409185` for the 8-Car.

## 10. The payload header

Each payload starts with `(bool isNull, string type, string name)` —
`AssetSerializer.SerializeHeader(string name, object obj, writer)` writes it,
`DeserializeHeader` reads it (`AssetSerializer.cs:8-19, 44-68`). The `bool` is
**one byte** (`Write(bool)` / `ReadBoolean`), not the `bool32` `CRP_FORMAT.md` §2
calls it. The `type` is the assembly-qualified CLR type; the container's `type` integer
is only a category (§9).

**The name is on disk once.** The 3-field read (`isNull, type, name`, then a body that
starts at its first real field) and the 2-field read (`isNull, type`, then a body whose
first field is the name) walk the same bytes. `body.read_header` does the former, so
`parse_body` never reads a name.

Worked example — the second `MP36PH` mesh (asset #45, payload at file offset
**10,552,939** = `0xa1066b`, 172,089 bytes):

```
payload+0    00                  isNull = false                 (file 10552939)
payload+1    54                  type length = 84               (file 10552940)
payload+2    "UnityEngine.Mesh, UnityEngine, Version=0.0.0.0, Culture=neutral,
              PublicKeyToken=null"   84 bytes, payload+2..85
payload+86   06 4d 50 33 36 50 48    name = "MP36PH"            (file 10553025)
payload+93   33 09 00 00         Vector3[] vertices: count 0x0933 = 2355  (file 10553032)
```

`b"MP36PH"` occurs once in those 172,089 bytes. The body is `read_mesh` and consumes
exactly to the end.

**Re-reading the name desynchronises everything.** Read the name a second time
(`dotnet_string()` after the header) and the next string eats the vertex count as a
length byte: `0x33` = 51, so 51 bytes of float data vanish, the cursor jumps from 93
to 145, and `read_mesh` fails with `implausible array length 1066765471`.

The same mistake in a GameObject is the one `CRP_FORMAT.md` §2 describes. Asset
`TrailerGO MP36 Classic 8-Car0` (file offset 2,262,336) has header
`00 5a "UnityEngine.GameObject…" 1d "TrailerGO MP36 Classic 8-Car0"` ending at payload
offset 122, then the real body: `08 "Untagged"`, layer `0c 00 00 00` (12),
active `00`, component count `05 00 00 00` (5).

| parse | tag | layer | active | component count |
|---|---|---|---|---|
| right | `Untagged` | 12 | false | 5 |
| 2-field header, name not skipped | `TrailerGO MP36 Classic 8-Car0` | 1953387784 | true | **1684367207** |
| 3-field header, then name read again | binary (`00 00 00 00 05 …`) | — | — | — |

Components use the 2-field header (`isNull, type`, no name); only fields of an object
use the 3-field one (`read_header(cur, with_name=False)` for components).

## 11. The value dispatch and why `cs1types.json` exists

`PackageSerializer.SerializeSingleObject` writes a field's value by exactly one of:

1. a `ScriptableObject` or `GameObject` subclass → the asset checksum (a string);
2. `PackageSerializer.IsUnityType(type)` → inline bytes (`WriteUnityType`);
3. anything else → **nothing**, though the field header was already written.

`PackageHelper.CustomSerialize` (47 types, §6 of `CRP_FORMAT.md`) is tried before all
of these. `typeindex.TypeIndex.classify` mirrors the order. Verified on the real index:

| declared type | `classify()` | on disk |
|---|---|---|
| `System.Single` | `inline` | 4 bytes. The index lists it as `kind: "class"` (a mscorlib TypeDefinition), but `is_structural` is false, so it is **never** read as a field block |
| `ItemClass+Level` | `enum`, `I32` | 4 bytes |
| `DistrictPark+ParkType` | `enum`, `U8` | **1** byte — an enum takes its underlying width |
| `CitizenUnit+Flags` | `enum`, `U16` | 2 bytes |
| `NetInfo+MeshKey` | `none` | **0** bytes — an unknown `[Serializable]` class |

Real example, the main metadata asset (payload at file offset 15,406,084), field
`CustomAssetMetaData.type`:

```
payload+1045  04 74 79 70 65        "type"                      (file 15407129)
payload+1050  03 00 00 00           enum value 3 = "Vehicle"    (file 15407134)
payload+1054  00                    next field's isNull
```

The stream records `CustomAssetMetaData+Type` as the field's type, but not that it is
an enum with a 4-byte `Int32` underneath. Only the index knows. A dropped class looks
identical on the wire — `00 <type> <name>` and then the next field's header — so the
reader must ask the index whether 4 bytes, 1 byte or 0 bytes follow. In the 8-Car no
field is actually dropped (checked across all 16 `Object`/`CustomAssetMetaData`
assets — `test_doc_value_dispatch_drops_no_field_in_the_8car` walks every decoded body
and finds no `__dropped__`); the 0-byte case is exercised by a synthetic payload in
`test_doc_value_dispatch_byte_widths_on_the_wire`.

**What breaks without `cs1types.json`.** With an empty index every enum and class
classifies as `none`. Nothing throws: the reader reads 0 bytes per enum, the
field-count loop runs out of declared fields while bytes remain, and only the
exact-consumption check notices. On the 8-Car it rejects exactly 8 of the 56 assets —
`GO MP36 Classic 8-Car`, `…_Data`, the three `…_trailerN` metadata assets and the three
`TrailerGO MP36 Classic 8-CarN` GameObjects — for example
`CustomAssetMetaData 'GO MP36 Classic 8-Car': decoded 1835 of 2880 bytes (1045 unread)`.
The other 48 (meshes, textures, materials, the vehicle info, the locale) carry only
inline fields and decode without it. `test_doc_without_type_index_eight_assets_fail`
pins the set.

Types the custom serializer owns, such as `ModInfo`, are a separate matter: they need a
row in `body.CUSTOM_LAYOUTS` (see §13 and §15), not an index entry.

## 12. The two serializers

| | reflection stream (`body.py`) | `DataSerializer` (`dataserializer.py`) |
|---|---|---|
| writes | meshes, materials, textures, GameObjects, prefab metadata | `AssetType.Locale` (80) and `LocaleOverride` (81) |
| byte order | little-endian | **big-endian** |
| framing | `(isNull, type, name)` header, then a body with per-field `(isNull, type, name)` headers | none; a 4-byte version word, then a shared-string / shared-object table |
| types | named in the stream, resolved with `Type.GetType` | named once in a table, referenced by index |
| writer | `PackageSerializer` / `AssetSerializer` | `DataSerializer.Serialize(stream, Mode.Memory, 3u, locale)` (`Package.cs:776-781`) |
| selected by | the asset's `type` integer, never by sniffing the bytes (`decode.decode_asset`) | |

Worked failure. The 8-Car's locale payload is 221 bytes at file offset 15,408,964 and
begins `00 00 00 03 fe fe 80 00 6e`. The big-endian reader sees the version word
`00 00 00 03` = 3 and consumes all 221 bytes. The reflection reader instead sees:

```
payload+0   00           isNull = false
payload+1   00           type: length 0  -> ""
payload+2   00           name: length 0  -> ""
payload+3   03 fe fe 80  read_fields: int32 field count, little-endian = 0x80fefe03
                         = -2130772477
```

`read_fields` rejects counts outside `0..4096`:
`Undecodable: implausible field count -2130772477`. The value is not text. Seeing that
number (or any huge count straight after a short header) means a DataSerializer
payload went to the wrong reader. `decode.decode_all` already routes types 80 and 81 to
`dataserializer`, so the way to hit it is to call `body.decode_payload` on a payload
yourself. Pinned by `test_doc_locale_through_reflection_reader_gives_the_diagnostic`.

## 13. Backtracking

`CRP_FORMAT.md` §7 explains why: an enum and a dropped class are the same
`(isNull, type, name)` on the wire. §11 shows the index resolves that for installed
assemblies; a `.crp` written by another build can disagree, so each field has an
ordered list of candidate interpretations (`body._candidates`):

1. a type with a custom layout — one candidate, no choice;
2. otherwise, for a class the index calls structural: *structural* (int32 field count
   plus field blocks) first;
3. then whatever `classify` says (inline / assetref / enum / none);
4. finally *dropped* (0 bytes), for inline, asset-ref and enum.

`_read_field_list` is a recursive loop: remember the field start, and for each
candidate rewind (`cur.pos = start`), read the value, then **read the rest of the field
block** — all inside one `try`. If anything later raises `Undecodable`, the cursor goes
back to this field and the next candidate is tried. That is chronological
backtracking across the fields of one block.

What it does and does not do (each point verified by a test):

* **Real data never rewinds.** Decoding all 55 non-locale assets of the 8-Car raises
  zero `Undecodable` — the index and `CUSTOM_LAYOUTS` already give the right first
  candidate (`test_doc_backtracking_never_fires_on_the_shipped_package`).
* **It recovers a wrong first guess.** Hand-built payload: the index says
  `NetInfo+MeshKey` is structural; the stream has zero bytes for it, so the structural
  candidate reads the next field's bytes as a count, fails
  (`NetInfo+MeshKey: implausible field count …`), the cursor rewinds, and *dropped*
  wins. One rewind, exact result
  (`test_doc_backtracking_rewinds_a_dropped_class`).
* **Only `Undecodable` rewinds.** Running off the end of the buffer raises plain
  `CrpError`, which `_read_field_list` does not catch: for a dropped class as the very
  last field, the structural candidate reads past the end and the failure is not
  recovered
  (`test_doc_backtracking_does_not_cover_a_truncated_stream`).
* **"Consumes the payload exactly" is not part of backtracking.** `decode_payload`
  compares consumed with size *after* `read_fields` returns and raises `CrpError`, with
  no retry. (`CRP_FORMAT.md` §7 says the resolver accepts a parse only if it consumes
  the payload exactly; the code is weaker than that.) Demonstration: delete the
  `ModInfo` row from `body.CUSTOM_LAYOUTS` and the main metadata asset raises exactly
  one `Undecodable` (`ModInfo: implausible field count 1819170062`), a later candidate
  is accepted locally, and the asset is then rejected with
  `decoded 1162 of 2880 bytes (1718 unread)`
  (`test_doc_backtracking_exact_consumption_is_checked_afterwards`).

The `mods` field that example breaks is `ModInfo[]`: its name string is at payload
offset 1137 (file 15,407,221) and the value starts at 1142 (file 15,407,226).
`09 00 00 00` is the array count, then nine `(string, uint64)` pairs with no
per-element headers — `0e "UnlimitedMoney" ff ff ff ff ff ff ff ff`, the workshop id
`0xFFFFFFFFFFFFFFFF` (`test_doc_mods_field_bytes_are_a_custom_layout`).
`PackageHelper.CustomDeserialize` reads it as `ReadString()` then `ReadUInt64()`
(`decomp/Assembly-CSharp/PackageHelper.cs:648-654`).

> `CRP_FORMAT.md` §7 and the `body.py` docstring say `ModInfo` "has since lost
> `[Serializable]`". `ilspycmd -t ModInfo` on the installed `Assembly-CSharp.dll` shows
> `[Serializable] public struct ModInfo { public string modName; public ulong
> modWorkshopID; }`. The custom layout wins regardless, so decoding is unaffected, but
> that example in the prose is not what the installed game shows.

**Cost.**

* On the 8-Car: zero rewinds, and `decode_all` of all 56 assets takes about 0.05 s.
* A rewind re-parses the rest of the current field block, and the per-field candidate
  lists multiply, so a package with many ambiguous fields followed by a late failure
  could cost much more than that. **Not measured** — no real package here triggers it.
* One Python frame per field (null fields included): a block of 1000 null fields raised
  `RecursionError` under Python 3.11's default limit of 1000 (900 was fine). That is not
  a `CrpError`, so `decode_all` would not record it as a failure. Observed with a
  script; not pinned by a test because it depends on the interpreter's recursion limit.

## 14. Textures and the DDS row-order flip

A texture payload is the §10 header, then `bool linear`, `int32 anisoLevel`
(version ≥ 6), `int32 byteCount`, the encoded bytes (`body.read_texture`). The 8-Car's
`_MainTex` for the `MP36PH` (asset #40, payload at file offset 8,453,209):

```
payload+0..99   header: 00, type "UnityEngine.Texture2D, …", name "_MainTex"
payload+100     00                linear = false
payload+101     04 00 00 00       anisoLevel = 4
payload+105     38 ab 0a 00       byteCount = 699192
payload+109     44 44 53 20 …     "DDS " — 699192 bytes, ends at the payload end (699301)  (file 8453318)
```

The encoded bytes are DDS for the 24 map textures (`_MainTex`, `_XYSMap`, `_ACIMap` and
their LODs) and PNG for the two previews (`…_SteamPreview`, `…_Snapshot`). A DDS is the
4-byte `DDS ` magic then a 124-byte header; the fields `dump.write_texture` reads are,
from the start of the DDS: height at +12, width at +16, mip count at +28, FourCC at
+84. This texture: 1024 × 1024, 11 mips, `DXT1`; the LOD textures are 64 × 64 (asset #7, a LOD diffuse, is `DXT5` with 7 mips).

**The flip.** `tools/dump.py` (`write_texture`) decodes the DDS with Pillow and then
applies `Image.FLIP_TOP_BOTTOM` before saving the PNG, recording
`"flippedVertically": true` in the manifest. Pillow returns the DDS's first stored row
as row 0 (top). Unity uploads the DDS bytes unchanged with row 0 at the **bottom**, and
CS1's UVs assume that, so a top-down PNG put the MP36PH livery on the wrong faces (white
stripe on the roof, logo smeared down the side). PNG previews are real top-down images
and are not flipped.

What is verified: the dumped PNG of that texture equals Pillow's decode flipped
vertically, pixel for pixel; it differs from the unflipped decode; and none of the 24
DDS maps is vertically symmetric, so the flip is never a silent no-op
(`test_doc_dds_flip_is_exactly_a_vertical_flip` checks one texture pixel by pixel;
`test_doc_dds_maps_are_all_vertically_asymmetric` checks all 24, and the older
`test_dds_maps_are_flipped_to_unity_row_order`). What is **not** verified here: the
visual claim about the livery — that comes from the comment in `tools/dump.py` and the
earlier test docstring, not from a render made for this document.

Consequences for downstream tools: `tocs2.convert_texture_set` and the CS2 export read
the dumped PNGs, so they inherit the Unity orientation. Do not flip again. Any new
tool that reads the DDS bytes directly must do the flip itself.

## 15. When a package defeats you

Symptoms and where to look:

| symptom | likely cause | first move |
|---|---|---|
| `decoded N of M bytes (K unread)` | an enum/class resolved the wrong width (§11) or a custom type has no layout | find the first field after which the values look wrong; compare against the decompiled type |
| `implausible field count / array length …` | wrong reader (§12) or stream already desynchronised | print the byte offset in the message, dump 64 bytes before it |
| `Undecodable: no custom layout for 'X'` | `PackageHelper.CustomSerialize` owns type X | add a row to `body.CUSTOM_LAYOUTS` |
| a field name `ModInfo`-like with bare `string + u64` and no per-field headers | custom-serialized type | same |

**Extract the type.** Pick the type name from the error. Two tools:

* `ilspycmd` (installed here, v9.1.0.7988). Decompile one type from the game assembly:

  ```
  ilspycmd -t ModInfo -o <tempdir> "C:\Program Files (x86)\Steam\steamapps\common\Cities_Skylines\Cities_Data\Managed\Assembly-CSharp.dll"
  ```

  writes `ModInfo.decompiled.cs`. Run it for `PackageHelper` too: its
  `CustomSerialize` / `CustomDeserialize` branches (for `ModInfo`:
  `decomp/Assembly-CSharp/PackageHelper.cs:132` and `:648`) give the exact byte
  sequence and any `if (p.version >= N)` gates. The `decomp/` tree already holds these
  two assemblies decompiled, so `grep` there first.
* dnSpy, via the headless MCP server extracted next to the packages:
  `C:\Users\dev01\Downloads\New folder\steamapps\workshop\content\255710\1757945945\dnspy-mcp-headless\dnspy-mcp-headless.exe`
  (a second copy sits in `C:\Users\dev01\Downloads\cities_skylines_haxs\`).
  Interactive; use it to follow references when the decompile is not enough.
  **Could not be run here**: its `runtimeconfig.json` targets .NET 10
  (`Microsoft.NETCore.App 10.0.0`; `dotnet --list-runtimes` shows 6.0–9.0 only), so I
  have not verified its commands or tool list; install .NET 10 first.

**Extend the reader.** Which file depends on what the type is:

1. *It is a custom-serialized type* (it appears in `PackageHelper.CustomSerialize`):
   add a row to `body.CUSTOM_LAYOUTS`, using the token vocabulary at the top of that
   table (`str`, `i32`, `u64`, `vec3`, `array:x`, `("gate", "version>=N", then, else)`).
   Transcribe the `ReadX()` calls in order, including version gates. For `ModInfo`:
   `"ModInfo": ["str", "u64"]`.
2. *It is an enum or class the index lacks* (a newer or older game build, or a mod's
   type): add an entry to `cs1types.json` under `"types"`. The shapes that matter:

   ```json
   "CustomAssetMetaData+Type": {
     "kind": "enum",
     "enum": { "underlying": "I32", "values": ["Building", "Prop", "Tree", "Vehicle"] }
   }
   ```

   `underlying` is one of `U8 I8 I16 U16 I32 U32 I64 U64` (the widths `body.ENUM_READERS`
   handles; 1300 of the 1371 enums in the shipped index are `I32`, and the index uses
   no width `ENUM_READERS` lacks — `test_doc_index_census_and_custom_layout_rows`
   pins that census and the 47 `body.CUSTOM_LAYOUTS` rows that mirror
   `PackageHelper.CustomSerialize`). A class is
   `{"kind": "class", "unityObject": false, "fields": []}`; `unityObject: true` makes it
   an asset-checksum string. Regenerate with `tools/typeindex` (§2) rather than editing
   when the game itself changed — hand-edits are overwritten.
   `test_doc_extending_the_index_by_hand_repairs_a_type` proves the recipe: it deletes
   the `CustomAssetMetaData+Type` entry (the main asset then fails with `decoded 2722 of
   2880 bytes (158 unread)`), re-adds it by hand, and the asset decodes with
   `type == "Vehicle"`.
3. Re-run `python -m pytest tests/test_crp.py -q`. The exact-consumption and MD5 tests
   are the oracle that the new layout is right: a wrong row shows up as unread or
   over-read bytes, never as quiet corruption.
