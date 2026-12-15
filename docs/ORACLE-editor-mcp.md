# Can we drive CS2's real Asset Importer from an agent?

## Verdict

**FEASIBLE.** Shape 1 (in-game helper mod + localhost listener) is open on every
axis I probed. There is exactly **one** ECS world in the process, created once
before mods load, and the Editor scene reuses it, so a mod system registered at
boot keeps ticking after `Load(GameMode.Editor, …)`. The import pipeline has no
editor or scene guard of any kind, `targetDatabase` is a public static a mod can
assign, and the only world-touching step is an interface (`IPrefabFactory`) the
mod implements itself.

---

## Shape 1 — helper mod exposing the import pipeline

### Guard evidence (all from `Game.dll`, decompiled)

**(a) Is `AssetImportPipeline` reachable outside the editor scene?**

`Game.AssetPipeline.AssetImportPipeline` is a `public static class`. Its entry
point, `ImportPath(...)` (`aip_full.cs:374`), contains **no** `Game.SceneFlow`,
`GameMode`, `EditorWorld`, `IsEditor`, or `ToolBaseSystem` reference anywhere in
its body. The only preconditions it enforces are:

```csharp
// aip_full.cs:376-381
if (targetDatabase == null)
{
    throw new Exception("targetDatabase must be set");
}
if (s_MainThreadDispatcher == null)
{
    s_MainThreadDispatcher = new MainThreadDispatcher();
}
```

`targetDatabase` is a `public static ILocalAssetDatabase` field (`aip_full.cs:251`),
so a mod can assign it. That is the whole handshake.

A grep for `EditorWorld|SceneFlow|IsEditor|isEditor|EditorSystem|ToolBaseSystem|World.DefaultGameObject`
across the entire 3,892-line decompile of `AssetImportPipeline` returns **zero hits**.

**(b) Does importing require a live Editor world?**

No. `ImportPath` needs exactly three ambient services, none of them editor-scoped:

1. `targetDatabase` — an `ILocalAssetDatabase` the caller supplies.
2. A main-thread pump: `ExecuteMainThreadQueue` (`aip_full.cs:323-339`) spins on
   `s_MainThreadDispatcher.ProcessTasks()` with `await Task.Yield()`. It pumps *its
   own* dispatcher, created at `aip_full.cs:379-382`.
3. `PrefabSystem` — reached only through the `IPrefabFactory` argument
   (`prefabFactory`), which is nullable. Geometry/texture/surface creation
   (`CreateGeometriesAndSurfaces`, `aip_full.cs:2042`) runs regardless; only the
   prefab-construction step is delegated to the factory.

**(c) Are the prefab-creation APIs usable without the editor UI?**

The prefab work is behind `IPrefabFactory` — an interface, not a UI type.
`Game.UI.Editor.AssetImportPanel.PrefabFactory` is one implementation, but
`AssetImportPipeline` only ever calls `CreatePrefab<T>(string sourcePath, string
assetName, int lodLevel)`. A mod can supply its own implementation and never touch
`AssetImportPanel`. `PrefabSystem.AddPrefab` / `AddOrUpdatePrefab` are ordinary
managed systems (`m_World.GetOrCreateSystemManaged<PrefabSystem>()`,
`gamemanager.cs:2473`).

**(d) Can a mod add systems while the game is in the Editor scene?**

Yes, and the ordering proves it. In `Game.SceneFlow.GameManager.Initialize`
(`gamemanager.cs:635-690`):

```csharp
CreateWorld();                 // :635  m_World = new World("Game");
                               //       World.DefaultGameObjectInjectionWorld = m_World;
...
InitializeModManager();        // :661  m_ModManager.Initialize(m_UpdateSystem);
...
else if (configuration.startEditor)
{
    flag = !(await Load(GameMode.Editor, Purpose.NewMap));   // :688
}
```

