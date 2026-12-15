# WORKFLOWS

Recipes that worked end to end, written for the next agent. Each entry names the
test that pins it. [Five-port results, images and limitations](docs/results/README.md).

## Vehicle imports: minimum game time

With the updated devkit, `/skill:cs2-vehicle-porting` is the checklist.
Use `cs2_asset_validate_vehicle` on each exported folder before boot. It
checks the rig and texture layout; keep the project checks below for
intended state, actual lower-level artwork and deployment.

1. Offline first. Confirm the Workshop ID and source manifest, not the directory
   nickname. For each new asset run the following, replacing the name as needed:
   ```bash
   python tools/vehicle_state.py preflight --name TTCT1SubwayCar --strict
   python tools/iterate.py ProjectFiles/TTCT1SubwayCar --baseline ref
   python tools/render.py ProjectFiles/TTCT1SubwayCar --lod 1 --views right,left,nose,tail --res 960x540 --samples 4
   ```
   Inspect the artwork and wheel positions. Good main views don't prove LOD1.
   See [per-port fixes and rebuild settings](OPTIMIZE.md).
2. Use the [test-city recipe](docs/TEST-CITY.md#operations): one lease, no
   autosave or manual saves, only the pinned GUID. If the intended prefab is
   already loaded, do **not** import over it. For a necessary re-import, stop
   that test session, back up only verified assets and sidecars outside all
   game scan paths, then reload the fixture. Never use prefix matching.
3. With a loaded pinned world, confirm the exact template via the bridge's
   loaded `/prefabs`. Call `cs2_asset_import` **serially**. Use absolute
   `ProjectFiles` and its direct child, preset `ExistingPrefab`, the [template
   in the table](docs/results/README.md) and the lowercase asset name for
   the seed of each of these six assets. No VT. The T1 car must be imported
   and configured first. These are vehicle clones, not StaticObjects.
   For the measured receipt shape, `expectedRootName: "TTCT1SubwayCar Mesh"`
   and `expectedRootType: "RenderPrefab"` check the car mesh only. A mismatch
   is reported after the import; inspect the job before any retry.
4. Check the root class and every mesh. A reply naming a RenderPrefab is
   not a transport readback. Inspect the plan, then write the imported asset
   only. `vehicle_state.py` saves typed meshes before registering the root.
   ```bash
   python tools/vehicle_state.py plan --name TTCT1SubwayCar --json
   python tools/vehicle_state.py apply --name TTCT1SubwayCar
   python tools/vehicle_state.py verify --name TTCT1SubwayCar --live --strict
   ```
   Repeat for the front and each bus. Re-verify after cold load: the prefab
   should still resolve the same car **names**, not the same ECS indices.
   The recorded GO train uses a different schema; see below.
5. For pixels, boot the test save with `--state-capture` once. With the
   capture mod opted in, bridge ready and lease already held, PowerShell:
   ```powershell
   python experiments/state-capture/parked.py --pid (Get-Process Cities2).Id --lane check --preset detail-2048 --stale-negative --prefab TTCT1SubwayCar --prefab TTCT1Subway --prefab TTCOrionVII --prefab GOMCID4505 --prefab TTCNovaLFS --prefab GOEnviro500
   ```
   Use your actual lane. Require all 12 IDs (six subjects × two sides),
   exact removal and all stale controls. Exit 2 requires human image review;
   1 is a failure. This is a different exit contract from `live_shot.py`.
   Close the session without saving before dropping the lease.

---

## Feature: generic bridge world routes (Cs2Bridge `BridgeWorld.cs`)

Asset-agnostic HTTP routes on the in-game bridge (port 8787), for any port or
asset-iteration loop, not just trains. The mod lives in the devkit now:
`C:\Users\dev01\RiderProjects\cs2-devkit\bridge\Cs2Bridge\`.

| route | body | does |
|---|---|---|
| `/prefab/set` | `{prefab, set:{"<path>":value}, save?}` | edit any prefab field; path `Comp.m_Field[name=X].m_Sub`, enums by name |
| `/prefab/save` | `{prefab}` | re-register + write the asset |
| `/prefab/ecs` | `{prefab, components?, buffers?}` | read the prefab entity's ECS data |
| `/object/place` `/object/list` `/object/remove` | | place/list/remove world objects; `place` reports `spawned`, `entity`, `version` and errors instead of lying (see the ordering gotcha below) |
| `/camera` | `{focusPrefab, view?: left\|right\|front\|back\|top\|three-quarter, angle?, relative?, zoom?}` | frame a placed object; views and `relative:true` angles are relative to the object's own heading, zoom fits its bounds, the placement tool is cleared so no ghost copy appears |
| `/editor/inspect` | `{prefab, arm?:true}` | open the inspector and arm its placement tool (`toolArmed` in the reply); then click the viewport |
| `/screenshot` | `{path}` | PNG of the game view, written at end of frame |

Tests: `tests/test_bridge.py::TestBridgeWorldContract` (offline),
`TestBridgeWorldLive` (`CS2_RUN_LIVE=1`). The offline class reads the bridge source
through `BRIDGE_SRC`, which defaults to the devkit copy
(`…\cs2-devkit\bridge\Cs2Bridge\Bridge.cs`) and honours `CS2_BRIDGE_SRC`; it skips
rather than fails if that file is absent, so this repo still tests green without the
sibling checkout.

**Fixed: `/object/place` used to return ok and spawn nothing.** The definition was
created after the only consumer had already run for that frame, and `CleanUpSystem`
stripped its `Updated` tag before the next one. The bridge is now registered with
`UpdateBefore<BridgeSystem, ModificationSystem>(MainLoop)` (devkit `787d70e`), so
`Pump` runs *before* `Modification1` and the definition is consumed in the same
frame. Verified in a loaded city: `POST /object/place {"prefab":"ParkBench01",…}`
→ `spawned:1, entity 63069`, then `/object/list` → `count 1`.

**Note on `/prefab/set` values.** A field whose type derives from `PrefabBase` takes
the NAME of a loaded prefab, and a write selector `[n]` with `n == Count` APPENDS
(cloning the last element) instead of failing — that is what makes a longer
`m_Carriages` expressible. `[n]` past `Count` still errors and names `Count`.

## Feature: ExistingPrefab template lookup

`/import` with `preset: ExistingPrefab` must find vanilla templates in the live
`PrefabSystem`; they are not in `AssetDatabase.user/packages`. The bridge now
tries `FindLoadedPrefab` first. Test: `test_bridge.py::TestTemplateLookup`.

## Gotcha: asset names may not contain `_`

`Colossal.AssetPipeline.AssetUtils.ParseName` splits file stems on `_` into
`theme_name_L#_WxD_Sub##_LOD#_material_suffix` and rebuilds the name to validate
it. `GO_MP36PH` parses as name `GO` + suffix `_MP36PH`, and
`GO_MP36PH_LOD1_ControlMask` then fails validation. The importer skips the whole
folder, and the import job reports **DONE, 0 root prefabs** with no error. The
reason is only in `Logs/AssetPipeline.log` and in a modal dialog in the editor.
**Use a single-token PascalCase name** (`GOMP36PH`). Test:
`tests/test_port_mp36ph.py::TestAssetFolder::test_asset_name_has_no_underscore`.

## Gotcha: CS1 DDS textures are upside down against their UVs

Unity uploads DDS bytes as-is, with row 0 at the bottom, and CS1 UVs assume
that. Pillow's DDS reader puts row 0 at the top. Unflipped, the MP36PH's livery
was on the wrong faces: the white swoosh ran over the roof, the logo was
smeared down one side, and one side was black. `tools/dump.py` now flips every
DDS map (`flippedVertically` in the manifest). Test:
`tests/test_crp.py::test_dds_maps_are_flipped_to_unity_row_order`.

**How to check a livery:** don't trust a single top-down shot. Use the views
`left`, `right`, `three-quarter`, then `{angle:{x:225,y:18}, relative:true}`
(front quarter, the same angle as the CS1 Steam preview) and
`{x:315}` (rear quarter), and compare them with
`out/<pkg>/textures/*_SteamPreview.png`. Pure `front`/`back` end-on views get
pushed above the roof by the camera's terrain clamp, so use quarter views
instead.

## Gotcha: a shared logo island reads mirrored on one flank, unless u is reversed

The MP36PH shipped for months with its "GO" emblem mirrored on every body asset,
and it was invisible to every check that looked at geometry: no vertex, normal or
winding was ever wrong. The defect is UV space, and it is worth understanding
because the asset family will do it again.

**What the artist did.** The side livery was authored as *two* atlas regions --
`u 0.08..0.37` for one flank and `u 0.63..0.92` for the other -- so the per-side
material reads correctly from either side. The logo decal is different: it is
ONE rect (`GOMP36PHCoach` `u 0.1815..0.6608`, the loco `u 0.2230..0.9864`)
sampled by BOTH flanks. A rect sampled with the same u direction from two
opposite sides must be mirrored on one of them -- and here it was mirrored on
both, because the quad's u also ran the wrong way for the shared rect.

**Why a 180 deg Y rotation does not fix it.** Reversing the body's travel
direction reverses the reading order along the body but leaves each glyph
untouched. What the render actually showed was each glyph mirror-imaged AND the
order reversed, which is a U reversal in the UV layer, not a rotation.

**The fix, and why it is per rect.** `tools/uvaudit.py` reflects u about the
rect's own u-centre for every logo rect the mesh samples mirrored, and
`tools/blender/rig_train.py` applies it to the UV loop layer while rigging, keyed
by each port's `logo_islands` in `ports/<Name>.rig.json`. Reflecting the rect
onto itself means every face keeps sampling exactly the same rectangle of the
atlas and only its direction reverses -- so nothing else on the body can move.
It works per rect rather than per face for a hard reason: faces of one quad share
corner slots, and reflecting them one at a time moves each shared corner twice
and shears the quad into a degenerate triangle.

Numbers: the coach's logo quads were `handedness -1.000`, `du/dz +-931.5`; the
loco's `-523.6`. After the repair, `+1.000` with `du/dz` negative on +X and
positive on -X (a viewer on +X has screen-right = -Z, on -X it is +Z). The cab's
nose badge is the same defect on a different axis -- normal along Z, so `du/dz`
is ~0 by construction there and only handedness can judge it (0.981..0.992
before, now positive).

**This supersedes the withdrawn check described in `docs/FAST-LOOP.md`.** That
one compared handedness *between* the two flanks, which flagged the cab (correct)
and cleared the loco (broken). Handedness per face against the quad's own
outward normal does not have that failure: it is a property of one face, and the
cab passes it. Pinned by `tests/test_uv_logo.py` (the shipped FBX) and
`tests/test_uvaudit.py` (the maths on synthetic quads).

**Looking at it:** `python tools/logo_render.py ProjectFiles/GOMP36PHCoach --check`
writes an atlas-island + starboard + port strip per asset; `--check` fails when a
flank's `du/dz` sign or a logo face's handedness is wrong. No Blender, no game.

**A UV fix needs a re-import to reach the game.** It is not a texture change: the
PNGs are untouched, and the importer bakes the UVs into
`ImportedData/<Name>_<hash>.Geometry` (`AttributePackingPostProcessor`, logged as
`{"dropFloatBits":8,"octaNormalsTangents":true,"halfUVs":[...]}`). The deployed
prefab reads that baked geometry, so after re-exporting the FBX the asset folder
must be imported again — same as any mesh change, and it resets the hand-set bone
roles, stats and `m_Carriages`, which have to be replayed. Evidence that the old
baked copy is what the game holds: the `GOMP36PH_*.Geometry` files are dated
2026-12-12/13, while the corrected FBX is 2026-12-14 01:34.

## Gotcha: importer LOD levels are per-file, and nothing is generated

A `_LODn.fbx` in the asset folder becomes its own `RenderPrefab`
(`<Name>_LODn Mesh`) and one more entry in the base mesh's
`LodProperties.m_LodMeshes`. The importer will NOT synthesise a missing LOD2:
`LODPostProcessor`'s default for both `LOD1` and `LOD2` is `mode = Skip`
(`Colossal.AssetPipeline`, `LODPostProcessor.PostProcessSettings.GetDefault`), and
the level comes from the FILE NAME (`AssetUtils._ParseLOD` accepts only a 4-char
`LOD<digit>` token). So an FBX added *after* the last import is silently absent
until the folder is re-imported — check the live buffer, not the folder:
```
POST /prefab/ecs {"prefab":"<Name> Mesh_<hash>","buffers":["LodMesh"]}
```
`GOMP36PH` had a single entry because its LOD2 was written seven hours after the
import. Importing a renamed copy of the folder (`GOMP36PHLODTEST`) proved the
mechanism: three assets, `GOMP36PH_LOD2 Mesh` at `m_IndexCount 900`, two
`LodMesh` entries.

## Gotcha: an unattended launch straight into a save

`cs2_restart` stops at the main menu and takes no `loadLastSave` flag, and
`-continuelastsave` only fires `LauncherContinueGame()` (it needs the Paradox
launcher). The reliable trick is the game's own one-shot arg file: write
`-startGame=<AssetDatabase GUID>` into `%CSII_USERDATAPATH%\runOnce.txt` —
`GameManager` concatenates that file into the command line and then deletes it —
and call `cs2_restart {waitForLoad: true}`. The GUID is the `SaveGameMetadata`
asset id (`cs2_game_status` prints it for a load). Use only the pinned ID
`c51c00000000000000000000000000a1` for `CS1CRP Test City`, not a `.cid`
hash and never the ID of a personal save. Stay offline without this fixture.
The flag must be in dash form; a bare `continuelastsave` parses to `false`.

The bridge now REFUSES this before it queues anything — `StartImport` opens every
`ImportedData/<asset>*` file exclusively and returns `asset '<name>' is in use by
the running game (held: …Geometry); restart the session or pick another name`. A
renamed copy of the folder imports fine and is the safe way to try an asset change
without touching the deployed one (that is how the LOD2 import path was proved).

If you do need the same name, stop the game first: a second import while loaded
fails part-way with `IOException … .Geometry: being used by another process`,
leaving a mix of new textures and old geometry behind a modal dialog. Move
`ImportedData/<Name>*` aside, relaunch and import once, then re-apply the
`/prefab/set` steps — the import resets bone roles, stats and `m_Carriages`.

## Gotcha: a leftover VT atlas crashes boot

An earlier `convertToVT` test import left an empty
`%CSII_USERDATAPATH%\StreamingData~\TS512_MB3.MidMips` (44 B). On the next boot
`AtlasMaterialsGrouper.IsDuplicate` throws *"Can't test if a material is a
duplicate with registered materials"* inside `GameManager.Initialize` (through
Write Everywhere's `ResetVT` patch), and the game hangs behind the crash
handler. Fix: move that file and its `.cid` aside (backup in
`scratch/vt-backup/`); the game rebuilds it.

---

## Ported: GO Transit MP36PH locomotive (`GOMP36PH`)

Source: CS1 workshop 1757945945, `GO MP36 Classic 8-Car.crp`.
Result: `GOMP36PH`, a `MultipleUnitTrainFrontPrefab` cloned from
`NA_TrainPassengerEngine01`, with our mesh, a 4-bone rig with vanilla roles,
diesel stats, and placeable in the asset editor (screenshot
`scratch/gomp36ph_editor.png`).
Test: `CS2_RUN_LIVE=1 python -m pytest tests/test_port_mp36ph.py -q` (10 pass).

1. **Dump** the `.crp` (`docs/HOW-TO-DUMP-CS1.md`) into
   `out/GO_MP36_Classic_8-Car/`. DDS maps must be flipped vertically (the dump
   now does this). Textures come from `tools/tocs2.convert_texture_set` on the
   material's `_MainTex`/`_XYSMap`/`_ACIMap` (MP36PH:
   `*_7fe8f609`/`*_74018023`/`*_c88cafad`). The conformed mesh, LOD1 and converted
   texture set are in `scratch/orig/MP36TestCar*`. CS1 stats are in
   `manifest.json` (`m_maxSpeed` 24, …).
