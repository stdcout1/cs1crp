# How much of the retail pipeline needs a player?

**Geometry decode does not. A placed vehicle image still needs a rendering world.** On this Windows x64 install, the real Colossal FBX front end decoded the three GOMP36PH meshes in a .NET process. Its vertex/index counts and referenced-vertex bounds agree with three independently saved CS2 `.Geometry` headers. **Zero Cities2 seconds; median 138 ms wall for a fresh probe process.** No screenshot, prefab import, or simulation is implied.

## Reproduce the small offline experiment

From the `e593b86` worktree plus this experiment, Git Bash, .NET 9 SDK, Python ≥3.10, installed managed/native binaries and the already-imported GOMP36PH. Neither building nor running deploys anything. The working inputs are read-only; negatives use temporary copies under this directory. No pytest collection, game tools, bridge or user settings.

```bash
cd experiments/headless-audit
dotnet build StockProbe.csproj -c Release
# Shell expands the two input paths before env unsets the variables. No game starter on this code path.
env -u CSII_INSTALLATIONPATH -u CSII_USERDATAPATH -u CS2_BRIDGE_URL -u CSII_BRIDGE_URL \
  python -I -S controls.py "$CSII_MANAGEDPATH" "${CSII_USERDATAPATH}/ImportedData"
```

`controls.py` is the acceptance check; the lower-level `dotnet bin/Release/net9.0/StockProbe.dll "$CSII_MANAGEDPATH" ../../ProjectFiles/GOMP36PH` just emits facts. Review a **new stdout** result, not the committed `receipt.json`. Five timed, separately spawned .NET processes (OS caches not flushed, build and Python comparison excluded). The recorded median is 137.851 ms, range 136.519–150.139 ms; per-file times include managed summarization and first-call JIT. `receipt.json:4–28,99–112`: native plugin loaded, Game assembly not loaded, no UnityPlayer/D3D11/D3D12/DXGI/Vulkan/OpenGL DLL in that process at sample. Not a GPU profiler nor a claim that no other session exists on the PC.

| State of GOMP36PH (source bytes) | Native vertices / indices | Saved vertices / indices | Largest axis error in indexed AABB |
|---|---:|---:|---:|
| LOD0 | 2378 / 5310 | 2378 / 5310 | 1.92e-6 m or less |
| LOD1 | 1197 / 1857 | 1197 / 1857 | 1.92e-6 m or less |
| LOD2 | 580 / 900 | 580 / 900 | 1.92e-6 m or less |

* `receipt.json:30–88,113–207`: actual input hashes, three render-prefab hashes and geometry CIDs/content hashes, exact AABBs, four named bones per FBX. `StockProbe.cs` uses `FBXImporter.ImportSettings.GetDefault()` and the shipping `NativeModelImport.LoadFromMemory`, not a reimplementation of FBX. `controls.py:38–64` follows each render prefab's `m_GeometryAsset` **to the sidecar CID**, not its filename hash. Header layouts: `tools/cs2fmt.py:68–83,189–214`. It does **not** decode the saved mesh payload.
* Controls (`receipt.json:17–28`): an empty/duplicated result, another request's receipt, and an empty file all reject. A real LOD2 renamed to LOD0 **decodes successfully** and is nevertheless rejected: `native 580/900 != header 2378/5310`. Shift just the saved LOD0 bounds centre 10 cm in a temporary copy and counts still match but the comparison rejects (`0.09999985 m`). One source row per declared LOD, same request and source digest, one full-range submesh, expected bone names, matching counts and bounds within 1e-5 m. No wildcard success on zero assets.
* This is a counterexample to “every retail asset fact needs a rendered bootstrap,” not to “a rendered scene needs a graphics device.” Matching these fields is **not** equal topology, UVs, livery, material slots, typed bone roles, current registration, live LOD selection, or proof the source was imported this session. Material-only changes can pass this check. Other lanes own the serialized-blob render, prefab field/ECS verification and image captures.

## What actually happened in the retail player (supervisor's trials)

Below, `R` = `out/asset-lab/20261214-171511`; these are **not** launches by this lane. Game 1.7.0f1 (1452.d68f), WindowsPlayer Unity **2022.3.71f1**, not the modding toolkit's editor version. Fixture hash in `R/warm-control.json:3–5`; assembly/plugin hashes in `receipt.json:92–97`.