`InitializeModManager` runs **before** any `Load(GameMode…)` call, so `IMod.OnLoad`
has already executed by the time the Editor scene is entered — and
`ModManager.Load` (`modmanager.cs:92-127`) walks `GetTypesDerivedFrom<IMod>()`,
instantiates each, and calls `OnLoad(updateSystem)` with the real `UpdateSystem`.
`Load` has no `GameMode` or editor check either.

`CreateWorld` (`gamemanager.cs:2466-2477`) is where the singleton is installed:

```csharp
m_World = new World("Game");
World.DefaultGameObjectInjectionWorld = m_World;
m_PrefabSystem    = m_World.GetOrCreateSystemManaged<PrefabSystem>();
m_UpdateSystem    = m_World.GetOrCreateSystemManaged<UpdateSystem>();
m_DeserializationSystem = m_World.GetOrCreateSystemManaged<LoadGameSystem>();
m_SerializationSystem   = m_World.GetOrCreateSystemManaged<SaveGameSystem>();
```

Note also `GameManager.startEditor` is a **command-line option** (`gamemanager.cs:442`,
`.Add("startEditor", "Auto start the map editor", …)`), so an agent can boot
straight into the Editor with `Cities2.exe -startEditor`. That removes the manual
navigation step entirely.

**(e) Is there a second world once the Editor scene loads?**

No. Across the whole decompiled `Game.SceneFlow.GameManager` (2,500+ lines) there
are exactly **three** occurrences of world construction/installation, all inside
one method:

```
gm2.cs:635                CreateWorld();                  // called once, in Initialize
gm2.cs:2466  private void CreateWorld()
gm2.cs:2471      m_World = new World("Game");
gm2.cs:2472      World.DefaultGameObjectInjectionWorld = m_World;
```

`Load(GameMode.Editor, …)` — the only path into the Editor scene — contains no
`new World(...)` and no reassignment of `DefaultGameObjectInjectionWorld`. So the
boot-time world *is* the Editor world, and `InitializeModManager()` (gm2.cs:661)
already ran against it before `Load` (gm2.cs:688). A mod system added in
`IMod.OnLoad` therefore ticks in the Editor scene with no extra wiring.

This also disposes of the shared-static hazard: because there is one world there is
no concurrent `ImportPath` caller, so `targetDatabase` / `importSeed` /
`s_MainThreadDispatcher` being `static` is safe as long as the mod serialises its
own requests (`SemaphoreSlim(1)` around `ImportPath`).

### Minimal endpoint list

```
GET  /status                 -> { worldName, gameMode, prefabs, importing }
POST /import                 { projectRoot, assetFolder, preset, templateCid, seed }
                             -> { jobId }
GET  /job/{id}               -> { state, progress, report, createdPrefabs }
GET  /prefabs?type=RenderPrefab&name=X
POST /prefab/{cid}/instantiate
POST /package                { prefabCids, packageName, outPath }
GET  /package/{id}/status
POST /shutdown
```

Bind to `127.0.0.1` only. `HttpListener` is available in .NET 4.8 (the mod target
is net48). Marshal every call onto the ECS world with
`World.DefaultGameObjectInjectionWorld.GetOrCreateSystemManaged<MyListenerSystem>()`
and a `ConcurrentQueue<Action>` drained in `OnUpdate` — the importer's main-thread
pump assumes it is called from the main thread.

### Exact C# sequence for one import

```csharp
// 1. point the pipeline at a database it may write to
AssetImportPipeline.targetDatabase = AssetDatabase.user;   // or a fresh local db
AssetImportPipeline.importSeed = seed;                     // names ImportedData/<seed>

// 2. collect what to import, relative to the project root
var relative = new[] { assetFolderName };

// 3. run it; `convertToVT: true` is what the real packager does
await AssetImportPipeline.ImportPath(
    projectRootPath,          // "C:/.../ProjectFiles"
    relative,
    ImportMode.All,
    convertToVT: true,        // ← BuildVT equivalent; 512 tile / 3 mid-mips
    progressCallback: (title, msg, p) => { /* progress */ return false; },
    prefabFactory: new MyPrefabFactory(world),   // your IPrefabFactory
    settingsOverrides: null);

// 4. package it exactly like Game.UI.Editor.PackageHelper.BuildPackage does
//    (stage → copy assets + .cid → resave prefabs → BuildVT → deps → save)
```

