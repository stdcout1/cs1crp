# Project map — cs1crp

Where everything lives and the traps specific to this project. Moved here from
the retired `handoff.md`. Recipes are in `WORKFLOWS.md` and open work is in `TODO.md`.

## 1. Where everything lives

### The CS1 port project

```
C:\Users\dev01\projects\cs1crp\
    CRP_FORMAT.md            370 lines. THE format spec. Read this before any parser work.
    cs1types.json            ~2.2 MB, 11,178 types. Type-metadata index the reader needs.
    docs\
        HOW-TO-DUMP-CS1.md   611 lines. The operator guide (§0-§8) plus the format
                             write-up (§9-§15): container, payload header, value
                             dispatch, both serializers, backtracking, the DDS
                             flip, and how to extend the reader. Done.
        dump\                8 files. Long-form companions to §9-§15, one subject
                             each, every figure pinned by a test; the main doc
                             wins where they disagree.
        MP36PH-PHYSICS.md    the physics decision and its evidence.
        CS2-PORT-STRATEGY.md 128 lines. Why the `.cok` plan was abandoned. Read §"importer is a pipeline".
        ORACLE-cok-strategy.md, ORACLE-editor-mcp.md
        wiki\                124 files. Local copy of the CS2 modding wiki (§4).
    tools\                   the .crp reader/writer (below, §4)
    tests\                   369 pass, 15 skipped; run with `python -m pytest tests/ -q`
    out\                     dumps and converted texture sets
    samples\
        reference_train\     the THIRD-PARTY MetroRusich train pack's packaged CS2 assets
                             (structural/rig oracle — not a vanilla CS2 asset; the
                             vanilla spec itself lives in tests/test_vanilla_train_spec.py,
                             captured from the live game)
        importer_output\     what the CS2 importer actually produced from the first test car
        aip_full.cs, ps.cs, gamemanager.cs …   hand-pulled CS2 sources
    decomp\                  1502 decompiled CS1 sources (§2)
    ProjectFiles\            the CS2 asset folders the importer reads: GOMP36PH
                             (engine), GOMP36PHCoach, GOMP36PHBikeCoach,
                             GOMP36PHCab, plus the retired GO_MP36PH and
                             MP36TestCar experiments
    probe\, mcp\             CS2 in-game probe + MCP shim
```

The **in-game bridge mod has moved out of this project**: it now lives in
`C:\Users\dev01\RiderProjects\cs2-devkit\bridge\Cs2Bridge\` (`Bridge.cs`,
`BridgeWorld.cs`, `MiniJson.cs`, `Cs2Bridge.csproj`), AssemblyName `Cs2Bridge`, on
`127.0.0.1:8787`. This repo keeps its *contract*: `tests/test_bridge.py` reads the
moved source through `BRIDGE_SRC` (override with `CS2_BRIDGE_SRC`) and skips the
offline contract class when the path is absent. The earlier flat prototype on port
8321 was deleted; only the deployed `Cs2Bridge` build remains, and `cs2_asset_import`
still accepts both envelope shapes so a stale binary cannot break a client.

Note: `C:\Users\dev01\projects\cs1crp` **is a git repository now** (baseline
`8a6b428`, then the port work). `scratch/` is gitignored; everything an asset
build actually ships lives under `ProjectFiles/`, `docs/`, `tools/` or `tests/`.
Parallel worktrees are linked under `..\cs1crp-wt-<lane>` and each lane owns its
own branch.

### The source `.crp` files

```
C:\Users\dev01\Downloads\New folder\steamapps\workshop\content\255710\1757945945\
    GO MP36 Classic 8-Car.crp
    GO MP36 Classic 10-Car.crp
    GO MP36 Classic 12-Car.crp
    GO-Bell.ogg, GO-Doors-Closing-Chime.ogg, K5LA-Horn-2.ogg
    SoundEffects.xml, VehicleEffectsDefinition.xml
    dnspy-mcp-headless\      a dnSpy MCP server, already extracted
```

Verified this session: the 8-Car package is **56 assets, version 6, dataStart
6865, all MD5s match**.

### The CS1 game and its assemblies

```
C:\Program Files (x86)\Steam\steamapps\common\Cities_Skylines\Cities_Data\Managed\
    ColossalManaged.dll        ColossalFramework.Packaging + ColossalFramework.IO
    Assembly-CSharp.dll        PackageHelper, VehicleAI, PrefabCollection
    ICities.dll                the mod API