| Mode | Furthest relevant evidence | Verdict |
|---|---|---|
| `-batchmode -nographics`, regular and `--disableModding` | `R/null/native-player.log:5–11,24–30`: Null, Compute: False. Both `fatal-evidence.txt:5–13`: `GraphicsBuffer.Target.Structured` in `BatchMeshSystem.ResizeShapeBuffer` / `OnCreate`; each `trial.json` says `loadedPinned:false`. | Blocked during ECS system construction, **before** the pinned city. Not “simulation runs, but screenshots black.” 120.188/41.093 s were observation windows, not load times. |
| `-batchmode` only | `R/batch-gpu/native-player.log:5–13,20–30`: RTX 4070, D3D11, Compute: True. `trial.json:33–47`: zero observed windows, pinned **loading** at 63.97 s, not loaded at 225.109 s. `phase-evidence.txt:51–69,104–119`: MoveIt/QKeyboard error and broken MIT system at save preload. | Windowless GPU bootstrap is real. This configuration didn't prove a world or a PNG. |
| `-batchmode --disablePdxSdk` | `R/batch-local/phase-evidence.txt:18–25`, `trial.json:35–40`: `EditorHierarchyUISystem.GetSystemsForContextActions` FATAL, not loaded. | Removing the SDK is not isolating a playset. Don't repeat it. |
| Normal unattended GPU | `R/gpu-capture-launch.json:2–5` pins the save; `R/gpu-phase.txt:1–5` reads back `in-city`, `Game / LoadGame`, the same GUID. Earlier `R/warm-control.json:5–36,37–47`: 0.1645 s warm read, Game mode, 6+1 buffer, absent prefab rejected. | Runtime load and data controls, **not** a capture of every state; no GPU cold-boot timing inferred from a warm read. |