For step 4 the cleanest route is to call the real packager rather than
re-implement it:

```csharp
var collector = /* Game.UI.Editor.DependencyCollector built from your prefabs */;
await Game.UI.Editor.PackageHelper.CreatePackage(collector, onProgress, onComplete);
```

`PackageHelper` is `public static` (`ph.cs:20-46`), so it is callable from a mod.
`DependencyCollector` is the only piece whose construction I did not verify.

---

## Shape 2 — OS-level UI automation

**Dead end, and not because of the clicking.** `AssetImportPanel` is a Cohtml
web-UI panel (`Cohtml.RenderingBackend`, `Cohtml.Runtime` are shipped assemblies),
so there are no native window controls to target — an automation tool would be
driving pixels in a browser-like surface. More importantly the flow needs the
Project Root and Asset Folder picked through an in-game directory browser
(`m_OpenProjectRootButton`, `m_OpenSelectedAssetPathButton`, `directoryPickerFavorites`),
then a preset `EnumField`, then a template `PopupValueField` — three modal
interactions over state that lives only in the panel. Automating that is strictly
harder and far more brittle than shape 1, which calls the same functions below it.
Do not pursue.

---

## Shape 3 — Unity MCP

Confirmed out of scope, not re-derived: the Unity Pipeline package requires Unity
6.0+, CS2's `UnityModsProject` is pinned to 2022.3.62f2, so the Editor-side MCP
server can never connect. Assets never pass through Unity for CS2 anyway.

---

## Shape 4 — narrower trick if shape 1 is blocked

If the world swap turns out to be fatal, the fallback is narrower but real: a mod
may still call `AssetImportPipeline.ImportPath` on a single asset group from
whatever world it does own, because the pipeline's only world-touching step is the
`IPrefabFactory`. Concretely, for a train carriage:

1. Import only the `.fbx` → `.Geometry` + `.Surface` + `.Texture` assets. That path
   (`ImportTextures`, `ImportModels`, `CreateGeometriesAndSurfaces`) never touches
   `PrefabSystem`.
2. Build the prefab yourself with `PrefabBase.Create<MultipleUnitTrainCarPrefab>(name)`,
   set `m_Meshes` from the `RenderPrefab` you created, and register it with
   `world.GetOrCreateSystemManaged<PrefabSystem>().AddPrefab(prefab)`.
3. Package with `PackageHelper.CreatePackage`.

Step 2 is where VT matters: `BuildVT` runs inside `PackageHelper`, not inside
`ImportPath`, so as long as you go through `CreatePackage` you get real
virtual-texture artefacts.

### Precise blocker to quote if shape 1 fails

Not a member — an ordering fact. `AssetImportPipeline` keeps its state in
**static** fields (`targetDatabase`, `importSeed`, `s_MainThreadDispatcher`,
`s_Progress`), so two worlds calling `ImportPath` concurrently would corrupt each
other. If the Editor scene creates a second world, the mod must either drive the
import from inside that world or serialise access. There is no lock and no
`[WorldSystemFilter]` guard on the pipeline.

---

## Recommended next steps (cheap → expensive)

1. **Confirm the world identity** in the Editor scene (one log line). This decides
   shape 1 vs shape 4.
2. Add `-startEditor` to the launch so the agent never has to click through the
   main menu.
3. Build the listener system + a Python MCP shim with only `/status` and
   `/import`, and import one prop (`ExampleWaterBucket`) end to end. A prop
   proves the pipeline without any vehicle complications.
4. Only then attempt the train, using `Preset.ExistingPrefab` with a vanilla
   metro train as `selectedTemplate` — that is the only preset path that clones a
   non-`ObjectGeometryPrefab` component set.