```

Everything you need to answer "how does it read the binary" is decompiled from
these two DLLs already. Only go back to the DLLs if you need a type the corpus
does not have (§2).

---

## 2. The decompiled sources

### CS1 — `C:\Users\dev01\projects\cs1crp\decomp\`

1502 `.cs` files. Layout is `<assembly>/<namespace path>/<Type>.cs`.

| path | lines | what it answers |
|---|---|---|
| `decomp\ColossalManaged\ColossalFramework.Packaging\PackageSerializer.cs` | 386 | the reflection field-stream writer/reader |
| `decomp\ColossalManaged\ColossalFramework.Packaging\PackageReader.cs` | 401 | `ReadUnityType` / `ReadString` / the 7-bit length prefix |
| `decomp\ColossalManaged\ColossalFramework.Packaging\Package.cs` | 1316 | container header, asset table, MD5 verification |
| `decomp\ColossalManaged\ColossalFramework.Packaging\PackageDeserializer.cs` | 464 | per-type body layouts: GameObject, Mesh, Material, Texture |
| `decomp\ColossalManaged\ColossalFramework.Packaging\AssetSerializer.cs` | 93 | asset dispatch |
| `decomp\ColossalManaged\ColossalFramework.IO\DataSerializer.cs` | — | the **big-endian** Locale stream |
| `decomp\Assembly-CSharp\PackageHelper.cs` | 1183 | the custom mesh/texture serializers underneath all of it |
| `decomp\Assembly-CSharp\VehicleAI.cs` | — | CS1 train behaviour, for the physics comparison |

**Known gaps in the corpus** (searched, not present): `AssetImporter.cs`,
`MaterialManager.cs`, `TextureUtil.cs`. They are not needed for the dump; they
would be needed only to explain CS1's own texture import. If a task needs one,
extract it with the tooling below.

### CS2 — `C:\Users\dev01\.cache\cs2-devkit\corpus-bc470a5dea6ca917\`

4758 `.cs` files, produced by `cs2_corpus` / `cs2_find_member` from the installed
`Game.dll`. Layout is `<namespace>\<Type>.cs` at the root. **Rebuild it with
`cs2_corpus { forceRebuild: true }` after any game patch** — a stale corpus is
worse than none, because it silently answers from the old assembly.

Files that matter for this port:

| path (under the corpus root) | what it answers |
|---|---|
| `Game.AssetPipeline\AssetImportPipeline.cs` | the whole import pipeline. `SetupProceduralAnimationComponent` is at **line 2549**; `GetSkinningInfo` at **line 2503** |
| `Game.Prefabs\BoneType.cs` | the bone-role enum, in declaration order |
| `Game.Prefabs\ProceduralAnimationProperties.cs` | `BoneInfo` fields the importer fills |
| `Game.Prefabs\VehiclePrefab.cs` | `m_MaxSpeed`, `m_Acceleration`, `m_Braking`, `m_Carriages` |
| `Game.UI.Editor\AssetImportPanel.cs` | `ImportAssets(...)` at **line 1251**, `Preset` enum at **line 45** |
| `Game.Tools\ToolSystem.cs` | `ActivatePrefabTool` at **line 263** |

Do not shell out to ilspycmd by hand: `cs2_api_search`, `cs2_api_decompile` and
`cs2_find_member` are installed and resolve the decompiler themselves.

### The enum values you will need (verified against `Game.Prefabs\BoneType.cs`)

```
 0  None                 (the root bone)
 4  RollingTire
11  FixedRotation
14  VehicleConnection
15  TrainBogie
21  PantographRotation
25  OperatingRotation
```

These are positions in the declaration, so **`TrainBogie` is 15 by index, not by
name assignment** — if an enum member is inserted before it the number moves.
Always re-derive the index from the file rather than hardcoding 15.

---

## 3. The wiki, and its source

```
C:\Users\dev01\projects\cs1crp\docs\wiki\        124 files, flat, .md
C:\Users\dev01\projects\cs1crp\docs\wiki\INDEX.md   what it is and what it does not cover
```

**Source:** `https://cs2.paradoxwikis.com/Modding` and every linked child page.
Each file begins with provenance comments:

```
<!-- source: https://cs2.paradoxwikis.com/Train -->
<!-- final url: https://cs2.paradoxwikis.com/Transportation -->
<!-- page title: Transportation - Cities Skylines 2 Wiki -->
```

Three things to know before you search it:

1. **The wiki has NO vehicle rigging or bone page.** I searched all 124 files for
   `bogie`, `bind pose`, `skeleton`, `armature`, `skin`, `TrainBogie` — zero hits.
   The only page that mentions the procedural animation *system* at all is
   `Applying_Animation_Curves_to_Multiple_Emissive_Light_Sources.md:520`, and it
   explicitly declines to document it ("This article will not cover instructions
   for this animation system"). The vehicle pages (`Train.md`, `Cargo_train.md`,
   `Passenger_train.md`, `Vehicle.md`) are *gameplay* pages that redirect to
   `Transportation`, not modding pages. **Rig knowledge must come from the code
   and the shipped sample, not the wiki.** Do not spend time looking for a page
   that is not there.
2. **Fetching works, but only through a reader proxy.** The wiki has a
   JavaScript client challenge that blocks a direct fetch; the pages were
   retrieved through the `r.jina.ai` reader with
   `x-target-selector: .mw-parser-output`. A plain `curl` will return a
   challenge page, not the article.
3. **The useful pages for this port** are the asset-pipeline ones, which do
   document the importer's contract:
   `Assets__Importing.md`, `Asset_Creation_Guide.md`,
   `Assets__Common_Asset_Principles.md`, `Asset.md`,
   `Assets__Setting_Up_Emissive.md`, `Assets__Texture_Sharing.md`,
   `Assets__Package,_Share_and_Upload.md`, and
   `Asset_Pipeline__{Props,Buildings,Surfaces,Decals,Aging_Trees}.md`.

---

## 4. The `.crp` tools

`C:\Users\dev01\projects\cs1crp\tools\` — Python, no install step beyond
`pip install pillow numpy xxhash`.

| file | role |
|---|---|
| `crp.py` | container: `CrpPackage.from_file`, `payload`, `by_name`, `of_type`, `verify`, `AssetEntry`, `Cursor` |
| `body.py` | the reflection-stream parser (meshes, materials, textures, prefabs) |
| `typeindex.py` | type metadata, backed by `cs1types.json` |
| `dataserializer.py` | the Locale format |
| `decode.py` | `decode_all` — picks the right reader per asset |
| `dump.py` | `dump_package` — writes OBJ + PNG + manifest, refuses partial output |
| `tocs2.py` | `convert_texture_set` — CS1 shader slots to CS2 slots |
| `cs2fmt.py` | CS2-side formats |
| `assemble_train.py`, `build_cs2_train.py` | the (abandoned) `.cok` route |
| `refshape.py` | third-party structural oracle |
| `cok.py` | `.cok` read/write |

### The verification loop (do not start with a game launch)

These live in the same `tools\` and are what a port iteration actually uses. The
argument for the ordering and the measured costs per path is `docs/FAST-LOOP.md`;
the rules are in `AGENTS.md`.

| file | role | cost |
|---|---|---|
| `iterate.py` | **the one command**: preflight → prefabcheck → render → diff. Exit code is the verdict, and it stops at the first stage that is definitely wrong | 4.1 s (0.45 s with `--no-render`) |
| `preflight.py` | folder checks only: name, stray files, mesh/LOD budgets, LOD bounds against the main mesh, rig, texture slots, mask packing | 0.30 s per asset |
| `prefabcheck.py` | the **deployed** prefab: bone roles non-zero on every LOD, bogie z signs, consist stats, `m_AddReversedEndCarriage` vs the carriage list. Reads `ImportedData\`, so it is a different fact set from `preflight` | 0.2 s |
| `render.py` | the real material through the real UVs, both flanks | 4.1 s |
| `uvaudit.py` | per-face UV handedness of the logo faces, and `repair()`. Reflects u about each island's own centre, so nothing else on the body moves. Applied inside `blender/rig_train.py`, not as a post-pass | instant |
| `logo_render.py` | atlas-island + starboard + port strip per asset; `--check` fails on a wrong flank sign or logo handedness | instant |
| `asset_reimport.py` | `record → stop → backup → boot → import → replay → verify`, for the changes an import wipes (bone roles, stats, `m_Carriages`, `m_AddReversedEndCarriage`) | a boot |
| `testcity.py` | pinned `boot`, `rail`, guarded `shot` and controlled `consist` ([motion receipts](results/README.md)). Never the operator's saves | 95–126 s cold |
| `vehicle_state.py` | new bus and metro state: preflight, exact-name post-import replay, saved prefab and live ECS verification | file-only unless applying or requesting live data |
| `logo_deploy.py`, `logo_replay.py`, `logo_mirror.py` | [GO member recovery, not a prefix sweep](LOGO-ACCEPTANCE.md) and per-flank glyph test | offline planning, one serial import per stale member |
| `blender/vehicle_lod.py` | LOD1 from a reviewed rigid mesh. Inspect with `render.py --lod 1` | 2.56–2.79 s for four 960×540 views |
| [PNG driver](../experiments/state-capture/README.md) | in-game HDRP render and mask per declared state; no desktop or UI crop | 3.17–3.52 s per warm detail pair, excluding placement/cleanup |
| `gamelock.py` | `take` / `drop` / `status` — one game at a time, one shared lock per installation, owner-pid liveness; no flag takes a live owner | instant |

Two rules from the numbers: **render to find a defect, launch to prove the fix**,
and **batch live checks** (a live answer costs a boot whether you ask one question
or five).

Rebuild the type index only on a CS1 reinstall or patch:

```
dotnet build tools/typeindex -v q
dotnet run --no-build --project tools/typeindex -- \
  "C:\Program Files (x86)\Steam\steamapps\common\Cities_Skylines\Cities_Data\Managed" cs1types.json
