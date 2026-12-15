# CS1 → CS2 train port: what was established, and why the `.cok` route is being re-evaluated

Status: **partial notes**, written mid-investigation. Everything below is verified
against the installed assemblies or the shipping reference pack unless marked
otherwise.

## 1. The CS1 side is done

All three MP36 workshop packages decode **56/56 assets, zero failures**, byte-exactly:

| package | assets | decoded | failures |
|---|---|---|---|
| `GO MP36 Classic 8-Car.crp` | 56 | 56 | 0 |
| `GO MP36 Classic 10-Car.crp` | 56 | 56 | 0 |
| `GO MP36 Classic 12-Car.crp` | 56 | 56 | 0 |

The decoder requires `consumed == payload.length` for every asset, and the
container index carries an MD5 per payload, so "decoded" is proof rather than a
hope. See `tools/crp.py`, `tools/body.py`, `tools/dataserializer.py`,
`tools/decode.py`, `CRP_FORMAT.md`, and `tests/test_crp.py` (23 tests).

Two formats live in a `.crp` and they are unrelated:

* `PackageSerializer` reflection stream (`AssetSerializer` header + field blocks),
  plus a 47-type hand-written override in `PackageHelper.CustomSerialize`.
* `ColossalFramework.IO.DataSerializer` for `AssetType.Locale` (80) and
  `LocaleOverride` (81) — **big-endian**, `0xFE`-prefixed shared string/object
  table, no CRAP header at all. Decoding it with the CRAP reader gives
  `implausible field count -2130772477`.

## 2. The CS2 side formats are decoded

From `C:\Program Files (x86)\Steam\steamapps\common\Cities Skylines II\Cities2_Data\Managed\Colossal.IO.AssetDatabase.dll`:

* **`.Geometry`** — `u16 version(=1), i32 meshCount, u32 fileFlags,
  MeshInfoHeader[meshCount] (88 B each), SubMeshInfo[sum] (40 B each),
  per-mesh indices, attribute bytes grouped BY ATTRIBUTE (14 slots), shapes`.
  `MESH_FLAG_32BIT_INDICES=1`. Attribute encoding is 4 bits of format + 2 bits of
  (dimension−1) per slot; nibble `15` means absent.
  **An uncompressed file is legal**: `DecompressIndexData` /
  `DecompressAttributeData` / `DecompressShapeData` only transform when
  `fileFlags & 2` (zstd) or `& 1` (meshoptimizer); otherwise they copy verbatim.
  That is what makes a Python writer viable without vendoring zstd or meshopt.
* **`.Surface`** — `u16 version(=1), i32 materialTemplateHash, u8 isVTMaterial`,
  then (only if VT) a VT header, then six dictionaries: floats, ints, vectors,
  colors, textures, keywords. Each dictionary is a `WriteNull` byte
  (`0x00` absent / `0xFF` present), an `i32` count, then key/value pairs.
  **A texture slot is a `Hash128`, not a name**: 1 null byte + 4 little-endian
  `uint32` (16 raw bytes).
* **`.Texture`** — `u16 version(=5), u16 w, u16 h, u16 depth, u8 mipCount,
  u8 format, u8 dimension, u8 filterMode, u8 wrapMode, u8 anisoLevel`, then the
  raw native mip blob.
* **`.Prefab`** — JSON *plus* `$id`, `$type` (`"6|UnityEngine.Quaternion, UnityEngine.CoreModule"`
  first use, bare int after), `$rlength`/`$rcontent` for every collection,
  unquoted `$fstrref:"CID:<hex>"` / `"UnityGUID:<hex>"`, and **positional members
  for value types** (`{ "$type": "..Quaternion..", 0, 0, 0, 1 }`). Plain
  `json.loads` cannot parse it.
* **`.cok`** — a plain ZIP, every entry `ZIP_STORED`, fixed
  `DateTime(2023,10,24)`, entry `<Name>_<32hex>.<Ext>` with a
  `<Name>_<32hex>.<Ext>.cid` sidecar whose 32-byte body is the asset `Hash128`.

Reference pack census (134 entries): `.VTSurface` 9, `.cid` 67, `.Prefab` 15,
`.VTTexture` 12, `.Geometry` 9, `.loc` 10, `.Surface` 9, `.MidMips` 1,
`.deps` 1, `.png` 1.

## 3. Ids: what actually decides resolution

```
Colossal.Hash128.Calculate(string)          -> xxHash3-128 over the UTF-16LE text
                                                (length = data.Length * 2)
Colossal.AssetPipeline.HashUtils.GetHash(obj, rootPath)
                                            -> Calculate(rootPath + "/" + obj.name + "." + ext)
HashUtils.GetObjectName(prefabName, srcPath)
                                            -> "{prefabName}_{GetHash(srcPath + "/" + prefabName + ".Prefab")}"
```

`Hash128` is `uint4 value;` and `ToString()` prints lane *i*, nibble 7→0, 8 hex
per lane. Digest order differs from lane order.

The **Import Seed** is *not* part of any id:
`Game.Settings.EditorSettings.CreateDefaultImportSeed()` is
`Hash64.CreateGuid(SystemInfo.deviceUniqueIdentifier).ToString()` and it only
names the folder via
`AssetImportPipeline.GetPath(seed, assetName, dataName, dataType, db)` →
`AssetDataPath.Create("ImportedData/" + seed + ["/" + assetName | "/TextureAssets"], dataName)`.

**Packaged assets are resolved purely by their `.cid`.**
`Colossal.IO.AssetDatabase.FileSystemDataSource` reads each entry's `Hash128`
from the sibling `<entry>.cid` (`dictionary.TryGetValue(item.Name + ".cid")` +
`Hash128.TryParse`), and the recomputing path `LoadOrCreateGuid` runs only
`if (!fi.isPackaged)`. Non-`Stored` entries are rejected with
`"uses compression method {3} that is not supported"`.

