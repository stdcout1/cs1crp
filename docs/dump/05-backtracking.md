# 5. Backtracking: why the reader needs it, what it does, what it costs

This expands `CRP_FORMAT.md` §7 for the dump write-up (`docs/HOW-TO-DUMP-CS1.md`
§3, "Dump one package"). Every claim below is either a line of code with its
line number or a measurement whose command is given at the end.

## 5.1 Only half the format is fixed-order

`tools/body.py` parses two different kinds of body, and only one of them is a
plain fixed-order walk.

**Fixed layout.** `parse_body` dispatches on the runtime type name from the asset
header and then reads a known sequence of primitives:

```
tools/body.py:872   if type_name == "UnityEngine.GameObject":   read_game_object
tools/body.py:874   if type_name == "UnityEngine.Mesh":         read_mesh
tools/body.py:876   if type_name == "UnityEngine.Material":     read_material
tools/body.py:878   if type_name in TEXTURE_TYPES:              read_texture
tools/body.py:880   if has_layout(type_name):                   _read_custom
tools/body.py:884   else:                                       read_fields
```

`read_texture` (tools/body.py:301-305) is the extreme case: `bool forceLinear`,
`int32 anisoLevel`, `int32 byteCount`, bytes. Nothing to decide, nothing to
backtrack. The same is true for a mesh's vertex/index blocks and a material's
property records, whose kinds are tagged (`0` colour, `1` vector, `2` float,
`3` texture — `PackageSerializer.Serialize(Package, Material, …)` at
`decomp/ColossalManaged/ColossalFramework.Packaging/PackageSerializer.cs:25-77`).

**Varying-width records.** The reflection stream — `MonoBehaviour` and
`ScriptableObject` bodies — is *ordered* but not *self-describing*. `read_fields`
reads `int32 fieldCount` (tools/body.py:629), then per field only

```
bool isNull, string typeName, string fieldName, <value>
```

There is no width, no tag, no length for the value. A `null` field is even
shorter: `SerializeHeader` returns before writing the type or field name, so
nothing but the bool follows (tools/body.py:642-645).

So the order tells you *which* field comes next but not *where it ends*. The
width is a decision the writer made in `SerializeSingleObject`
(`decomp/ColossalManaged/ColossalFramework.Packaging/PackageSerializer.cs:228-250`):

```
custom serializer  ->  IsUnityType (inline bytes)
                   ->  structural (int32 count + recursive field blocks)
                   ->  nothing at all
```

The last two are the trap. An enum is one integer of its underlying width; a
`[Serializable]` class the serializer does not recognise is written as **zero
bytes**. Both are recorded in the stream as the same three fields, so the reader
cannot tell from the bytes alone whether a value follows. `cs1types.json`
answers that — but only for the types it describes, and it cannot see the
special cases: `PackageHelper.CustomSerialize` intercepts a handful of types
before the reflection writer ever runs. `ModInfo` is one
(`decomp/Assembly-CSharp/PackageHelper.cs:132-138`), and it is also an ordinary
non-Unity class in the index, so `index.is_structural("ModInfo")` is `True` and
the field block candidate *is* offered. The bytes hold two bare values instead,
and no metadata pass can know that. That is what `CUSTOM_LAYOUTS` is for, and
section 6 walks through it.

And a GameObject body contains component bodies, each of which may be
reflective, so one ambiguous field can sit half a megabyte into a payload. The
measured failure below is a 549,570-byte GameObject that goes wrong at byte
9,260.

## 5.2 The recovery strategy, as implemented

Three pieces, and it is worth naming them because the design is mostly in *which
exception means what*.

**`Undecodable` vs `CrpError`.** `class Undecodable(CrpError)` at
tools/body.py:126. Its docstring is the whole contract:

> This interpretation of the payload does not fit; backtrack and try another.