2. **Rig** with Blender: `blender -b --python tools/blender/rig_train.py --
   ports/GOMP36PH.rig.json`. The spec gives the bone prefix (= asset name),
   bogie/walkway positions in game-space metres, `flip_front` so the cab
   faces +Z, and `logo_islands` for the UV repair described under "Gotcha: a
   shared logo island reads mirrored on one flank". The rig is rigid per-island
   weights, with every FBX node at identity. Bones: `GOMP36PH_RootBone`, `_BogieFront`, `_BogieRear`,
   `_WalkwayRear` (a front engine has no front walkway).
3. **Assemble** `ProjectFiles/GOMP36PH/`: `GOMP36PH.fbx`, `GOMP36PH_LOD1.fbx`,
   `GOMP36PH_LOD2.fbx` (300 triangles) and the texture set. Check both
   lower meshes' texture aliases in `settings.json`.
4. **Validate** with `tools/iterate.py ProjectFiles/GOMP36PH --baseline ref`,
   including the local glyph check; see [GO recovery](docs/LOGO-ACCEPTANCE.md).
5. **Only when replacing a stale member:** use the pinned fixture, an
   installation-wide lease and the [member-specific backup procedure](docs/LOGO-DEPLOY.md).
   The existing engine needs no second import to fix coach UVs.