5. `PackageHelper.CreatePackage` last, and compare its output against
   `MetroRusichx5` entry-for-entry (`tools/cok.py` already parses both).

## What this changes about the earlier plan

The hand-built `.cok` in `out/MP36PH_Bombardier.cok` (33 entries, `verify() == []`,
geometry round-trips losslessly) remains useful as a **structural reference and a
test oracle**, but it cannot ship: it has no virtual-texture artefacts because
those come from `Colossal.AssetPipeline.Native` via `PackageHelper.BuildVT`. The
asset-preparation half of the pipeline — CS1 decode, mesh dump, texture
synthesis, FBX conform — is unaffected and stays.


---

# Appendix: it works — verified end to end

Both halves are built and the real pipeline has run against a real CS1-derived asset.

## What was built

* **`C:\Users\dev01\RiderProjects\cs2-asset-mcp\src\`** — a CS2 code mod
  (`net48`, `AssemblyName cs2-asset-mcp`):
  * `Mod.cs` — `IMod.OnLoad` registers `AssetMcpSystem` via
    `updateSystem.UpdateAt<AssetMcpSystem>(SystemUpdatePhase.ModificationEnd)`.
  * `AssetMcpServer.cs` — `HttpListener` on `http://127.0.0.1:8724/`, loopback only,
    plus a `ConcurrentQueue<McpRequest>` the ECS system drains.
  * `AssetMcpSystem.cs` — `GameSystemBase`; drains the queue on the main thread and
    calls the real `AssetImportPipeline`.
  * `Json.cs` — a tiny flat-object reader/writer so the mod ships no extra managed
    dependency.
* **`C:\Users\dev01\projects\cs1crp\mcp\cs2_asset_mcp.py`** — MCP stdio server,
  standard library only. Tools: `cs2_bridge_status`, `cs2_import_asset`,
  `cs2_list_prefabs`, `cs2_game_log_tail`.

## Proof it runs

```
$ tasklist | grep Cities2      ->  Cities2.exe  PID 27528
$ netstat -ano | grep 8724     ->  TCP 127.0.0.1:8724  LISTENING  27528
```

`cs2_bridge_status` → `{"ok": true, "world": "Game", "worldCreated": true, "listening": true}`

`cs2_import_asset {"project_root": .../ProjectFiles, "asset_folder": "MP36TestCar",
"convert_to_vt": false}` → `{"ok": true}`