A `CrpError` is fatal for the asset. An `Undecodable` is a *branch* that lost.
`read_fields` catches only `Undecodable`; anything else aborts. Section 5.4
shows a case where that distinction bites.

**`_candidates()` — the interpretation list, most likely first.**
tools/body.py:677. The priority follows `SerializeSingleObject` exactly
(docstring, tools/body.py:679-683). For a field of type `T`:

| order | candidate | when it is offered |
|---|---|---|
| 1 | `custom` | `has_layout(T)` — a hand-written row in `CUSTOM_LAYOUTS` wins outright (tools/body.py:687-688) |
| 2 | `structural` | `index.is_structural(T)` — a known non-Unity class, so int32 count + recursive blocks (tools/body.py:705-709, 718-719) |
| 3 | the classified category | enum width, inline bytes, or an asset-checksum string, from `TypeIndex.classify` (tools/typeindex.py:161-181) |
| 4 | `none` | the last resort: the serializer wrote nothing, so consume zero bytes (tools/body.py:711, 724-725) |

Arrays are handled as a parallel case at tools/body.py:690-712: a custom element
layout wins outright, and otherwise the array is offered with a `structural`
element, then with the classified element, then as a single dropped `none`.

**`_read_field_list()` — try, rewind, try again.** tools/body.py:635-674:

```
:641   start = cur.tell()
:651   for spec in _candidates(declared, field_name, index, version):
:652       cur.pos = start                       # O(1) rewind
:653-655   re-read the bool and the two strings
:657-659   value = read_value(...); remainder = _read_field_list(i + 1, ...)
:667-668   except Undecodable as exc: last_error = exc
:670-674   cur.pos = start; raise Undecodable("… matched no interpretation; last error: …")
```

The recursion is the point: a candidate is accepted only if **the rest of the
body** also parses. Backtracking therefore works from the end backwards — a
wrong branch several fields later invalidates the branch taken here, and the
`except` unwinds one level at a time.

**The exactness oracle.** `decode_payload` (tools/body.py:901) knows the payload
length from the container index, so after the body it checks:

```
tools/body.py:910-915
    trace.consumed = cur.tell()
    if trace.consumed != trace.size:
        raise CrpError(f"{header_type} {header_name!r}: decoded {consumed} of "
                       f"{size} bytes ({size - consumed} unread)")
```

This is the only end-to-end check. A greedy first-candidate choice that happens
to be locally plausible but wrong is caught here, not by a cheap local error —
measured in 5.4.

**The limits constants.** Every one of these is a plausibility *range*, and every
one raises `Undecodable` so it rejects a branch instead of aborting:

| guard | range | location |
|---|---|---|
| array element count (`_counted`) | `0 <= n <= 4_000_000` | tools/body.py:291-292 |
| material property count | `0 <= n <= 4096` | tools/body.py:312-313 |
| unknown material property kind | — raises `Undecodable` | tools/body.py:334 |
| submesh count | `0 <= n <= 1024` | tools/body.py:351-352 |
| custom-token array length (`array:…`) | `0 <= n <= 1_000_000` | tools/body.py:589-590 |
| custom-token `png_bytes` length | `0 <= n <= 64*1024*1024` | tools/body.py:595-596 |
| custom-token `kv_bytes` length | `0 <= n <= 64*1024*1024` | tools/body.py:608-609 |
| struct field count (`read_fields`) | `0 <= n <= 4096` | tools/body.py:630-631 |
| field value array length (`read_value`) | `0 <= n <= 1_000_000` | tools/body.py:737-738 |
| `MeshRenderer` / `SkinnedMeshRenderer` material count | `<= 4096` | tools/body.py:807, 813 |
| GameObject component count | `0 <= n <= 1024` | tools/body.py:840-841 |

