# Porting the CS1 rolling stock to CS2 — strategy

## Why the pixel-perfect `.cok` plan was abandoned

The first plan was to hand-author a `.cok` byte-for-byte from Python. That plan
is *almost* sound — I proved the container, the `.Surface` layout, the `.Geometry`
layout and the `.Texture` (BC7) layout from the shipped assemblies, and I proved
that the loader never recomputes a packaged asset's id (it reads the sibling
`.cid`), so any GUID we choose is self-consistent.

It was abandoned anyway, for three reasons that have nothing to do with the
format:

1. **The importer is not a serializer, it is a pipeline.** `AssetImportPipeline.
   ImportPath` runs importers, post-processors, texture compression, surface
   packing, VT stack building and prefab instantiation. Reimplementing that in
   Python means reimplementing the art pipeline, and every CS2 patch can change
   it silently. A packer that "works" would be a packer that happens to match
   today's encoding.
2. **The prefab graph is the content, not the bytes.** A train is
   `MultipleUnitTrainFrontPrefab` + N `MultipleUnitTrainCarPrefab` + M
   `RenderPrefab` LODs, wired by `$fstrref:"CID:…"`. Getting the bytes right but
   the graph wrong gives a package that loads and contains nothing placeable.
3. **The game already ships the code that does all of it, and it is public.**

## What the game ships (verified by decompile)

`Game.TestScenarios.dll` → `Game.Debug.Tests.TestScenarioAssetImporter` is the
game's *own* automated asset-import test harness. Its import helper is the whole
answer:

```csharp
// Game.TestScenarios/TestScenarioAssetImporter.cs
private async Task<AssetImportPanel.PrefabFactory> ImportAsset(string assetName)
{
    string projectRoot = Path.Combine("C:\\temp\\importerTestAssets", "Resources",
                                      "AssetImport", "ProjectFiles");
    string assetFolder = Path.Combine(projectRoot, assetName);
    World world = World.DefaultGameObjectInjectionWorld;
    return await AssetImportPanel.ImportAssets(
        projectRoot,                                  // Project Root ("ProjectFiles")
        assetFolder,                                  // the asset folder
        null,                                         // import seed (null = default)
        AssetImportPanel.Preset.None,                 // or .ExistingPrefab
        null,                                         // selectedTemplate
        world,
        TestScenario.log);
}
```

Every type it touches is `public` and lives in `Game.dll`, which every CS2 mod
already references:

| what | member | file |
| --- | --- | --- |
| import entry point | `public static async Task<PrefabFactory> AssetImportPanel.ImportAssets(…)` | `Game.UI.Editor/AssetImportPanel.cs:1251` |
| import core | `public static async Task AssetImportPipeline.ImportPath(…)` | `Game.AssetPipeline/AssetImportPipeline.cs:374` |
| prefab factory | `public class AssetImportPanel.PrefabFactory : IPrefabFactory` | `Game.UI.Editor/AssetImportPanel.cs:107` |
| the interface it satisfies | `public interface IPrefabFactory { T CreatePrefab<T>(string sourcePath, string assetName, int lodLevel) where T : PrefabBase; }` | `Game.AssetPipeline/IPrefabFactory.cs:5` |
| package writer | `public static async Task<PackageAsset> PackageHelper.CreatePackage(DependencyCollector, …)` | `Game.UI.Editor/PackageHelper.cs:25` |
| dependency walk | `public class DependencyCollector` with `AddAsset` / `CompileAllAssets()` | `Game.UI.Editor/DependencyCollector.cs:18,267` |
| preset enum | `public enum Preset { None, Building, …, StaticObject, AgingTree, SimplePlant, ExistingPrefab }` | `Game.UI.Editor/AssetImportPanel.cs:45` |

### There are no editor-only guards on this path

This was the critical question, and the answer is no:

* `EditorPanelSystemBase` (`Game.UI.Editor/EditorPanelSystemBase.cs:13`) does
  **not** override `gameMode`, so it inherits `GameMode.All` from
  `UISystemBase` (`Game.UI/UISystemBase.cs:19`). The import panel is not
  editor-scene-gated.
* `AssetImportPanel.ImportAssets` itself only needs `SharedSettings.instance?.editor`
  (null-safe: `editorSettings?.useParallelImport ?? true`) and
  `AssetImportPipeline.IsArtRootPath`, which is pure path arithmetic.
* `ToolSystem.ActivatePrefabTool` (`Game.Tools/ToolSystem.cs:263`) is a generic
  "iterate tools, try `TrySetPrefab`" with no game-mode check.
* `PrefabSystem` touches `GameManager.instance.gameMode.IsEditor()` only to
  suppress error popups (`Game.Prefabs/PrefabSystem.cs:816`).
* `GameManager.cs:1151` — `if (mode.IsGameOrEditor()) { await WaitForModsLoaded(); }`
  — so **mods do load in the Editor scene**, and the ECS world is
  `World.DefaultGameObjectInjectionWorld` (`GameManager.CreateWorld`, line 2471).

`AssetDatabase.user` is registered at boot by
`AssetDatabase.global.RegisterBuiltinDatabases()` (`GameManager.cs:1774`), which
calls `RegisterDatabase(user)` — so the target database exists regardless of
scene.

## The strategy: drive the real importer from a mod, expose it on localhost

```
   Python / MCP client            CS2 (Editor or Game scene)
   ───────────────────            ──────────────────────────
   POST /import  {folder}   ──→   AssetImportPanel.ImportAssets(...)
                                  → AssetImportPipeline.ImportPath(...)
                                     → real importer, real VT bake,
                                       real prefab graph, real .cid ids
   POST /package {name, root} ─→  DependencyCollector.AddAsset(...)
                                  PackageHelper.CreatePackage(...)
                                     → writes <name>.cok to
                                       <LocalLow>/.packages/
   GET  /prefabs            ←──   PrefabSystem / AssetDatabase.user query
```

The mod is a thin shim: an `HttpListener` on `127.0.0.1`, a queue drained from a
`SystemUpdatePhase.MainLoop` system (because `ImportPath` must run on the main
thread — it uses `MainThreadDispatcher`), and `TaskCompletionSource` to hand the
result back to the HTTP response.

The `.cok` then lands in the folder the game already watches
(`EnvPath.kPackagedDataPath` = `<LocalLow>/Cities Skylines II/.packages`,
`PackageAsset.kExtensions = { ".cok", ".cop", ".zip" }`, non-recursive watcher),
so the shipped asset is discovered exactly like a PDX Mods download.

## Consequences for the CS1 → CS2 port

* The Python side's job shrinks from "write the container" to "produce a correct
  **Asset Folder**": `<Name>.fbx` + `<Name>_LOD1.fbx` + the PNG set +
  `settings.json`. That is precisely what the cs2-devkit `cs2_asset_*` skills
  already validate.
* `.crp` extraction stays exactly as built (`tools/crp.py`, `tools/body.py`,
  `tools/dump.py`) — it is the only way to get the CS1 meshes and textures out.
* `tools/cok.py`, `tools/cs2fmt.py` (writer half) and the BC7 encoder become
  **optional**: useful as a byte-level oracle for testing, no longer on the
  critical path.
* Verification changes shape: instead of "does our packer round-trip", the test
  is "does `ImportAssets` return a prefab factory whose `rootPrefabs` contain the
  expected type with the expected triangle counts" — which is exactly what
  `TestScenarioAssetImporter` asserts, and we can assert the same way.