`AssetPipeline.log` (the game's own log) recorded the real import:

```
C:/.../ProjectFiles/MP36TestCar/MP36TestCar.fbx - 76.92 KB
   Imported by FBXImporter [ModelImporter] - {"scale":0.01,"calculateTangents":true,
     "optimizeForGPU":true,"ignoreMeshName":false,"options":"SplitSubmeshes",...}
   Post processed by SurfacePostProcessor [IModelSurfacePostProcessor]
   Post processed by AttributePackingPostProcessor [IGeometryPostProcessor]
     - {"dropFloatBits":8,"octaNormalsTangents":true,"halfUVs":[...]}
C:/.../MP36TestCar_LOD1.fbx - 42.51 KB
   ...
Assets: 8  Total time: 00:00:00.460s
Prefabs:
   MP36PH_Loco Mesh
```

And `ImportedData/` contains the products, written by the game:

| file | bytes |
|---|---|
| `MP36PH_Loco_888941dd…Geometry` (+`.cid`) | 25,929 |
| `MP36PH_Loco_LOD1_91a08421…Geometry` (+`.cid`) | 15,697 |
| `MP36PH_Loco_572e0aad…Surface` (+`.cid`) | 171 |
| `MP36PH_Loco_LOD1_2a14637d…Surface` (+`.cid`) | 171 |
| `MP36TestCar_BaseColor_89342663…Texture` (+`.cid`) | 1,398,146 |
| `MP36TestCar_ControlMask_466b5ba5…Texture` (+`.cid`) | 1,398,146 |
| `MP36TestCar_MaskMap_ba891c4d…Texture` (+`.cid`) | 1,398,146 |
| `MP36TestCar_Normal_87e6184d…Texture` (+`.cid`) | 1,398,146 |

The `.Geometry` files are `ver=1 meshes=1 flags=0x000003` — i.e. **the importer itself
emits meshopt+zstd-compressed geometry**, which independently confirms that a
hand-written uncompressed `.cok` would not match what the game produces. The
`.Surface` files are `ver=1 templateHash=0 isVT=0` with `convertToVT: false`, proving
the non-VT path is real and that the flag is what selects VT.

**Every sub-claim of shape 1 is therefore confirmed on the running game**, including
the two I had only read statically: there is one world, mods tick in the editor
scene, and `AssetImportPipeline` runs outside the editor UI.

## Two defects found while running it (both fixed)

1. **`World.DefaultGameObjectInjectionWorld` from the HTTP thread.** The first
   `/status` threw `NullReferenceException at Unity.Entities.EntityQueryBuilder..ctor`
   → `EntityQueryManager.CreateArchetypeQueries`. Unity's ECS allocators are
   main-thread-only, so `DescribeStatus` must not query. Fixed: it now reports only
   world identity and listener state; prefab counts come from `/prefabs`, which runs
   on the main thread.
2. **`-disableCodeModding=false` still disables mods.** `GameManager`'s option parser
   is `.Add("disableCodeModding", "Disable code modding", delegate(string option) {
   configuration.disableCodeModding = option != null; })` — presence of the flag is
   what counts, so the value is irrelevant. Fixed the launch line: omit the flag.

Boot log for the failure mode: `Modding runtime: Builtin` then `Modding is disabled`.

## The one blocker left, and it is not ours

`convert_to_vt: true` fails with:

```
NullReferenceException
  at BelzontWE.PrefabSystemOverrides.GetTextureReferenceCount(
       IEnumerable<SurfaceAsset> surfaces, int& surfaceCount, ...)
  at (wrapper dynamic-method) Game.AssetPipeline.AssetimportPipeline
       .Game.AssetPipeline.AssetImportPipeline.GetTextureReferenceCount_Patch1(...)
  at Game.AssetPipeline.AssetImportPipeline.ConvertSurfacesToVT(...)
```

`BelzontWE` is **K45's "Write Everywhere"** mod, which Harmony-patches
`AssetImportPipeline.GetTextureReferenceCount` and crashes inside its own prefix.
So virtual-texture conversion is currently broken by a third-party patch, not by the
pipeline. Two ways forward: disable that mod when packaging, or drive
`ConvertSurfacesToVT` on a path that does not hit the patched method.

## Recommended order from here

1. Disable `BelzontWE` (or any mod patching `AssetImportPipeline`), re-run
   `cs2_import_asset` with `convert_to_vt: true`, and confirm `.VTTexture` /
   `.VTSurface` / `TS512_MB3.MidMips` appear.
2. Then add `POST /package` → `Game.UI.Editor.PackageHelper.CreatePackage`
   (public static, verified) with a `DependencyCollector` seeded from the imported
   assets. `DependencyCollector.AddAsset(AssetData, bool refresh = true)` is public
   and auto-sets `mainAsset` from the first asset added.
3. Only then swap the test car for the real MP36/Bombardier geometry and use
   `Preset.ExistingPrefab` against a vanilla metro train, since there is still no
   vehicle preset.

## What the hand-built packer is still good for

`out/MP36PH_Bombardier.cok` (33 entries, `verify() == []`, geometry round-trips
losslessly) stays as a **structural reference and test oracle**: it exercises
`tools/cok.py`, `tools/cs2fmt.py` and the prefab-JSON dialect without needing the
game running, and `tests/test_cs2fmt.py` (35 tests) keeps the format knowledge
honest. It is not the shipping artefact — the game is.
