# The Cities: Skylines `.crp` binary format

Reverse-engineered from the shipped game assemblies. Every statement below names
the decompiled source it comes from; nothing here is guessed.

Assemblies read (all under
`C:\Program Files (x86)\Steam\steamapps\common\Cities_Skylines\Cities_Data\Managed`):

| assembly | namespace | what it owns |
| --- | --- | --- |
| `ColossalManaged.dll` | `ColossalFramework.Packaging` | the container, the writer, the reader, the reflection-driven body |
| `Assembly-CSharp.dll` | global | `PackageHelper` — the 47-type custom serializer that overrides the body layout for game types |

The decompiled trees used throughout are
`C:\Users\dev01\projects\cs1crp\decomp\ColossalManaged` and
`C:\Users\dev01\projects\cs1crp\decomp\Assembly-CSharp`.

---

## 1. Container

`Package.Write(PackageWriter)` / `Package.Read(PackageReader)`.

```
char[4] magic            = 'C','R','A','P'         ("CRAP"; uint32 LE = 0x50415243)
uint16  version         = 6 for every asset published in the last decade
string  packageName     (7-bit length prefix + UTF-8)
string  packageAuthor   (SimpleAES-encrypted when non-empty, else "")
uint32  packageVersion
string  mainAssetName
int32   assetCount
int64   dataStartOffset             absolute file offset of the payload region
assetCount x {
    string  assetName
    string  checksum              32 hex chars, MD5 of the payload bytes
    int32   assetType             a Package.AssetType id, remapped if version < 2
    int64   offset                relative to dataStartOffset (writer stores a running
                                  sum of sizes; reader adds dataStartOffset + dataOffset)
    int64   size                  payload length in bytes
}
```

* Source: `Package.Save` (writer, `Package.cs:1157-1200`) and
  `Package.ReadIndexTable` (`Package.cs:1025-1067`). `packageIdentifier` is declared
  `new char[4] { 'C','R','A','P' }` at `Package.cs:577` and written with
  `binaryWriter.Write(char[])`; `ValidateID` (`Package.cs:1075-1084`) rejects anything
  else with `BadImageFormatException("Package is not recognized")`.
* **There is no `fileLength` field and magic is not `0x43525031`.** Both claims were
  wrong in an earlier revision of this document. `ReadChars(4)` then
  `ReadUInt16()` is the whole of the magic+version prefix, so a parser that reads an
  int64 "fileLength" at offset 4 consumes the version byte and the first six bytes of
  `packageName` (for the 8-Car package: `i64@4 = 4122822495043190790`).
* A `string` is "7-bit encoded length prefix, then UTF-8": `PackageWriter.Write(string)`
  chains `Write7BitEncodedInt(byteLength)` into `Write(byte[])`. Lengths < 128 are a
  single byte, which is why every small string in a hex dump starts with its own
  length. `PackageReader.ReadString` mirrors it. **A null string writes length 0 and
  reads back as `string.Empty`, not `null`** — the format cannot distinguish them.
* `checksum` is the MD5 of the payload, lowercase hex, validated by
  `Package.Asset.Refresh`/`Instantiate`. It is therefore a free integrity oracle for
  any parser: `md5(payload) == checksum` proves the offsets and sizes were parsed right.
* `assetType` is one of the `Package.AssetType` values (`Package.AssetType` static
  fields in `ColossalManaged`), e.g. `StaticMesh`, `Material`, `Object`,
  `CustomAssetMetaData`, `Texture`, `Shader`. It is a *category*, not a CLR type: the
  actual CLR type is the first field of the payload (§2).
* The **index-entry field order is name, checksum, type, offset, size** — not
  name/type/checksum/size/offset.

Reading order matters: the count comes **before** `dataStartOffset`. A parser that
reads `dataStartOffset` first lands 4 bytes early: it consumes the u32 `assetCount`
plus the low half of the real i64, giving `0x1ad100000038` where 6865 (`0x1ad1`) was
meant, and every asset offset downstream inherits the error.

Worked bytes for `GO MP36 Classic 8-Car.crp` (15409185 bytes) — asserted by
`tests/test_crp.py:433-439`:

```
0000  43 52 41 50            'CRAP'
0004  06 00                  version = 6
0006  0a "1757945945"        packageName, len 10
0011  00                     packageAuthor, empty
0012  00 00 00 00            packageVersion = 0
0016  15 "GO MP36 Classic 8-Car"   mainAssetName, len 21
002c  38 00 00 00            assetCount = 56
0030  d1 1a 00 00 00 00 00 00   dataStartOffset = 6865
```