The field-count range check is what makes the common failure *cheap*. A wrong
branch usually lands on the first four bytes of the next field's string length,
which reads as a huge integer. The measured example: the string `"UnlimitedMoney"`
read as an `int32` is `0x6C6E550E` = **1819170062**, which is why the guard is a
range and not a "must be small" heuristic — as little-endian ASCII it is
innocuous-looking (`\x0eUnl`).

## 5.3 What it costs on a real package

Package: `GO MP36 Classic 8-Car.crp` (15.41 MB, 56 assets, version 6,
`dataStart` 6865). Python 3.11.9, Pillow 10.1.0, this workstation.

| measurement | value |
|---|---|
| **full dump (`dump.dump_package`) into a fresh dir** | **median 854 ms** over five runs `[886, 884, 835, 849, 854]`; earlier sessions saw `[899, 936, 899]` and `[1013, 864, 907]`, so call it **~0.85-1.0 s** |
| full dump, 10-Car | [868, 909, 876] ms, median 876 ms |
| full dump, 12-Car | [878, 925, 885] ms, median 885 ms |
| decode only (`decode.decode_all`) | [59, 61, 54, 54, 54, 57, 56] ms, median 56 ms (later runs: [79, 63, 63, 67, 64, 62, 66], median 64 ms) |
| 24 DDS → flipped PNG (the `write_texture` dds branch) | [673, 633, 621, 596, 612] ms, and 589 ms in an earlier session; 1,322,644 bytes of PNG |
| 24 DDS decoded + flipped, not saved | [127, 73, 73, 76, 72] ms — so ~600 of the ~620 ms above is PNG **encoding** |
| all 26 textures written | [820, 946, 903, 784, 778] ms, and 751 ms earlier |
| peak memory, full dump (`tracemalloc`) | 38.0-43.4 MB (an earlier session: 39.9-45.5) |
| peak memory, `decode_all` alone | 21.7-22.8 MB, of which 14.7 MB is the package bytes themselves |
| largest single payload | 1.4 MB |

Instrumenting the stages of one dump gives the split, in ms:

```
decode 54   mesh 15   textures 751   materials 3      (total ~825 of the 854)
decode 58   mesh 15   textures 741   materials 3
decode 62   mesh 17   textures 747   materials 2
```

So the 854 ms is **not** backtracking. Roughly 745 ms is the texture step —
mostly Pillow's DDS decode (~70 ms for all 24) and zlib PNG encode (~600 ms) —
and parsing the whole package takes ~56 ms. Meshes are 15-17 ms for 5 files and
materials 2-3 ms for 8; the ~30 ms left over is opening the package, creating the
directories and writing the manifest and asset index.

That is because, on a healthy package, backtracking never fires:

* candidate lists evaluated on the 8-Car: **245 calls, lengths `{1: 31, 2: 214}`**
  — 31 fields have one interpretation, 214 have two, and the first one wins.
* `Undecodable` raised across all three packages (8-, 10-, 12-Car; 168 assets,
  0 failures): **0**.
* deepest `_read_field_list` recursion on real data: field index **32**, i.e. **33**
  nested frames (34 with the `read_fields` entry); largest field count seen:
  **32**. Python's default limit is 1000, so real packages are nowhere near it.

Memory is bounded by the package, not by the search: `Cursor` is
`__slots__ = ("buf", "pos")` (tools/crp.py:89), so `cur.pos = start` is an O(1)
pointer move and a retry copies nothing. The peak is the 15.41 MB payload bytes
plus one decoded asset plus Pillow's buffers.

## 5.4 Failure modes, with the measurement that produced each

**(a) The oracle catches desync but not ambiguity.** Force `_candidates` to
return `list(reversed(...))` — i.e. try the least likely interpretation first —
and the 8-Car goes from 0 failures to **12 of 56**: 11 caught by the exactness
check, and 1 by `read past end` before it gets there.

