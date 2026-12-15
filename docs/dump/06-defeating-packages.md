# 6. When a package defeats you: recovering a missing type

Sections 5.2-5.4 established the shape of the problem: `_candidates` can only
offer interpretations the type index knows about. When a package contains a type
that `cs1types.json` does not describe — or describes wrongly for the build that
wrote the file — the reader is not confused, it is *short of options*. The
symptom is a specific `CrpError` and the fix is a specific edit.

## 6.1 The symptom

Three distinct messages, and they mean different things.

**The type is missing or mis-described, and a guard rejected every branch:**

```
CrpError: CustomAssetMetaData 'GO MP36 Classic 8-Car_trailer0': decoded 860 of 2578 bytes (1718 unread)
```

The number that matters is `unread`. This is the end-of-body exactness check
(`tools/body.py:910-915`), so it says the body *ran out of interpretations* —
not "ran out of bytes". Removing the `"ModInfo": ["str", "u64"]` row from
`CUSTOM_LAYOUTS` (tools/body.py:394) reproduces it exactly: 4 of 56 assets fail,
all `CustomAssetMetaData`, each with 1718 unread bytes (see
`docs/dump/05-backtracking.md` §5.4(d)).

**A guard fired, and the rejected message names the type:**

```
Undecodable: ModInfo: implausible field count 1819170062
```

This is `read_fields`' range check (tools/body.py:630-631) rejecting the
"structural" attempt. `1819170062` is `0x6C6E550E`, the first four bytes of the
string `"UnlimitedMoney"` read as an int32 — the value the *next* field's length
prefix looks like. It appears in the `last error:` tail of the final
`CrpError`, so grep for `implausible field count` and read the type name before
the colon.

**The wrong reader for the whole payload:**

```
Undecodable: implausible field count -2130772477
```

Measured on `GO MP36 Classic 8-Car_Locale` (221 bytes), whose payload starts
`00 00 00 03 fe fe 80 00`: the reflection reader takes the first `00` as
`isNull = false`, the next two `00` bytes as an empty type and an empty name,
and then the int32 at byte 3 — `03 fe fe 80` — as a field count, i.e.
`-2130772477`. Those bytes are the `DataSerializer` big-endian version word
`00 00 00 03` split by the reflection header, followed by the `0xFE 0xFE`
marker that opens its object stream. It means the payload is a Locale stream
being read by the wrong reader. No type index is missing; `decode_asset` picks
the reader by asset type (tools/decode.py:37, 44-50) and this is the check that
says it picked wrong.

## 6.2 Recover the type definition

You need the field list **in write order** with each field's write category:
`inline` bytes, `assetref` (a checksum string), `enum` (its underlying width), or
`none` (zero bytes). Two tools produce that. Both are already on this machine.

### Route A: `ilspycmd` (works here today)

`ilspycmd` is a .NET global tool, and it is the route that actually runs:

```
C:\Users\dev01\bin\ilspycmd.exe    (9.1.0.7988)
```

On this repo's own `tools/typeindex`, `dotnet --list-runtimes` tops out at
`Microsoft.NETCore.App 9.0.7` and the SDK is 9.0.302, which is enough for both
`ilspycmd` and the index builder.

List candidate type names first — you usually know the short name from the
error, and need the namespace:

```
ilspycmd -l c "C:\Program Files (x86)\Steam\steamapps\common\Cities_Skylines\Cities_Data\Managed\ColossalManaged.dll"
```

Then decompile the one type:

```
ilspycmd -t ColossalFramework.Packaging.PackageSerializer ^
  "C:\Program Files (x86)\Steam\steamapps\common\Cities_Skylines\Cities_Data\Managed\ColossalManaged.dll"
```

Verified output on this machine starts `using System; … public static class
PackageSerializer`. Useful switches: `-il` for IL (when the C# is ambiguous
about read/write order), `-r <dir>` to resolve references, `-o <dir>` to write
files instead of stdout, `--disable-updatecheck` in a loop.

**What to look for.** For a type that goes through the reflection path, match the
**field declaration order** in the decompiled class — `PackageSerializer`
serializes fields in the order
`Type.GetFields()` returns, which is declaration order in practice. For a type
with a custom serializer, do not guess from the class: find its
`PackageHelper.CustomSerialize` branch and read the `w.Write(...)` calls in
order. That is exactly how `ModInfo` was pinned:

```
decomp/Assembly-CSharp/PackageHelper.cs:132-138
    if (type == typeof(ModInfo))
    {
        ModInfo modInfo = (ModInfo)o;
        w.Write(modInfo.modName);
        w.Write(modInfo.modWorkshopID);
        return true;
    }
```

