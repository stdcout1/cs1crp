# TODO

Open work for the CS1 → CS2 port. Recipes for finished work are in `WORKFLOWS.md`;
where everything lives is in `docs/PROJECT-MAP.md`.

## Vehicle wave — verified 2026-12-14

- [x] Import Toronto T1 (front + car), GO Enviro 500, GO MCI D4505,
  TTC Nova LFS60 and TTC Orion VII. [Six cold ECS receipts and parked views](docs/results/README.md).
  Nova is a rigid approximation. No bus or subway service test is claimed.
- [x] [Re-import the three GO car variants](docs/LOGO-ACCEPTANCE.md),
  preserve the engine byte-for-byte and reject the logo-only mirror regression.
- [x] [Prove controlled movement](docs/TEST-CITY.md#the-moving-go-test):
  1 + 6 + 1, 40.60 m and 42.24 m runs. No scheduled line.
- [x] Pre-commit preflight, per-asset render baselines, manual LOD selection,
  headless saved-data checks, main-menu scenarios and unattended GPU PNGs
  with stale controls. [Measured testing improvements](OPTIMIZE.md).

Only the pinned test city is allowed. The older measurements below are history,
not instructions to reopen the operator's cities.

## MP36PH (`GOMP36PH`) follow-ups

- [x] **Re-dump the 8-Car package.** Done: 26 textures, 24 DDS with
  `flippedVertically: true` and the 2 PNGs correctly unflagged;
  `textures/MainTex_7fe8f609.png` md5 `06129f69983025890d08cddfa2b14662` is
  byte-identical to `scratch/flipped/`. (was: unflipped DDS maps from before the
  `tools/dump.py` fix)
- [x] **Port the bilevel coaches** (and the cab car) from the same `.crp`. Done:
  `ProjectFiles/GOMP36PHCoach`, `GOMP36PHBikeCoach` and `GOMP36PHCab` are imported
  as `MultipleUnitTrainCarPrefab` clones of `NA_TrainPassengerCar01` (+ `_LOD1 Mesh`
  each), and `GOMP36PH.m_Carriages` is wired and saved — entry 0 → `GOMP36PHCoach`
  (6…6), entry 1 → `GOMP36PHCab` (1…1), verified in the saved
  `ImportedData/GOMP36PH/GOMP36PH_000ef3b8…Prefab` as
  `CID:e7f302ba4329039870e9562ab77926c7` / `CID:d0ec09583c4de25c16a6b826b3e5c5f4`.
  The live ECS agrees — `POST /prefab/ecs {"prefab":"GOMP36PH","buffers":
  ["VehicleCarriageElement"]}` returned three elements at the time (coach 6…6
  Random, cab 1…1 Random, and the trailing reversed engine from
  `m_AddReversedEndCarriage`), so `PrefabSystem` re-ran `LateInitialize` on the
  longer array rather than caching the old one. **That third element was the bug,
  not the proof** — see the loco-hauled item below; the buffer now holds two. In
  DemoCity the consist renders
  with the GO bilevel bodies and the cab car
  (`scratch/todo-verdicts/curve-20deg.png`). How: `/prefab/set` gained a
  prefab-name value and a `[Count]` append (devkit `c720099`), then `/prefab/save`;
  without the save the array changes live but never persists.
- [x] **See the bogies follow track in a running city.** Done: 39 `GOMP36PH`
  trains run in DemoCity, and the consist articulates through curves —
  `scratch/todo-verdicts/curve-20deg.png` (two bilevel bodies at different angles
  to each other on a curving elevated track) and `plancurve.png`. Bone roles read
  back from the live mesh prefab: `GOMP36PH_RootBone` None,
  `_BogieFront`/`_BogieRear` TrainBogie at z +5.80/−5.76 y 0.48,
  `_WalkwayRear` VehicleConnection at z +9.405 y 1.9. Movement was measured, not
  assumed: consecutive `/object/list` samples 0.4 s apart give 24.6–25.8 m/s and
  6–25° of heading change across the sample window on the curved sections.
- [x] **Confirm the physics numbers.** Decided 86.4 km/h / accel 1 / braking 2 /
  `Fuel`: the CS1 asset's own figures, because CS2's `m_MaxSpeed` is km/h and CS1's
  `m_maxSpeed` is m/s (×3.6), while accel/braking are m/s² in both. The "320" in
  the old note was CS1 *passenger capacity*, not a speed; CS2's real vanilla 320 is
  a 320 km/h electric MU. Evidence and the "what would change it" list are in
  `docs/MP36PH-PHYSICS.md`; `tests/test_mp36ph_physics.py` keeps the doc, `STATS`
  and the packaged `.cok` in agreement.
- [x] **LOD2.** The premise was wrong: the importer does NOT generate a LOD2 —
  `ProjectFiles/GOMP36PH/GOMP36PH_LOD2.fbx` (300 tris) is authored and IS consumed
  when present (proved by re-importing a renamed copy as `GOMP36PHLODTEST`: three
  assets arrived, `GOMP36PH_LOD2 Mesh` with `m_IndexCount 900`, and the engine mesh
  got TWO `LodMesh` buffer entries). The original engine had been imported seven hours before its
  LOD2 was written. The re-import below closed that gap.
- [x] **The re-import itself.** Done: `tools/asset_reimport.py run GOMP36PH`
  (`record → stop → backup → boot → import → replay → verify`) took the engine
  folder from one `LodMesh` entry to two and registered `GOMP36PH_LOD2 Mesh` with
  `m_IndexCount 900`. Two things it taught, both now coded in:
  * the importer resets `m_AddReversedEndCarriage` to the template's `true` along
    with bone roles and stats, so replay writes it too (step 2b) and `verify`
    asserts it plus the ECS element count it implies — otherwise every re-import
    would silently restore the tail engine;
  * backups defaulted to a folder *inside* the game's scan root, which made the
    next boot load the backups as assets. `backup_dir()` now returns
    `<repo>/out/imported-backups` (override `CS1CRP_BACKUPS`), outside the scan
    path, and `tests/` pins that.

## Consist: the engine rode at both ends

- [x] **GOMP36PH is loco-hauled, not a multiple unit.** It was cloned from
  `NA_TrainPassengerEngine01`, i.e. `MultipleUnitTrainFrontPrefab`, whose
  `m_AddReversedEndCarriage` defaults `true`. `LateInitialize`
  (`MultipleUnitTrainFrontPrefab.cs:52-56`) then appends exactly one extra
  `VehicleCarriageElement(entity, 1, 1, Reversed)` *pointing at the engine
  itself*, and `TransportVehicleSelectData.cs:270-289` materialises it as a second
  copy of the engine facing the other way. So the loco pulled from one end and
  pushed from the other. Fixed by setting the field `false`: ECS
  `VehicleCarriageElement` went **3 → 2** (coach 6…6 Random, cab 1…1 Random).
  **The lever is the field, not the prefab class.**
- [x] **`TrainEnginePrefab` is the other way, and it does not fit here.** It is
  genuinely the vanilla loco-hauled type — `EU_/NA_TrainCargoEngine01` are it,
  `m_MinEngineCount`/`m_MaxEngineCount` 2–2, `m_Min`/`m_MaxCarriagesPerEngine` 6–6
  — but it carries `m_Carriages` not at all, so it can only express "N identical
  coaches of the `m_Tender` type", never "six GO bilevels plus one cab car". It is
  the right type for a cargo train, the wrong one for this consist.
- [x] **No vanilla prefab ships `m_AddReversedEndCarriage: false`.** Both
  `EU_TrainPassengerEngine01` and `NA_TrainPassengerEngine01` read `true`; the
  cargo engines are a different class that has no such field. So the loco-hauled
  shape is the *unshipped branch* of that `if` — which is why `prefabcheck` reports
  it as INFO rather than WARN. The controlled movement runs above verified
  the actual layout without a second locomotive.
- [x] **`prefabcheck` now reads the field instead of the class name.** It used to
  warn on `MultipleUnitTrainFrontPrefab` alone, which would have kept warning after
  the fix. It also gained `_bool_field()`: the existing `_field()` casts to float
  and returns `None` for a JSON boolean, which made "absent" and "false" the same
  answer — the one distinction that matters here.

## In-game bridge (`cs2-devkit/bridge/Cs2Bridge`)

The bridge mod now lives in the devkit so its code sits next to the client that
speaks to it: `C:\Users\dev01\RiderProjects\cs2-devkit\bridge\Cs2Bridge\`
(`Bridge.cs`, `BridgeWorld.cs`, `MiniJson.cs`, `Cs2Bridge.csproj`). Build and deploy
it from there with `cs2_build bridge/Cs2Bridge`; the contract tests here
(`tests/test_bridge.py`) read the same files through `BRIDGE_SRC`, or
`CS2_BRIDGE_SRC` if it moves again.

These three are **bridge** bugs, not cs1crp bugs, and they travel with the source:

- [x] **Fix `/object/place`.** Fixed and proved live. Cause: the bridge registered
  with `UpdateAt<BridgeSystem>(MainLoop)`, i.e. *after* `ModificationSystem` pumped
  this frame's `Modification1`, so the definition missed the only consumer and
  `PrepareCleanUpSystem` + `CleanUpSystem` stripped `Updated` in the same frame —
  inert forever. Fix (devkit `787d70e`):
  `UpdateBefore<BridgeSystem, ModificationSystem>(MainLoop)`. Proof:
  `POST /object/place {"prefab":"ParkBench01","position":{…}}` →
  `spawned:1, entity 63069`, and `/object/list` then reported `count 1` with that
  entity (DemoCity, 20:51).
- [x] **Deploy the end-view zoom change.** Deployed (`787d70e` build is the
  running DLL) and the question answered: `front`/`back` are NOT usable for
  inspecting an end. `scratch/todo-verdicts/cam-front.png` looks down on the roof
  radiators — the terrain clamp lifts the eye above the body no matter the zoom
  (`clamp-z6/z10/z14.png` are all above the roof). `three-quarter` is
  (`cam-three-quarter.png`). The fitted zoom stays; the source note already says
  end views are silhouette-only.
- [x] **Re-import over a loaded asset.** Fixed refuse-only (devkit `a2ddf72`):
  `StartImport` opens every `ImportedData/<asset>*` file exclusively before it
  queues anything and returns `asset '<name>' is in use by the running game
  (held: …\GOMP36PH_LOD1_….Geometry); restart the session or pick another name`.
  Verified live: importing `GOMP36PH` over the loaded asset refused, and a renamed
  copy (`GOMP36PHLODTEST`) imported cleanly. Unload was deliberately not attempted
  — there is no unload API and the `.Geometry` handle is native.

## cs2-devkit

- [x] **Commit the uncommitted work.** All of it is committed on devkit `master`:
  `1ae29f8` (restart-hang budget, cancel signal, FATAL detection, direct
  `Cities2.exe` launch, SceneFlow phase log), `1bab61f` (`~/bin` ilspycmd),
  `3013c73` (template prefab + `BRIDGE_DEFAULT_PORT` 8321→8787 +
  `BRIDGE_PROBE_PORTS [8787, 8321]`), `36b7b63` (bridge into `bridge/Cs2Bridge`,
  `Port = 8787` at `Bridge.cs:72`), `bf075fb` (doc fixes), `a2ddf72`, `787d70e`,
  `c720099`. Independently reviewed by the council in two passes before the two
  bridge fixes were written.
- [x] **`/reload` pi** so the session picks up the stale-log fix in
  `cs2_restart`. Done by the operator; the committed source carries the fix
  (`src/core/tools.ts:889` `fresh()` mtime guard).

## Dump write-up (`docs/HOW-TO-DUMP-CS1.md`)

The doc covers procedure but not format, so a reader can't repair the tool
when a package defeats it. Keep the existing §1–§8 and add the following, each
backed by a test in `tests/test_crp.py` where the claim is checkable:

1. [x] **A container walk with real bytes.** Annotate the first ~96 bytes of
   the 8-Car package against `CRP_FORMAT.md` §1: magic `0x43525031`,
   `fileLength` (v6), `version`, `mainAssetName` (7-bit length prefix),
   `assetCount`, `dataStartOffset`. Show the wrong parse (offset read before
   count, 4 bytes early) next to the right one.
   Done: §9 of the doc; `test_doc_container_walk_8car_bytes` pins every offset and
   the wrong parse, `test_doc_container_hexdump_block_is_the_real_bytes` reparses
   the printed hexdump. Note the `0x43525031` magic and the `int64 fileLength` in
   this item came from the stale `CRP_FORMAT.md` §1 and are not in the file: the
   real header is `CRAP`, uint16 version, no length field (§9 records the drift).
2. [x] **The payload header** `(bool isNull, string type, string name)`. The
   name is on disk **once**, and re-reading it desynchronises the rest. Give a
   worked example with a byte offset.
   Done: §10, worked at file offset 10,552,939; `test_doc_payload_header_is_isnull_type_name_once`
   and `test_doc_rereading_the_name_desynchronises_the_mesh`.
3. [x] **The value dispatch** (`PackageSerializer.SerializeSingleObject`):
   `System.Single` is inline, enums take their underlying width, and an unknown
   `[Serializable]` class takes zero bytes. Explain why this means
   `cs1types.json` is needed, and what breaks without it.
   Done: §11, with the 0/1/4-byte table and the 8-of-56 degradation;
   `test_doc_value_dispatch_rules`,
   `test_doc_value_dispatch_byte_widths_on_the_wire`,
   `test_doc_without_type_index_eight_assets_fail`.
4. [x] **The two serializers.** The reflection stream (little-endian, per-field
   headers) vs `DataSerializer` (big-endian, shared tables, no header). Include
   the `implausible field count -2130772477` diagnostic as a worked failure.
   Done: §12, worked from the real 221-byte locale payload;
   `test_doc_locale_through_reflection_reader_gives_the_diagnostic`.
5. [x] **Backtracking** (`CRP_FORMAT.md` §7): why fixed-order bodies need it,
   the recovery strategy used, and what it costs.
   Done: §13 (candidate order, the four limits, and the cost section, whose
   recursion-limit figure stays unpinned on purpose because it tracks the
   interpreter); `test_doc_backtracking_never_fires_on_the_shipped_package`,
   `…_rewinds_a_dropped_class`, `…_does_not_cover_a_truncated_stream`,
   `…_exact_consumption_is_checked_afterwards`.
6. [x] **"When a package defeats you".** Extract a type with dnSpy
   (`…\1757945945\dnspy-mcp-headless\dnspy-mcp-headless.exe`) or `ilspycmd`,
   and extend `cs1types.json`.
   Done: §15, with the working `ilspycmd -t ModInfo` recipe (verified, v9.1.0.7988)
   and the dnSpy path written out in full with the caveat that it needs .NET 10;
   `test_doc_extending_the_index_by_hand_repairs_a_type`.
7. [x] **Document the DDS row-order flip** (now in `tools/dump.py`) in the
   texture section.
   Done: §14 "The flip"; `test_doc_dds_flip_is_exactly_a_vertical_flip` plus
   `test_doc_dds_maps_are_all_vertically_asymmetric` for all 24 maps.
8. [x] **A table of contents.**
   Done: the Contents list in the doc covers §0–§15;
   `test_doc_has_a_table_of_contents_covering_every_heading`.

## Open questions

- **Settings for a vehicle import.** ANSWERED — no. Only a decal reads
  `materialTemplate`: `SetupDecalComponent` returns immediately unless
  `lod.surfaces[0].template == "DefaultDecal"`
  (`Game.AssetPipeline/AssetImportPipeline.cs:2683`), and the field is only
  declared nullable in the settings schema (`:2902`). A vehicle or prop import
  needs no `SurfacePostProcessor` block at all; `GOMP36PH/settings.json` is
  `sharedAssets` only and renders correctly.
- **Scale check.** ANSWERED — compare against the vanilla sibling, not a citizen.
  Read `m_Bounds` from the imported mesh prefab with
  `POST /prefab {"prefab":"<Name> Mesh_<hash>","depth":4}` and compare with the
  vanilla prefab the asset replaces. Measured: `GOMP36PH` 2.792 × 4.194 × 18.810 m
  vs `NA_TrainPassengerCar01 Mesh` 2.992 × 3.836 × 20.660 m and
  `EU_TrainPassengerEngine01 Mesh` 2.792 × 4.696 × 19.630 m — inside ~10 % on every
  axis, which is what a 26 m commuter loco next to a ~20 m car should look like.