```
CrpError: VehicleInfoGen 'TrailerGO MP36 Classic 8-Car0': decoded 229 of 1010 bytes (781 unread)
CrpError: UnityEngine.GameObject 'TrailerGO MP36 Classic 8-Car0': decoded 9260 of 549570 bytes (540310 unread)
CrpError: CustomAssetMetaData 'GO MP36 Classic 8-Car_trailer0': decoded 248 of 2578 bytes (2330 unread)
CrpError: GO MP36 Classic 8-Car_Data: read past end: want 8064 bytes at 0x494, have 3632
```

Decoding time did not change — median 49.3 ms worst-first against 55.3 ms normal
in the same session (earlier: 47.8 vs 56.1). The wrong branch is detected at the
*end* of the body, not by a cheap local error, and a body that fails early can
be *faster* because it stops consuming. That is the real cost of the design and
also its strength: the check is airtight, it is just late.

That the twelfth failure is a `read past end` and not `(N unread)` is failure
mode (b) showing up on real data. `GO MP36 Classic 8-Car_Data` is a 4,804-byte
`UnityEngine.GameObject`; with the candidates reversed it reaches field 11 of
the `VehicleInfo` component's 32-field block (that field's header starts at
`0x490`) and the length prefix at `0x494` reads `8064` while only 3,632 bytes
remain (`0x494 + 3632 = 4804`, the whole payload) — a length taken from bytes
that are not a length at all. The traceback bottoms out at
`_read_field_list` → `cur.dotnet_string()` (tools/body.py:648) →
`Cursor._take` (tools/crp.py:104), and because that is a `CrpError` the eleven
enclosing `_read_field_list` frames all re-raise instead of trying their next
candidate.

But exactness cannot distinguish two branches that consume the *same* bytes.
A field `Bar[]` of an unknown type, written with count 3 and zero element bytes,
followed by `label = "ab"`, decodes exactly both as
`{"label": "ab", "bars": [{"__dropped__": "Bar"} × 3]}` and as a dropped
`Bar[]` — because a structural element of an unknown class consumes 0 bytes
each. Same consumption, same "exact", different meaning. **What decides it is
the candidate order, not the oracle.** That is why `_candidates` mirrors
`SerializeSingleObject` line for line and why section 6 exists.

**(b) A local `CrpError` escapes the candidate loop.** `Cursor._take`
(tools/crp.py:101-106) raises `CrpError`, not `Undecodable`:

```
read past end: want 5616 bytes at 0x89, have 2739
```

and `_read_field_list` only catches `Undecodable` (tools/body.py:667). So a
candidate that runs off the end of the buffer is *not* treated as a rejectable
branch — it kills the asset even though the next candidate might have been exact.

Reproduced synthetically. Take an `Example.Data` class with one `int32` and add
it to the index, then build a 46-byte payload whose single field is
`Example.Data[]` with an array count of 1 and **no element bytes**:

```
00 0a "TestThing" 05 "probe"  01 00 00 00  00  0d "Example.Data[]"  04 "data"  01 00 00 00
|            header           |  count=1   |isNull|      type      |   name   | array len |
```

The reader picks the `array` candidate with a `structural` element, reads the
count, and the first element's field-count probe runs off the end:

```
CrpError: read past end: want 4 bytes at 0x2e, have 0
```

Pass the same bytes to the *unmodified* index — where `Example.Data` is unknown,
so the only candidate is a dropped `Example.Data[]` — and it decodes exactly as
`{'data': [{'__dropped__': 'Example.Data'}]}`. Adding a correct type entry can
therefore turn a working asset into a fatal one, which is the sharp edge: the
`CrpError` from `Cursor._take` escapes the candidate loop, so the `none` fallback
is never tried. In practice this is what happens with a truncated or mis-sliced
payload, and it is why `dump_package` refuses rather than pretending
(`tools/dump.py:216-219`).