⇒ `"ModInfo": ["str", "u64"]` (tools/body.py:394), even though the type index
correctly reports `ModInfo` as an ordinary class with those same two fields. The
custom serializer is why the *structural* path is wrong: the writer does not emit
a field-count/field-header block for it, it emits the two bare values.

### Route B: dnSpy MCP headless (the intended route; needs .NET 10 here)

The MCP server is already extracted at

```
C:\Users\dev01\Downloads\New folder\steamapps\workshop\content\255710\1757945945\dnspy-mcp-headless\dnspy-mcp-headless.exe
```

It is the richer tool: it keeps the assembly loaded and answers structured
queries, so recovering five types from one DLL is five calls instead of five
process launches. It is a stdio MCP server (`--load <dll>` / `-l` to preload,
`--config`/`-c`, `--help`/`-h`; see `dnSpy.MCP.Headless.CliOptions`). Its tool
names are the snake_case of the method names
(`ToolRegistry.ToSnakeCase`, e.g. `LoadAssembly` → `load_assembly`), and
parameter names are snake_cased with aliases (`typeFullName` also accepted as
`type_name`, `typeName`, `type`, `fullTypeName`).

The three tools that matter for this job, with their own descriptions:

| MCP tool | signature | description |
|---|---|---|
| `load_assembly` | `LoadAssembly(path)` | "Load a .NET DLL/EXE into dnSpy by absolute path. Returns the assembly name and type count on success. Use list_loaded_assemblies to verify." |
| `get_type_members` | `GetTypeMembers(typeFullName, memberType="all")` | "List all members of a type (fields, properties, methods, events). Optionally filter by member type." (`memberType` ∈ `fields`/`properties`/`methods`/`events`/`all`) |
| `decompile_type` | `DecompileType(typeFullName)` | "Decompile an entire type (all members) to C# code." |

A session is therefore: `load_assembly` the DLL (or start with `--load`),
`get_type_members {type_full_name, member_type:"fields"}` to get the ordered
field list, and `decompile_type` when you need the serializer branch rather than
the class.

**It does not run on this machine as shipped.** Executing it prints:

```
You must install or update .NET to run this application.
App: …\dnspy-mcp-headless.exe
Architecture: x64
Framework: 'Microsoft.NETCore.App', version '10.0.0' (x64)
```

`dnspy-mcp-headless.runtimeconfig.json` pins `tfm net10.0` /
`Microsoft.NETCore.App 10.0.0` with `rollForward: LatestMajor`, but the folder
ships a framework-dependent build only — `runtimes/win` carries native bits, not
a self-contained runtime — and this machine's `dotnet --list-runtimes` tops out
at `Microsoft.NETCore.App 9.0.7`, so `DOTNET_ROLL_FORWARD=Major` does not save
it either. Install the .NET 10 runtime and it starts working; until then use
route A, which produces the same answers.

### Reading the result into a category

Whatever the route, the mapping from the decompiled write call to the JSON is
mechanical:

| the writer does | `value` | `detail` | `array` |
|---|---|---|---|
| `w.Write(string)` | `inline` | `System.String` | `false` |
| `w.Write(int)`/`long`/`ulong`/`float`/`bool` | `inline` | `System.Int32` / `System.UInt64` / … | `false` |
| `WriteUnityType(value)` where the type is an enum | `enum` | the **underlying width**, `I32` etc. | `false` |
| `w.Write(package.AddAsset(...))` — a Unity object reference | `assetref` | `null` | `false` |
| an array: `int32 count` then the elements | `array:<element value>` | the element's **detail**, not its type | `true` |
| a `[Serializable]` class | `inline`… **or** `none` if the serializer drops it | the type | `false` |

The `detail` column is not uniformly "the type name", and that asymmetry is in
the generator rather than an accident: `ClassifyValue`
(`tools/typeindex/Program.cs:240-272`) returns the enum's width and `null` for a
Unity object reference, and for an array it returns the *element's*
`(category, detail)` pair (`:244-249`).

That last row is the one to be careful about: `serializable` in a class entry is
**not** load-bearing — all 9,807 class entries in the shipped file carry
`"serializable": false`, so `TypeIndex.is_structural` decides from `kind`,
`unityObject` and `classify` instead (tools/typeindex.py:120-137). Do not try to
"fix" a type by setting `serializable: true`; change `value` on the *field*, or
add a `CUSTOM_LAYOUTS` row if the writer used a custom serializer.

## 6.3 Extend `cs1types.json` — the exact JSON shape