In the shipping pack, `.cid` body **≠** filename hex in 45/45 cases, and it
**=** the prefab's own `ObsoleteIdentifiers.m_Hash`. So the sidecar is
authoritative and the filename hash is decoration.

## 4. The reference train's prefab graph

```
MultipleUnitTrainFrontPrefab            "MetroRusichx5"
  m_Meshes      -> RenderPrefab (head LOD0)
  m_Carriages   -> MultipleUnitTrainCarPrefab (Head / Middle / Jacobs)
                     m_Meshes -> RenderPrefab (LOD0)
                                   LodProperties.m_LodMeshes -> RenderPrefab LOD1, LOD2
                                   m_GeometryAsset  -> .Geometry
                                   m_SurfaceAssets  -> .Surface -> .Texture
  components: PublicTransport(m_TransportType 8, m_PassengerCapacity 80,
              m_Purposes 1, m_MaintenanceRange 850), VehicleSideEffects,
              EffectSource, ActivityLocation (6 boarding positions),
              UIObject, ObsoleteIdentifiers
  m_AddReversedEndCarriage = true, m_MaxSpeed 180, m_Acceleration 6,
  m_Braking 12, m_Turning {90,10}, m_TrackType 4, m_EnergyType 2
```

A `RenderPrefab` carries `ProceduralAnimationProperties` with bones
`Root` / `Bogie_F` (`m_Type 15` = `TrainBogie`) / `Bogie_R`, plus
`ColorProperties`, `EmissiveProperties` and `LodProperties`.

## 5. What cannot be hand-authored

**Virtual texturing.** `Game.UI.Editor.PackageHelper.BuildPackage` calls
`AssetImportPipeline.ConvertSurfacesToVT(list, list, writeVTSettings:false, 512, 3,
mipBias, force:false, report)` then `BuildMidMipsCache(list, 512, 3, database)`,
and `ExcludeSourceTextures` then *deletes* the source textures. The artefacts
(`StreamingData~/VT/*.VTTexture`, `<surface>.VTSurface`, `TS512_MB3.MidMips`) come
from `Colossal.AssetPipeline.Native.dll` and there is no managed fallback. The
reference pack's surfaces are all `isVTMaterial = 1`.

A non-VT surface (`isVTMaterial = 0`) is a *legal on-disk state* — the loader only
dereferences the VT header when the flag is set — but nothing in the shipped
content exercises it, so it must be validated in game rather than assumed.

## 6. Why this is now being reconsidered

The wiki is explicit (`Assets: Importing`): *"Assets should not be shared as
individual or unpackaged files of the types listed above, as they have not been
processed for Virtual Texturing. Assets should only be shared when packaged into a
`.cok` file."* Combined with the VT dependency above, that means a hand-built
`.cok` can never contain the VT artefacts the shipped packs contain, and the
packager that produces them lives behind the in-game editor.

Hence the pivot: **drive the real Asset Importer / Editor programmatically instead
of hand-authoring the package.** See `docs/ORACLE-editor-mcp.md`.

## 7. What already works (assets we can feed the importer)

* `tools/dump.py` — one folder per package: `manifest.json`, 5 OBJ meshes,
  26 PNG textures, 8 material JSONs, no filename collisions.
* `tools/tocs2.py` — synthesises `_BaseColor`, `_Normal`, `_MaskMap`,
  `_ControlMask` (+ `_Emissive` when lit) from CS1 `_MainTex` / `_XYSMap`.
  `_XYSMap` R/G are a neutral tangent normal (means .503/.502), so a real normal
  map is recovered; B is specular and becomes `_MaskMap.A` (glossiness);
  `_MaskMap.B` is forced to 0; `_ControlMask` is zeroed like the shipped
  `ExampleWaterBucket`.
* `cs2_asset_conform` produced `MP36PH_Loco.fbx` + `_LOD1.fbx`
  (1770/619 tri, 2.792 × 4.194 × 18.810 m, base at Y=0).
* `tools/cs2fmt.py` + `tools/build_cs2_train.py` + `tools/cok.py` +
  `tools/assemble_train.py` produce a self-consistent 33-entry
  `out/MP36PH_Bombardier.cok` (16 assets, 17 sidecars, `verify() == []`),
  geometry round-trips losslessly (`trailing == 0`, position error 4.8e-7).

## 8. Measured facts worth keeping

* CS1 `VehicleInfo`: `m_maxSpeed 24.0` **m/s**, `m_acceleration 1.0`,
  `m_braking 2.0`, `m_attachOffsetBack −0.1`, `m_attachOffsetFront 0.0`,
  `m_vehicleType Ship(4)`, 8 `m_trailers`. CS2's `m_MaxSpeed` is km/h
  (reference pack 180), so the conversion is ×3.6 → 86.4.
* Meshes: Bombardier coach 1738 v / 1226 tri / 24.48 m long (a Bombardier
  MultiLevel coach is 25.9 m, so this is ONE double-decker, not a consist);
  `MP36PH` loco 2355 v / 1770 tri / 18.81 m. A minimal 8-Car train is
  1 loco + 7 coaches.
* CS1 texture channels: `_MainTex` alpha exactly 1.0; `_XYSMap` R .503 / G .502 /
  B .460; `_ACIMap` R .062 / G 1.000 (constant) / B .482.
* The three `Trailer…` CS1 GameObjects are the only ones with a non-identity
  rotation (`−90°` about X); everything else is identity at the origin.
