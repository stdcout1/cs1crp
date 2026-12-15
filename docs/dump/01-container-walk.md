# 1. Container walk — the first 96 bytes, annotated

This walks the header of

```
C:\Users\dev01\Downloads\New folder\steamapps\workshop\content\255710\1757945945\GO MP36 Classic 8-Car.crp
```

which is 15,409,185 bytes (`0xeb2021`). Every number below is read out of that file;
the reader-side rules are cited from the decompiled `Package.cs`, and each claim is
pinned by a test in `tests/test_dump_doc_a.py`.

> **Spec drift — read this first.** `CRP_FORMAT.md:25-31` describes this header
> incorrectly. It claims `magic = 0x43525031` ("1PRC"), an `int64 fileLength`, and
> an `int32 version`. The file has none of those: the magic is the ASCII string
> `CRAP`, the version is a `uint16` at offset 4, and **there is no `fileLength`
> field at all**. The entry record order is also different (§1.4). This document
> describes the bytes, because the bytes are what you have to parse. The stale text
> in `CRP_FORMAT.md` is being reconciled centrally; do not "fix" your reader to
> match it.

## 1.1 The first 96 bytes

```
offset  hex                                              ascii
------  -----------------------------------------------  ------------------
     0  43 52 41 50 06 00 0a 31 37 35 37 39 34 35 39 34  CRAP...175794594
    16  35 00 00 00 00 00 15 47 4f 20 4d 50 33 36 20 43  5......GO MP36 C
    32  6c 61 73 73 69 63 20 38 2d 43 61 72 38 00 00 00  lassic 8-Car8...
    48  d1 1a 00 00 00 00 00 00 83 01 42 6f 6d 62 61 72  ..........Bombar
    64  64 69 65 72 5f 45 58 50 4f 52 54 5f 42 6f 6d 62  dier_EXPORT_Bomb
    80  61 72 64 69 65 72 32 53 57 4c 47 4f 54 72 61 69  ardier2SWLGOTrai
```

Reproduce it with:

```python
d = open(crp_path, "rb").read()
for off in range(0, 96, 16):
    row = d[off:off+16]
    print("%6d 0x%04x  %-47s |%s|" % (
        off, off, " ".join("%02x" % b for b in row),
        "".join(chr(b) if 32 <= b < 127 else "." for b in row)))
```

## 1.2 Field by field

Each field names the reader line in `decomp/ColossalManaged/ColossalFramework.Packaging/Package.cs`
that consumes it (`ReadIndexTable`, which starts at `Package.cs:1024`).

| offset | bytes | field | value | source |
|---|---|---|---|---|
| `0x00` | 4 | `magic` | `43 52 41 50` = `CRAP` (`uint32` LE `0x50415243`) | `Package.cs:1029` `ValidateID` compares against `{'C','R','A','P'}` (`Package.cs:577`); `tools/crp.py:46` `MAGIC = b"CRAP"` |
| `0x04` | 2 | `version` | `06 00` = **6** | `Package.cs:1031` `m_Version = binaryReader.ReadUInt16()` |
| `0x06` | 11 | `packageName` | `0a` + `1757945945` (10 bytes) | `Package.cs:1032` |
| `0x11` | 1 | `author` | `00` — length 0, i.e. empty (not AES-encrypted) | `Package.cs:1037` |
| `0x12` | 4 | `packageVersion` | `00 00 00 00` = 0 | `Package.cs:1047` |
| `0x16` | 22 | `mainAssetName` | `15` + `GO MP36 Classic 8-Car` (21 bytes) | `Package.cs:1048` |
| `0x2c` | 4 | `assetCount` | `38 00 00 00` = **56** | `Package.cs:1049` `ReadInt32()` |
| `0x30` | 8 | `dataStartOffset` | `d1 1a 00 00 00 00 00 00` = **6865** (`0x1ad1`) | `Package.cs:1050` `ReadInt64()` |

So the container header is 56 bytes and the asset index begins immediately at
`0x38`. Three things are worth spelling out.

**The magic is a string, not the number `0x43525031`.** As a `uint32` read
little-endian the four bytes `43 52 41 50` are `0x50415243`; as `0x43525031` they
would be `31 50 52 43` = `1PRC`, which does not occur anywhere in the file. If you
are porting a reader from a spec that says `0x43525031`, that spec is wrong.

**There is no `fileLength`.** `i64` at offset 4 decodes to `4122822495043190790` =
`0x39373537310a0006`, which is the version word glued to the string `1757945945`
— plainly not a length. The file's true length (`0xeb2021`) appears nowhere in the
first 6865 bytes, in either `int32` or `int64` form. The `version >= 6` gate that
`CRP_FORMAT.md:26-27` attaches to `fileLength` does not exist in `ReadIndexTable`
either: v6 reads a `uint16` and then goes straight to the package name.

**Both the true offsets and the 4-bytes-early offset are explained by "count before
offset".** The file has `assetCount` at `0x2c` and `dataStartOffset` at `0x30`; the
count comes first, exactly as `Package.cs:1049-1050` reads them. `tools/crp.py:209-212`
does the same, with the comment `# read after the asset count, see below`.

## 1.3 How a string is stored — because it explains the hex

A `string` is a .NET `BinaryWriter` string: a **7-bit-encoded byte length**, then
that many UTF-8 bytes (`Package.cs:1032` `ReadString`; `tools/crp.py:148`
`dotnet_string`). Lengths below 128 are one byte, so a small string starts with its
own length. That is why `0x06` holds `0a` before `1757945945`, why `0x16` holds
`15` (21) before `GO MP36 Classic 8-Car`, and why `0x11` holds `00` for the empty
author.

The first index entry at `0x38` is where multi-byte prefixes appear. Its name is 131
bytes, which needs two prefix bytes:

```
0x38  83 01
```

`0x83` has the continuation bit set, so the value is `(0x03) | (0x01 << 7)` = `131`,
and the name's 131 bytes start at `0x3a`. Reading `0x83` as a plain byte length
would give 131 as well — by accident — but the *cursor* would be one byte short, and
every field after it would be misread. That is the same class of bug as §1.5.

## 1.4 The entry record — and what the spec got wrong

`CRP_FORMAT.md:33-38` lists an entry as `name, assetTypeName, checksum, size,
offset`. The actual record, per `Package.cs:1053-1061`, is:

| offset | bytes | field | value for entry 0 |
|---|---|---|---|
| `0x38` | 2 | `name` length prefix | `83 01` → 131 |
| `0x3a` | 131 | `name` | `Bombardier_EXPORT_Bombardier2SWLGOTrain_0GO MP36 Classic 8-CarGO MP36 8-CarGO MP36 Classic 8-Car - 50a59c25e86a4828503e1ca4ecc9673e` |
| `0xbd` | 1 | `checksum` length prefix | `20` → 32 |
| `0xbe` | 32 | `checksum` | `50a59c25e86a4828503e1ca4ecc9673e` |
| `0xde` | 4 | `type` — **`int32` enum, not a string** | `04 00 00 00` = 4 = `StaticMesh` |
| `0xe2` | 8 | `offset` (relative to `dataStartOffset`) | `00…` = 0 |
| `0xea` | 8 | `size` | `d3 ec 01 00 …` = 126163 |

Two corrections follow. `type` is a 4-byte `AssetType` enum, not an
assembly-qualified type name — the type name lives in the *payload* header
(§02), which is a different thing. And the order is `type, offset, size`, not
`size, offset`.

Reading the record the way `CRP_FORMAT.md:33-38` describes it is almost right,
which is what makes it dangerous. The 32-byte checksum string parses cleanly in
the "type string" slot, the `int32` enum parses cleanly as a length-4 string, and
the record ends exactly **one byte late** — at `0xf3` instead of `0xf2`. One
byte, times 56 entries, and the table lands 1,676,609 bytes away from the real
data start:

```
index ends at 0x19b012 but data start is 0x1ad1      (real: index ends at 0x1ad1)
```

No exception is raised anywhere in `0x38..0x19b012`; every name/size/offset read
silently returns a plausible-looking wrong value, and entry 1's "name" is binary
garbage that happens to decode. The only reason it does not corrupt anything is
that `tools/crp.py:224-229` refuses the package on the index/data-start
mismatch — the same guard that catches §1.5.

## 1.5 The wrong parse: `dataStartOffset` read before `assetCount`

A reader that takes `CRP_FORMAT.md`'s field order at face value reads an `int64` for
`dataStartOffset` at `0x2c` — the position where the real file has the `int32`
`assetCount` — and then an `int32` for `assetCount` at `0x34`, four bytes early.

| | right (`Package.cs:1049-1050`, `tools/crp.py:211-212`) | wrong (offset before count) |
|---|---|---|
| `dataStartOffset` read at | `0x30` | `0x2c` (**4 bytes early**) |
| `dataStartOffset` value | `6865` (`0x1ad1`) | `0x1ad100000038` (`29484950487096`) |
| `assetCount` read at | `0x2c` | `0x34` |
| `assetCount` value | `56` | `0` |
| index starts at | `0x38` | `0x38` (the cursor arithmetic still lands here) |

The bogus offset is not random: `0x1ad100000038` is `(6865 << 32) | 56`. The
`int64` at `0x2c` is the count `0x38` in its high dword, glued to the real
`0x1ad1` in its low dword, because the two fields were read from shifted
positions. That is the fingerprint of this exact mistake, and it is the offset
`CRP_FORMAT.md:359` records observing — that line is evidence of the wrong field
order, not a property of the format.

What it does to every later offset — the damage is total, and it fails in four
independent ways:

1. **Every absolute payload offset is wrong.** `AssetEntry.offset` is stored
   *relative* to `dataStartOffset` (`Package.cs:1060` adds `num2` to the value on
   disk; `tools/crp.py:234-240` then adds `data_start`). Entry 0 has relative
   offset 0, so the reader seeks to `0x1ad100000038 + 0` — about 1.9 million times
   past the end of a 15 MB file. `payload()` refuses:

   ```
   CrpError: asset '…' runs to 0x1ad10001ed0b, file is 0xeb2021
   ```

2. **The asset table is empty.** `assetCount = 0`, so the loop
   (`Package.cs:1052`, `tools/crp.py:213`) never executes: the package reports 0
   assets instead of 56 and every name lookup misses.

3. **The index sanity check fires.** `from_bytes` asserts the index ends exactly at
   `dataStartOffset` (`tools/crp.py:224-229`), and a reader built the wrong way
   round reports:

   ```
   CrpError: index ends at 0x38 but data start is 0x1ad100000038
   ```

4. **The checksum oracle is useless.** `verify()` re-hashes payloads against the
   index MD5s (`tools/crp.py:262-272`), but with no assets and no valid offsets
   there is nothing to hash, so the one check that would have caught the error
   silently reports success on an empty set.

By the time a user sees the failure, the symptom is "the .crp is corrupt" or "the
tool dumps 0 assets". Both are one field order away from working.

## 1.6 What right looks like

`tools/crp.py` reads the real layout and enforces consistency two ways: the index
must end exactly at `data_start`, and every payload MD5 must match the index
(`crp.CrpPackage.verify`). On this file both hold:

```python
>>> pkg = crp.CrpPackage.from_file(crp_path)
>>> len(pkg), pkg.version, pkg.data_start
(56, 6, 6865)
>>> pkg.verify()
[]
```