The file is one flat object of type name → entry, plus provenance:

```json
{
  "source": "C:\\Program Files (x86)\\Steam\\steamapps\\common\\Cities_Skylines\\Cities_Data\\Managed",
  "generatedUtc": "2026-12-12T06:51:54.7252655Z",
  "assemblies": ["Assembly-CSharp-firstpass", "Assembly-CSharp", "ColossalManaged", "…"],
  "warningCount": 0,
  "warnings": [],
  "types": { "…": { } }
}
```

Written by `tools/typeindex/Program.cs:162-170` with
`JsonSerializerOptions { WriteIndented = false }`, so the file is one long line —
edit it with a script, not by hand in an editor that will reflow 2.2 MB.

### A class entry

This is the real `ModInfo` entry, verbatim from the shipped `cs1types.json`:

```json
"ModInfo": {
  "kind": "class",
  "unityObject": false,
  "serializable": false,
  "fields": [
    { "name": "modName",       "type": "System.String",   "value": "inline",
      "detail": "System.String",   "array": false },
    { "name": "modWorkshopID", "type": "System.UInt64",   "value": "inline",
      "detail": "System.UInt64",   "array": false }
  ]
}
```

An array field keeps the same keys and changes `value` to `array:<element
category>` with `array: true`. This is `CustomAssetMetaData`'s tag list, verbatim:

```json
{ "name": "steamTags", "type": "System.String[]", "value": "array:inline",
  "detail": "System.String", "array": true }
```

`detail` here is the *element's* detail, which for `array:inline` happens to be
the element type — but `array:enum` carries the width (`"detail": "I32"` for
`m_allowedPolicies`) and `array:assetref` carries `null`. The categories that
actually occur in the shipped file, with counts: `inline` 6275, `enum` 649,
`array:inline` 325, `assetref` 85, `array:assetref` 17, `array:enum` 12,
`array:array:inline` 3. `none` does not occur — no field in the index was
classified as dropped.

Field keys, all of them, exactly:

* `name` — the field name as it appears in the stream.
* `type` — the declared type, arrays spelled `T[]`.
* `value` — the write category: `inline` | `assetref` | `enum` | `none` |
  `array:<one of those>`.
* `detail` — for `inline`, the concrete type that determines the width; for
  `enum`, the underlying width (`I32`); for `assetref`, `null`; for `none`, the
  type name; for arrays, whatever the *element* classifies to.
* `array` — `true` for a `T[]`.

`detail` may be JSON `null`, and `TypeIndex.fields` reads it as
`f.get("detail") or ""` (tools/typeindex.py:139-159), so a `null` detail is not
an error — it just means nothing downstream needs a concrete type name.

### An enum entry

```json
"VehicleInfo+VehicleType": {
  "kind": "enum",
  "enum": {
    "underlying": "I32",
    "values": ["None", "Car", "Metro", "Train", "Ship", "Plane", "…"]
  }
}
```

An enum entry has no `unityObject`, no `serializable` and no `fields` — the
reader only ever asks it for `underlying` and `values` (tools/typeindex.py:98-114).

`underlying` must be one of `U8`/`I8`/`I16`/`U16`/`I32`/`U32`/`I64`/`U64` — the
keys of `ENUM_READERS` (tools/body.py:100-109), which `read_value` looks up
(tools/body.py:745-747); a width it does not know raises
`Undecodable("<field>: no reader for enum width <width>")`. `values` is the
enum member names in declaration order, used only for naming a decoded value.

### Nested type names use `+`, not `/`

`Program.cs:182` is `string Normalize(string name) => name.Replace('/', '+');`,
so `ColossalFramework.Importers.Image+BufferFileFormat` is the key. Writing the
IL spelling with `/` silently produces a key nothing will ever look up.

## 6.4 The commands you would actually run

### Regenerate the whole index (preferred when you have the right assemblies)

```
cd <repo root>
dotnet build tools/typeindex -v q
dotnet run --no-build --project tools/typeindex -- ^
  "C:\Program Files (x86)\Steam\steamapps\common\Cities_Skylines\Cities_Data\Managed" ^
  cs1types.json
```

Verified on this machine, writing to a scratch path:

```
wrote 11178 types from 18 assemblies -> C:\Users\dev01\AppData\Local\Temp\idx_check.json
warnings: 0
```

so re-running against the installed game reproduces the shipped index's type
count exactly. This is a Mono.Cecil metadata pass, not a decompile: it reports
`type`, `value`, `detail`, `array` per field using the same
`ClassifyValue`/`InheritsUnityObject` rules the reader relies on
(`tools/typeindex/Program.cs:129-158`, `253-258`). The `csproj` targets `net9.0`
and this machine has the 9.0 SDK, so it builds.