```

---

## 5. Traps that will bite you in this specific port

1. **`ilspycmd` resolution** — `findIlspyCli` searches PATH, `dotnet tool list -g`
   and the NuGet package cache. It resolves to
   `C:\Users\dev01\bin\ilspycmd.exe` on this machine. `cs2_api_decompile`
   reporting `— different assembly` means the *name is right* and the type lives
   in another DLL; it is not a typo.
2. **Stale CS2 corpus** — after a game patch, `cs2_find_member` answers from the
   old assembly. Run `cs2_corpus { forceRebuild: true }`.
3. **A `.crp` asset name is on disk once.** Re-reading it desynchronises the
   payload. `docs/HOW-TO-DUMP-CS1.md` §10 works it through at a real offset.
4. **Locale is big-endian.** Every other field is little-endian. Reading it with
   the reflection reader gives `implausible field count -2130772477`.
5. **Duplicate asset names.** This pack has two `MP36PH` meshes and three
   unnamed textures; disambiguate by checksum or you lose 4 assets while the
   manifest still claims 56.
6. **A renamed bone fails silently.** `BoneType.None`, no warning, wheels that
   never turn. Verify with the FBX token scan with `tools/fbxbin.py` (`FbxFile.load(p).bones()`), not by looking at the
   viewport.
7. **Rigid skinning is legal but the attributes are mandatory.** An armature
   parented in Blender is not a skin; the export must carry `BlendIndices` and
   `BlendWeight`.
8. **A `_LODn.fbx` added after the import never lands.** The importer builds one
   RenderPrefab per FBX and synthesises nothing; check the live
   `LodMesh` buffer (`/prefab/ecs`) rather than the folder. WORKFLOWS has the
   reproduction.
9. **`/prefab/set` without `/prefab/save` is in-memory only.** The live prefab
   changes and the asset on disk does not, so the next load reverts it. That is
   how the coach wiring initially "worked" and then vanished.
10. **`/prefab/set` cannot change a prefab's CLASS**, only fields on the object
    that already exists. `GOMP36PH` is a `MultipleUnitTrainFrontPrefab`; making it
    a `TrainEnginePrefab` means re-importing against a different template, and
    `/prefab/set` will accept a field name that does not exist and report
    `ok: true` with an empty `results`. Read the reply.
11. **The importer resets fields you did not tell it about.** A re-import restores
    bone roles, the vehicle stats, `m_Carriages` **and**
    `m_AddReversedEndCarriage` from the template. `tools/asset_reimport.py replay`
    is that list written down once; adding a field to the asset without adding it
    to `replay` means the next re-import silently discards it.
12. **A backup written inside the game's scan root is loaded as an asset.** The
    importer walks the whole Project Root, so a copy of a folder under it becomes a
    duplicate. `asset_reimport.backup_dir()` writes to `<repo>/out/imported-backups`
    (override `CS1CRP_BACKUPS`) and a test pins it.
13. **A parser that drops the value the check depends on makes the check agree
    with itself.** `prefabcheck._field()` casts to float, so it returned `None` for
    `"m_AddReversedEndCarriage": true` — indistinguishable from absent. Use
    `_bool_field()`. The same class of bug is why the consist showed an engine at
    both ends for weeks: the check was reading the *class name* as a proxy for the
    *field*.
14. **A UV fix needs a re-import to reach the game.** The PNGs are untouched and
    the importer bakes UVs into the geometry, so a corrected FBX on disk changes
    nothing until the folder is imported again — `tools/asset_reimport.py`.

---