**(c) `RecursionError` is not a `CrpError`.** A self-nesting type grows a
`_read_field_list` frame per level. Synthetically (a `Lane` with one `Lane`
field), 300 levels raise `CrpError` from `read past end`, and at ~350 levels
Python raises `RecursionError` — which `decode_all`'s `except CrpError`
(tools/decode.py:60) does **not** catch, so the whole dump aborts rather than
reporting one asset. Real data peaks at depth 33, so this is a synthetic-only
risk, but it is the one place where "backtrack and try another" stops being
graceful.

**(d) A missing custom layout silently loses the rest of the body.** Delete the
`"ModInfo": ["str", "u64"]` row (tools/body.py:394) from `CUSTOM_LAYOUTS` and
decode the 8-Car. `ModInfo[]` then has candidates
`[array/structural, array/none, none]` instead of the single `array/custom`, and
the structural element is tried first. `read_fields` rejects it with
`ModInfo: implausible field count 1819170062` (once per affected asset, 4 raises
in all); the next candidate, a dropped element, then consumes only the count and
leaves the two values behind, which the end-of-body check reports. **4 of 56
assets fail**, all four `CustomAssetMetaData`:

```
CrpError: CustomAssetMetaData 'GO MP36 Classic 8-Car_trailer0': decoded 860 of 2578 bytes (1718 unread)
CrpError: CustomAssetMetaData 'GO MP36 Classic 8-Car':          decoded 1162 of 2880 bytes (1718 unread)
```

1718 unread bytes on all four — the trailing bytes of the `mods` array, i.e.
everything after the first wrong branch. Note the direction of the tell: the
index says `ModInfo` is a known structural class, so the structural candidate
*is* offered, and it *does* start plausibly. Two values written by a custom
serializer look like a field count until the count guard rejects them. That is
the case section 6 walks through.

## 5.5 What the design buys

`dump_package` either produces a complete dump or raises with the offending
asset names (tools/dump.py:216-219). There is no partially-decoded tree on disk.
The reason that is safe is that the payload length is known from the container
index, so "consumed exactly" is an oracle and not a hope — and the reason it is
*cheap* is that the candidate list is short, ordered by the writer's own
priority, and the rewind is a pointer assignment.

## 5.6 Reproducing the numbers

```python
import sys, tempfile, time, statistics, tracemalloc
sys.path.insert(0, 'tools')
import crp, decode, body, dump, typeindex

idx = typeindex.TypeIndex.load('cs1types.json')
P = (r"C:\Users\dev01\Downloads\New folder\steamapps\workshop\content"
     r"\255710\1757945945\GO MP36 Classic 8-Car.crp")

# full dump time (median of 3)
ts = []
for _ in range(3):
    d = tempfile.mkdtemp(); t = time.perf_counter()
    dump.dump_package(P, d, idx); ts.append(time.perf_counter() - t)
print('median ms', round(statistics.median(ts) * 1000))

# decode only
pkg = crp.CrpPackage.from_file(P)
ts = []
for _ in range(7):
    t = time.perf_counter(); decode.decode_all(pkg, idx); ts.append(time.perf_counter() - t)
print('decode median ms', round(statistics.median(ts) * 1000))

# worst-first inversion: this is failure mode (a)
orig = body._candidates
body._candidates = lambda d, f, i, v: list(reversed(orig(d, f, i, v)))
print('failures', len(decode.decode_all(pkg, idx)['failures']))
body._candidates = orig

# missing custom layout: this is failure mode (d)
saved = body.CUSTOM_LAYOUTS.pop('ModInfo')
try:
    r = decode.decode_all(pkg, idx)
    print('failures', len(r['failures']), r['failures'])
finally:
    body.CUSTOM_LAYOUTS['ModInfo'] = saved
```

`tests/test_dump_doc_c.py` pins the claims that can be pinned cheaply: the
candidate priority, the worst-first inversion count (44 decoded / 12 failed,
11 by exactness + 1 by `read past end`), the `ModInfo` casualty count, a guard
rejecting with `Undecodable`, and a generous bound on the dump time.