6. **Import a new or backed-up engine as a train clone:**
   `cs2_asset_import {projectRoot: …/ProjectFiles,
   assetFolder: …/ProjectFiles/GOMP36PH, preset: ExistingPrefab, template:
   NA_TrainPassengerEngine01}`. That creates `GOMP36PH` (train),
   `GOMP36PH Mesh`, `GOMP36PH_LOD1 Mesh` and `GOMP36PH_LOD2 Mesh`.
7. **Set bone roles.** The importer copies roles only from an existing
   `ProceduralAnimationProperties`, so all four arrive as `None`. Set them on
   all three meshes. For example:
   ```
   POST /prefab/set {"prefab":"GOMP36PH Mesh","save":true,"set":{
     "ProceduralAnimationProperties.m_Bones[name=GOMP36PH_BogieFront].m_Type":"TrainBogie",
     "ProceduralAnimationProperties.m_Bones[name=GOMP36PH_BogieRear].m_Type":"TrainBogie",
     "ProceduralAnimationProperties.m_Bones[name=GOMP36PH_WalkwayRear].m_Type":"VehicleConnection"}}
   ```
   Then repeat for `GOMP36PH_LOD1 Mesh` and `GOMP36PH_LOD2 Mesh`.
8. **Port stats AND wire the coaches, then save the prefabs, never the city.** The template is a 320 km/h
   electric; these are the CS1 asset's own diesel figures (`m_maxSpeed` 24 m/s ×
   3.6 = 86.4 km/h, accel 1, braking 2). Rationale in `docs/MP36PH-PHYSICS.md`.
   `POST /prefab/set {"prefab":"GOMP36PH","save":true,"set":{"m_MaxSpeed":86.4,
   "m_EnergyType":"Fuel","m_Acceleration":1,"m_Braking":2}}`.

   The carriage list needs one entry per car type. The asset ships ONE entry (the
   vanilla `NA_TrainPassengerCar01`, 6…6). Append with `[Count]` — that selector
   clones the last element and grows the array — then write only what differs, and
   use a prefab NAME for a prefab-typed field:
   ```
   POST /prefab/set {"prefab":"GOMP36PH","set":{
     "m_AddReversedEndCarriage":false,
     "m_Carriages[0].m_Carriage":"GOMP36PHCoach",
     "m_Carriages[1].m_Carriage":"GOMP36PHCab",
     "m_Carriages[1].m_MinCount":1, "m_Carriages[1].m_MaxCount":1}}
   POST /prefab/save {"prefab":"GOMP36PH"}
   ```
   `/prefab/save` is not optional: `set` alone mutates the live object and is lost
   on the next load. Confirm on disk by grepping the saved
   `ImportedData/GOMP36PH/GOMP36PH_*.Prefab` for `"m_Carriage"` — you want one
   `$fstrref:"CID:…"` per entry, not an inline object graph.
9. **Verify** the engine using `python tools/asset_reimport.py verify --name GOMP36PH`
   in the pinned city. Check two lower LODs, 900 indices at LOD2, typed
   roles, Fuel, 86.4 km/h and two rows, six coaches plus one cab. Use the
   [cold glyph crops](docs/LOGO-ACCEPTANCE.md#6-cold-load-evidence) to
   distinguish the locomotive from the three separately imported cars.

**Then test movement.** `python tools/testcity.py consist --timeout 42`
requires the actual eight vehicles and four samples of the marked controller.
A static engine, an unrelated train and a good-looking prefab are not evidence
of motion. [Results](docs/results/README.md) show the controller and the
time series. This test does not create a service line.