**This will not fix a type whose *bytes* no longer match the installed
assemblies.** That is the `ModInfo` case above: the metadata says "two inline
fields", the bytes say "two inline fields" — and both are true, but the writer
reached them through a custom serializer that the index does not model.

### Add or override one type by hand

```python
import json
path = 'cs1types.json'
d = json.load(open(path, encoding='utf-8'))

NAME = 'Example.Data'          # the type name from the error, `+` for nesting
d['types'][NAME] = {
    "kind": "class", "unityObject": False, "serializable": False,
    "fields": [
        {"name": "count", "type": "System.Int32",
         "value": "inline", "detail": "System.Int32", "array": False},
    ],
}
json.dump(d, open(path, 'w', encoding='utf-8'), separators=(',', ':'))
```

`separators=(',', ':')` matches `WriteIndented = false`, so the diff stays one
line and stays small. Then confirm the reader noticed — this is the check that
proves the edit did something, before you re-dump 15 MB:

```python
import sys; sys.path.insert(0, 'tools')
import body, typeindex
idx = typeindex.TypeIndex.load('cs1types.json')
print(idx.describe('Example.Data') is not None)
print(idx.is_structural('Example.Data'))
print([(s.category, s.detail) for s in body._candidates('Example.Data', 'x', idx, 6)])
```

Measured behaviour of exactly this edit on a copy of the shipped index: before,
`is_structural('Example.Data')` is `False` and the candidates are
`[('none', 'Example.Data')]`; after, it is `True` and the candidates are
`[('structural', 'Example.Data'), ('none', 'Example.Data')]`. One JSON entry is
enough to make the reader parse the type structurally — provided the writer
really did write it that way.

### Add a custom-serializer layout instead

If the writer reached the type through `PackageHelper.CustomSerialize`, no JSON
entry will help — you need a row in `CUSTOM_LAYOUTS` (tools/body.py:378-400):

```python
"ModInfo": ["str", "u64"],
```

The complete token set is in `_read_token` (tools/body.py:562-613): `str`,
`csum` (asset reference), `i32`, `u64`, `u8`, `bool`, `f32`, `vec2`, `vec3`,
`vec4`, `netlaneprops`, `array:<element>`, `png_bytes`, `region_name`, `color`,
`kv_bytes`, `netlane_prop`. Version gates are tuples —
`("gate", "version>=12", then_tokens, else_tokens)` — which is how
`"VehicleInfo": ["str"],  # only reads when version >= 12` is expressed
(tools/body.py:386, `_read_tokens` at tools/body.py:551-559). A layout of `None`
means "the writer wrote nothing" (`"AudioInfo": None`, tools/body.py:387).

An unknown token raises `Undecodable(f"{owner}: unknown layout token {token!r}")`
(tools/body.py:613), so a typo behaves as "this candidate failed" rather than
silently consuming nothing.

### Then re-dump

```
python -c "import sys; sys.path.insert(0,'tools'); import dump, typeindex; \
  print(dump.dump_package(r'…\GO MP36 Classic 8-Car.crp', 'out', \
        typeindex.TypeIndex.load('cs1types.json')))"
```

`dump_package` raises if *anything* still fails (tools/dump.py:216-219), so a
return value is the success signal. Assert the file count did not change, not
just that the run succeeded — the failure mode in 6.1(d) loses 1,718 bytes per
affected asset without changing the 56-asset count.

## 6.5 The checklist

1. Get the largest `unread` count from the `CrpError`; that asset is your test
   case. One asset is enough — the same type will appear in all of them.
2. Grep the `last error:` tail for `implausible field count <n>`; the type name
   before the colon is the suspect.
3. `ilspycmd -t` it (or `load_assembly` + `get_type_members` if `.NET 10` is
   installed). Find the `PackageHelper.CustomSerialize` branch first — a custom
   serializer overrides the class definition, so reading the class alone is how
   you end up with `ModInfo` mapped structurally.
4. Add a `CUSTOM_LAYOUTS` row for a custom-serialized type; add a JSON `types`
   entry for a plain one.
5. Check `is_structural` / `_candidates` before re-dumping.
6. Re-dump, then confirm the asset *count* and the texture *count* as well as
   the exit status.

`tests/test_dump_doc_c.py` pins the checkable parts of this section: the
`ModInfo` layout row, its token pair, the JSON entry shape, and the fact that one
hand-added entry flips `is_structural` and the candidate list.