## 2. Payload header

Every payload begins with `AssetSerializer.SerializeHeader`. There are two overloads
and they are not interchangeable:

```
SerializeHeader(string name, object obj, PackageWriter w)   // 3 fields, whole assets
    bool32  isNull        (1 = null, nothing follows)
    string  typeName      AssemblyQualifiedName of obj.GetType()
    string  name

SerializeHeader(object obj, PackageWriter w)                // 2 fields, GameObject components
    bool32  isNull
    string  typeName
```

| where | overload | body starts with |
| --- | --- | --- |
| top level of an asset (`PackageDeserializer.Deserialize`) | **2-field** | `DeserializeGameObject/Mesh/Material/Texture/ScriptableObject/Object` |
| every component of a GameObject | **2-field** | `DeserializeComponent` |
| every *field* of an object / ScriptableObject / MonoBehaviour | **3-field** | the field value |

The 2-field form at top level is easy to get wrong: the object's own name is not in
the header, it is the first `ReadString()` *inside* the body. Using the 3-field form
here consumes the name as the type and desynchronises everything downstream — the
symptom is a GameObject whose `tag` is binary garbage and whose component count is
around 1.7 billion.

`typeName` is resolved with `Type.GetType`, which needs the assembly-qualified form
(e.g. `UnityEngine.Mesh, UnityEngine, Version=0.0.0.0, Culture=neutral,
PublicKeyToken=null`). `PackageDeserializer.ResolveLegacyTypeHandler` rewrites four
legacy `LoadSavePanel`-era names; `PackageHelper.ResolveLegacyTypeHandler` is the
implementation, and `PackageHelper.UnknownTypeHandler` returns 4 for
`UnlockManager+Milestone` meaning "skip 4 bytes".

## 3. Value layouts — `PackageWriter.WriteUnityType` / `PackageReader.ReadUnityType`

`PackageSerializer.IsUnityType(Type)` is a closed set (verbatim from the assembly):

```
any enum
bool byte int uint long ulong float string
bool[] byte[] int[] float[] string[]
DateTime
Package.Asset
GameObject
Vector2 Vector3 Vector4 Color Color32 Texture2D Matrix4x4 Quaternion
Vector2[] Vector3[] Vector4[] Color[] Matrix4x4[] Quaternion[]
```

Note what is **absent**: `short`/`ushort`/`sbyte` are not writable standalone, and
there is no `long[]`, `uint[]`, `byte[][]`.

Layouts (`PackageWriter`):