[Unity 2022.3 Player arguments](https://docs.unity3d.com/2022.3/Documentation/Manual/PlayerCommandLineArguments.html) distinguish no display/input (`-batchmode`) from not initializing a graphics device (`-nographics` in batch). The failure here is in a **required call path on this build**, not inferred from missing documentation: `Game.SceneFlow/GameManager.cs:625–684,2479–2485` calls `CreateSystems` before `AutoLoad`. `Game.Common/SystemOrder.cs:677` registers `BatchMeshSystem`, `Game/UpdateSystem.cs:158–161` calls `GetOrCreateSystemManaged`, and `Game.Rendering/BatchMeshSystem.cs:328–336,1760–1770` allocates the structured buffer in `OnCreate`. In contrast, `--disableThumbnails` selects a placeholder for missing icons in `Game.UI/ImageSystem.cs:100–114`; it does not remove that allocation. This doesn't rule out a different build, a modified system schedule, or another GPU implementation. None is a measured substitute.

## One session-only GPU control to distinguish the two observed failures

**Supervisor only, optional, not an instruction to boot.** If no conflicting `runOnce`/launcher args, tested pinned save hash, autosave off, local bridge/fixture installed and lock held: one A/B against the recorded `batch-gpu` arm, same `-batchmode -noSplash -startGame=c51c00000000000000000000000000a1 -logFile <fresh-absolute-log>`, **add `--disableModding --disableCodeModding-` in this order**. No `-nographics`, `--disablePdxSdk`, playset selection/edit, `continuelastsave`, benchmark or editor. This is not a per-mod allowlist; any locally installed code/injector can still interfere.

* **Measured parser, predicted boot:** `receipt.json:208–252` drives the shipped `Mono.Options.OptionSet` with the assignments from `Game.SceneFlow/GameManager.cs:421–433`. Ordered pair → `disableModding=true, disableCodeModding=false, disablePDXSDK=false`. Reverse order, bare `--disableModding`, or `=false` leaves code disabled. Put the ordered pair on the actual argv: `GameManager.cs:357–367,476–485` appends additional/`runOnce` tokens from a `HashSet`, not an ordered interface. This probe does not execute the retail `GameManager` callback or validate mods loaded.
* **Why it might work:** `GameManager.cs:648,1389–1405,1413–1422,1439–1443,1464–1477,1583–1599` keeps PdxSdk, skips subscribed-mod DB sync/registration and creates the code mod manager **enabled**. Contrast `Game.UI.Editor/EditorHierarchyUISystem.cs:1093–1097`, which dereferences the SDK. `Game.Modding/ModManager.cs:245–265,402–430` enumerates available executable assets. The active playset can still be *listed* (`:367–385`) without its subscribed code having executed; check actual initialization, not just its name in a log. This experiment does not edit that playset.
* **Falsify promptly:** log effective flags, real renderer+compute, actually loaded local code, absence of MoveIt/SDK FATAL, then **both** completed loading of the pinned GUID and an independent fresh GOMP36PH prefab read/missing-name refusal. Stop on FATAL or at a 150 s budget; a timeout is “not demonstrated”, not “impossible”. Only a session-bound PNG of the declared subject/state from a real render target can certify pixels; desktop capture of a nonexistent window cannot. Fall back to one normal unattended GPU session for all runtime rows, not one boot per row. No visual pass from this lane.

## Other candidates and evidence limits

* **Prefab data before a city?** A *data-only prediction*, useful if already at a fresh main menu: `Game.SceneFlow/GameManager.cs:667–676,2003–2036` registers prefabs before the save decision; `:1157–1161,1318–1329` initial main menu uses null asset, skips simulation load. `:315–323,2488–2494`, `Game.Common/SystemOrder.cs:56,1067`, `Game.Prefabs/PrefabSystem.cs:761–765`, `Game.Prefabs/PrefabInitializeSystem.cs:117–120,183` lead to `MultipleUnitTrainFrontPrefab.LateInitialize` (`Game.Prefabs/MultipleUnitTrainFrontPrefab.cs:38–55`). To confirm without a new launch, parent could compare the actual class and 6+1 `VehicleCarriageElement` plus missing-name control in independently read `MainMenu` mode. World **name** `Game` alone proves nothing (`GameManager.cs:2466–2475`). Never substitutable for track, layout or screenshot; don't launch using an unspecified/continued save.
* **CLI and test framework:** recursive `find "$CSII_INSTALLATIONPATH" -iname '*.exe'` (use `cygpath -u` in Git Bash) found the desktop player, crash handler, two launcher executables, `vswhere`, `ModPostProcessor`, `ModPublisher`. A bounded file inventory, not proof no other runner exists. In shipped `Colossal.TestFramework.dll`, `TestScenarioSystem.Create`/`RegisterScenarios` register steps (`:70–94,140–155`); `AutomationClientSystem` waits for first main menu for category execution (`:277–286,369–380`); `GameManager.cs:625–636,749–757` still bootstraps and updates the world. `Game.TestScenarios.dll` `Game.Debug.Tests.TestScenarioAssetImporter:18–53` syncs resources to `C:\temp\importerTestAssets` and uses `World.DefaultGameObjectInjectionWorld`/`AssetImportPanel.ImportAssets`; not a standalone read-only validator. In `Game.UI.Editor/AssetImportPanel.cs:1251–1269`, import targets `AssetDatabase.user`; `Game.AssetPipeline/AssetImportPipeline.cs:2122–2140` saves geometry and assigns it to a render prefab. Our probe stops strictly **before** that.
* **Previews are not proof of states:** `Game.UI.Menu/AssetUploadPanelUISystem.cs:1261–1270` enumerates original/existing assets, `Game.UI.Editor/AssetPicker.cs:42–52` can pick a file, and `Game.UI.Thumbnails/ThumbnailCache.cs:72–85,162–169` keys by name/size and loads atlas entries. Conversely, `Game.Rendering.Thumbnails/ThumbnailCaptureSpike.cs:282–303,440–442,482–499` genuinely renders an entity with `Transform`, `PrefabRef` and geometry via render texture/readback. It still needs the world, camera, target and graphics device. `Game.SceneFlow/GameManager.cs:1986–1990` initializes thumbnail cache *after* creating systems.

## Finite completeness, not “all possible game states”

Declare **before running** the finite set of IDs with evidence tiers, fixtures, predicates and views. Here the implemented IDs are exactly `FBX.GO.{LOD0,LOD1,LOD2}`; `controls.py` requires a one-to-one match even in the negative cases. There are **zero runtime PNG rows tested here**, not “all zero passed.” For a parent-declared visual pair such as `placed.GO.day.{left,right}`, each required row needs its own fresh receipt: run nonce/PID + fixture and asset identity; post-mutation frame/tick; same entity **and prefab** with independent transform/camera/lighting (and LOD if claimed); new PNG path/hash/size and subject-specific ROI or ID/mask evidence. Reject missing/duplicate rows, stale captures, placeholders, blank/occluded/wrong-side/other-prefab images; change just camera side or hide the target as a content negative. Independent image judgment or validated reference crop is still required for livery. File hash/nonblank pixels alone certify neither state nor subject.

A standalone decode or serialized-blob render can witness **source or previously saved rest-pose** facts, not dispatch, rolling around a curve, doors, night lighting or live LOD choice. Add such a row only with a reproducible trigger, observed runtime predicate and capture; otherwise explicitly `not-tested`/`blocked`. Equality of accepted IDs to the **nonempty predeclared required set**, with no surrogate counted for a runtime row, is the stopping rule.

### Source lookup

Relative `Game.*/*.cs` references above are ILSpy's build-matched devkit corpus at `C:/Users/dev01/.cache/cs2-devkit/corpus-bc470a5dea6ca917`. For adjunct assemblies, line numbers refer to `ilspycmd 9.1.0.7988 -t <fully-qualified-type> <dll> | nl -ba`; e.g.:

```bash
m=$(cygpath -u "$CSII_MANAGEDPATH")
ilspycmd -t Mono.Options.OptionSet "$m/Colossal.Core.dll" | nl -ba | sed -n '446,466p;495,506p'
ilspycmd -t Colossal.AssetPipeline.Importers.FBXImporter "$m/Colossal.AssetPipeline.dll" | nl -ba | sed -n '40,52p;97,124p;381,402p;416,449p'
ilspycmd -t Colossal.AssetPipeline.Native.NativeModelImport "$m/Colossal.AssetPipeline.Native.dll" | nl -ba | sed -n '194,234p'
ilspycmd -t Game.Debug.Tests.TestScenarioAssetImporter "$m/Game.TestScenarios.dll" | nl -ba | sed -n '18,53p'
```