| type | bytes |
| --- | --- |
| enum | its underlying width, in the corresponding `ReadInt32`/`ReadByte`/… |
| `bool` | 1 |
| `byte` | 1 |
| `int`, `uint` | 4 |
| `long`, `ulong` | 8 |
| `float` | 4 |
| `string` | 7-bit length, then UTF-8 |
| `DateTime` | a **string**, `ToString("O")` → `2019-03-02T15:04:50.9522492-05:00` |
| `Color` | 4 × float32 (r,g,b,a) |
| `Color32` | 4 bytes |
| `Vector2` / `Vector3` / `Vector4` | 2 / 3 / 4 × float32 |
| `Quaternion` | 4 × float32, stored **x,y,z,w** |
| `Matrix4x4` | **16 × float32 in Unity `mat[i]` column-major order** |
| `BoneWeight` | boneIndex0, weight0, boneIndex1, weight1, boneIndex2, weight2, boneIndex3, weight3 — 4 × (int32, float32) |
| `Package.Asset` | a string (the referenced asset's checksum) |
| `GameObject` | a string (asset checksum) |
| `Texture2D` | `int32 length`, then the PNG bytes |
| any `T[]` in the set | `int32 count`, then `count` × element |

**Arrays are always `int32 count` followed by elements, even byte arrays.** There is
no length-prefix-once optimisation, so a 2048×2048 PNG costs an extra 4 bytes.
`Write(byte[])` writes the count and then the raw bytes (no per-element loop).

## 4. Value dispatch — `PackageSerializer.SerializeSingleObject`

Given a declared field type and a value, exactly one of these happens:

```
ScriptableObject or GameObject subclass   -> write the asset checksum (string)
PackageSerializer.IsUnityType(type)       -> write the inline layout (§3)
otherwise                                 -> write NOTHING
```

The last case is the trap. It logs
`Debug.Log("Unsupported type for serialization: [" + type.Name + "]")` (or
`CODebugBase<InternalLogChannel>.Warn` on the deserialize side) and emits no bytes
at all, yet the *field header* was still written. A `[Serializable]` data class that
is not a `ScriptableObject`, not a `GameObject`, not a Unity type, and not in
`PackageHelper.CustomSerialize` therefore appears in the stream as **a type name and
a field name followed by zero bytes**.

Enums are Unity types, so an enum field burns its underlying width. A field of a
plain `[Serializable]` struct burns nothing. Both look identical until you count
bytes, and that ambiguity is unavoidable from the stream alone — see §7.

## 5. Body layouts

### 5.1 `UnityEngine.GameObject` — `PackageDeserializer.DeserializeGameObject`

```
string  name            (read first, inside the body — not in the header)
string  tag
int32   layer
bool    active
int32   componentCount
componentCount x Component
```

`Component` = 2-field header, then a body chosen by the header's type:

| component type | body |
| --- | --- |
| `Transform` | `Vector3 localPosition`, `Quaternion localRotation`, `Vector3 localScale` |
| `MeshFilter` | 1 × `Package.Asset` (a checksum string) |
| `MeshRenderer` | `int32 n`, then `n` × `Package.Asset` |
| `SkinnedMeshRenderer` | `int32 n`, then `n` × `Package.Asset`, then 1 more `Package.Asset` for the mesh |
| `Animator` | `bool applyRootMotion`, `int32 updateMode`, `int32 cullingMode` |
| any `MonoBehaviour` subclass | see 5.2 |

Anything else throws `InvalidDataException("Unknown type to deserialize " + name)`.

### 5.2 `MonoBehaviour` — `DeserializeMonoBehaviour`

```
int32   fieldCount
fieldCount x {
    bool32  isNull
    string  typeName        3-field header, so a field name follows
    string  fieldName
    -- if typeName ends in `[]`: int32 count, then count × element value
    -- else: the single value, laid out per §3 / §6
}
```

`FindField` resolves by name over `GetField(Instance|Public|NonPublic)`, then falls
back to `[FormerlySerializedAs]` and to `PackageHelper.ResolveLegacyMemberHandler`
(which maps `saveRef` → `assetRef` on the map/save metadata types). A field that
cannot be found logs `Couldn't find field {name} in class {type}` and its value is
**still read** and thrown away — the stream length is unaffected.

### 5.3 `UnityEngine.Mesh` — `DeserializeMesh`. Fixed order, no field names:

```
string      name
Vector3[]   vertices
Color[]     colors            (ALWAYS present, often count 0)
Vector2[]   uv
Vector3[]   normals
Vector4[]   tangents
BoneWeight[] boneWeights
Matrix4x4[] bindposes
int32       subMeshCount
subMeshCount x int32[]  triangles
```

Every array is `int32 count` first, so an empty `colors` is exactly 4 bytes. Triangle
indices are per-submesh, not one flattened buffer.

### 5.4 `UnityEngine.Material` — `DeserializeMaterial`

```
string  name
string  shaderName           e.g. "Custom/Vehicles/Vehicle/Train"
int32   propertyCount
propertyCount x {
    int32 kind
    case 0: string name, Color  value        -- SetColor
    case 1: string name, Vector4 value       -- SetVector
    case 2: string name, float   value       -- SetFloat
    case 3: string name, bool hasValue,
            if !hasValue: Package.Asset -> Texture2D
}
```

### 5.5 `UnityEngine.Texture2D` / `Image` — `DeserializeTexture`

```
string name
bool   linear
int32  anisoLevel        -- version >= 6 only
int32  byteCount
bytes  PNG/encoded payload
```

### 5.6 `ScriptableObject` — `DeserializeScriptableObject`
`string name`, `int32 fieldCount`, then the same field block as 5.2.

### 5.7 Plain `object` — `DeserializeObject` (no custom deserializer)

```
string  name        read and DISCARDED
int32   fieldCount
fieldCount x field block (as 5.2)
```

Note: unlike ScriptableObject, `DeserializeObject` throws this name away.

## 6. Custom serializer — `PackageHelper`

`Starter.Awake` installs the hooks once, before anything is loaded:

```
PackageSerializer.SetCustomSerializer(PackageHelper.CustomSerialize);
PackageDeserializer.SetCustomDeserializer(PackageHelper.CustomDeserialize);
PackageDeserializer.SetUnknownTypeHandler(PackageHelper.UnknownTypeHandler);
PackageDeserializer.SetResolveLegacyTypeHandler(...);
PackageDeserializer.SetResolveLegacyMemberHandler(...);
```

`CustomSerialize`/`CustomDeserialize` are a hand-written `if` chain over 47 types.
**This is the reason a naive reflection parser fails on real workshop content.** For
a type in this table the body is *not* closed over its fields; it is a
positional sequence of values with no field names, and often with values promoted
or converted. `ModInfo`, for example, is written as `(string modName, uint64
modWorkshopID)` with no headers, which is why a `mods` field in a 2019 asset appears
as a bare `int32 count` followed by a string and eight `0xFF` bytes.

The 47 types and their exact deserialize sequences (`p.version` is the container
version, `p` is the package):

| type | sequence |
| --- | --- |
| `TransportInfo` | `string` prefab name |
| `ItemClass` | `string` class name |
| `BuildingInfo.Prop` | `string prop`, `string tree`, `Vector3`, `float angle`, `int32 probability`, `bool fixedHeight` |
| `ParadeGroupInfo.Prop` | `string prop`, `Vector3`, `float angle` |
| `ParadeGroupInfo.Performer` | `string citizen`, `Vector3`, `float angle`, `string propName` |
| `ParadeGroupInfo.Vehicle` | `string vehicle`, `Vector3`, `float angle` |
| `RaceEventAI.TierInfo` | `int32 maxParticipants`, `int32 prizePool` |
| `CitizenColors.ColorSet` | `string name`, `ReadArray<Color>` → `int32 n`, `n × Color` |
| `PropInfo.Variation` | `string prop`, `int32 probability` |
| `TreeInfo.Variation` | `string tree`, `int32 probability` |
| `BuildingInfo.PathInfo` | `string net`, `Vector3[] nodes`, `Vector3[] curveTargets`, `bool invertSegments`, `float maxSnapDistance`, *(v≥5)* `bool[] forbidLaneConnection`, `int32[] trafficLights`, `bool[] yieldSigns`, *(v≥11)* `bool isInvertible`, `bool isUpgradeable` |
| `MessageInfo` | 4 × `string` (empty → null) |
| `AudioInfo` | **nothing** — `return null` |
| `ModInfo` | `string modName`, `uint64 modWorkshopID` |
| `DisasterProperties.DisasterSettings` | `string disasterName`, `int32 randomProbability` |
| `UITextureAtlas` | `string name`, *(v≤3: `int32 w`,`int32 h`,`Color[]`)* else `byte[]` PNG, `string shader`, `int32 padding`, `int32 spriteCount`, then per sprite: 4 × `float` rect, `string name` |
| `VehicleInfo.Effect` | `string effect`, `int32 parkedForbidden`, `int32 parkedRequired`, `int32 vehicleForbidden`, `int32 vehicleRequired`, *(v≥10)* `int32 vehicleForbidden2`, `int32 vehicleRequired2` |
| `VehicleInfo.VehicleDoor` | `int32 doorType`, `Vector3 location` |
| `VehicleInfo.VehicleTrailer` | `string info`, `int32 probability`, `int32 invertProbability` |
| `NetInfo` | `string name` |
| `BuildingInfo.MeshInfo` | `string checksum`, `int32 flagsForbidden`, `int32 flagsRequired`, *(v≥9)* `int32 flagsRequired2`, `Vector3 position`, `float angle` |
| `VehicleInfo.MeshInfo` | `string checksum`, `int32 vehicleForbidden`, `int32 vehicleRequired`, `int32 parkedForbidden`, `int32 parkedRequired` — **note the order differs from `BuildingInfo.MeshInfo`** |
| `Building.Flags`, `Building.Flags2`, `Vehicle.Flags`, `VehicleParked.Flags`, `NetNode.Flags`, `NetNode.Flags2`, `VehicleInfo.VehicleCategoryPart1/2`, `SteamHelper.ModderPackBitMask` | `int32` |
| `DepotAI.SpawnPoint` | `Vector3 position`, `Vector3 target` |
| `BuildingAI.SpawnPoint` | `Vector3 position`, `Vector3 target`, `int32 categoryPart1`, `int32 categoryPart2` |
| `PropInfo.Effect` | `string effect`, `Vector3 position`, `Vector3 direction` |
| `BuildingInfo.SubInfo` | `string building`, `Vector3 position`, `float angle`, `bool fixedHeight` |
| `PropInfo.ParkingSpace` | `Vector3 position`, `Vector3 direction`, `Vector3 size` |
| `PropInfo.SpecialPlace` | `int32 flags`, `Vector3 position`, `Vector3 direction` |
| `NetInfo.Lane` | `float position`, `float width`, `float verticalOffset`, `float stopOffset`, `float speedLimit`, `int32 direction`, `int32 laneType`, `int32 vehicleType`, `int32 stopType`, **`NetLaneProps`** (recursive), `bool allowConnect`, `bool useTerrainHeight`, `bool centerPlatform`, `bool elevated`, *(v≥9)* `int32 categoryPart1`, `int32 categoryPart2` |
| `NetLaneProps` | `int32 count`, then `count × NetLaneProps.Prop` |
| `NetLaneProps.Prop` | 7 × `int32` (flagsRequired, flagsForbidden, startFlagsRequired, startFlagsForbidden, endFlagsRequired, endFlagsForbidden, colorMode), `string prop`, `string tree`, `Vector3 position`, `float angle`, `float segmentOffset`, `float repeatDistance`, `float minLength`, `float cornerAngle`, `int32 probability`, *(v≥8)* `bool upgradable`, *(v≥9)* 4 × `int32` flags2 |
| `NetInfo.Segment` | 4 × `string` (mesh, material, lodMesh, lodMaterial checksums), 4 × `int32` flags, *(v≥11)* 4 × `int32` flags2, `bool emptyTransparent`, `bool disableBendNodes` |
| `NetInfo.Node` | 4 × `string` checksums, `int32 flagsRequired`, `int32 flagsForbidden`, `int32 connectGroup`, `bool directConnect`, `bool emptyTransparent`, *(v≥9)* `int32 flagsRequired2`, `int32 flagsForbidden2`, `string[] tagsRequired`, `string[] tagsForbidden`, `bool forbidAnyTags`, `byte minSameTags`, `byte maxSameTags`, `byte minOtherTags`, `byte maxOtherTags` |
| `BuildingInfo` | `string name` |
| `Dictionary<string, byte[]>` | `int32 count`, then per entry: `string key`, `int32 len`, `bytes` |
| `PropInfo` | `string name` |
| `CitizenInfo` | `string name` |
| `VehicleInfo` | `string name` |

Version-gated branches appear in ten of the rows above. A parser that ignores them
decodes fine for its own version and then fails on an older workshop file — which is
exactly the case this pack is.

## 7. Why a byte-exact parser needs backtracking

The stream is ambiguous in one specific way: an enum field and a dropped
`[Serializable]` class field are both `(isNull=false, typeName, fieldName)` with no
way to tell from the stream whether bytes follow. The type index answers that *for
the installed assemblies*, but a `.crp` written by an older CS1 build may disagree
with them. This pack is a concrete example: `CustomAssetMetaData.mods` is written as
`ModInfo[]`, and `ModInfo` has since lost `[Serializable]` — so relative to today's
assembly it would be "dropped", yet the bytes show a structural array.

The resolver therefore:

1. derives per-field candidate interpretations from the type index, most likely
   first (custom-serializer layout → structural → dropped);
2. rewinds the cursor and tries the next candidate when one fails;
3. accepts a parse only if it consumes the payload **exactly**.

The payload length is known from the container index, so "exactly" is a real
oracle, not a hope. The consequence is that the dump is either complete and correct
or explicitly reported as undecodable with the offending field named — never
silently half-decoded.

## 8. Gotchas that cost hours

* The 2-field vs 3-field `SerializeHeader` overloads. Top level and components use
  **2**; fields use **3**.
* `assetCount` is read before `dataStartOffset` in the index. Wrong order ⇒ a
  `dataStartOffset` around 0x1ad100000038.
* `int32` count on *every* array, including `byte[]`.
* `Matrix4x4` is 16 floats in column-major `mat[i]` order, `Quaternion` is x,y,z,w,
  `Color` is 4 floats but `Color32` is 4 bytes.
* `Mesh` always carries `colors`, even when empty (4 bytes).
* `DeserializeObject` discards the object name; `DeserializeScriptableObject` keeps it.
* A `MonoBehaviour` field whose name no longer exists is still read, so "field not
  found" errors in `output_log.txt` do not shift the stream.
* `ModInfo` writes a `uint64` workshop id, so a mod whose id does not fit is written
  as all-ones and cannot be recovered. Nine `UnlimitedMoney` entries with
  `0xFFFFFFFFFFFFFFFF` in this pack are that, not corruption.
* Version gates: v≥5, v≥8, v≥9, v≥10, v≥11, v≥12 all appear in §6.
