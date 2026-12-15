# Council verdict: "if trains must be clones of the base prefab, do we still need to test articulation?"

Convened 2026-12-14. Three advisors (`oracle`, `reviewer`, `cs2-planner`), all
three briefed with the same evidence pack
(`docs/council/2026-12-14-baseprefab-evidence.md`), then each sent a correction
steer after the parent found the evidence pack had misread a bridge dump.

Run `f9e66567-3e26-416f-b161-4984b66ab8e7`. Raw answers in
`baseprefab-oracle.json`, `baseprefab-reviewer.json`, `baseprefab-planner.json`.

## The question

The operator's proposal: force every ported train to be an
`ExistingPrefab` clone of `NA_TrainPassengerEngine01`, and then articulation
never needs testing, because the vanilla train obviously articulates.

## Verdict: unanimous NO, and all three said `q1Sufficient: false` with high confidence

The premise is half true, and it is worth being precise about which half.

**What the clone genuinely buys.** `PrefabBase.Clone` (`PrefabBase.cs:399-415`)
is type-preserving and component-preserving: it `CreateInstance`s our own type,
copies every serialised field, then re-adds every `ComponentBase` from the
template. Then `AssetImportPanel.cs:1305-1323` strips only the sub-object
components (`ObjectSubObjects`, `ObjectSubAreas`, `ObjectSubLanes`,
`ObjectSubNets`, `NetSubObjects`, `AreaSubObjects`, `EffectSource`,
`ObsoleteIdentifiers`) and `PopulateMeshes` swaps in our mesh
(`:1454-1519`). So we inherit the whole consist machinery — `Vehicle` archetype,
`TrainData`, the carriage buffer — for free. That is a real win and it is
worth codifying as a project rule.

**What it cannot buy, and this is the whole argument.** The clone copies
*fields*. The articulation comes from *our rig*, and the rig is rebuilt from our
own FBX on every import:

- `AssetImportPipeline.cs:2557-2596` — `bones2[i]` is rebuilt from the FBX
  skeleton, then roles are carried over **only if a same-named `BoneInfo`
  already exists in the surviving component**: `BoneInfo boneInfo =
  Array.Find(component.m_Bones, x => x.name == bones2[i].name)`. On a fresh
  clone there is none, so *every bone lands on `m_Type = 0` (`None`)*. The
  template's roles live on the template's prefab, never on ours.
  `ObjectInterpolateSystem.cs:2135-2145` switches on `m_Type` **with no default
  arm**, so a `None`-typed bogie is silently never animated: the engine glides
  through a curve with its bogies pointing straight ahead.
- `ObjectInterpolateSystem.cs:2118` / `:2148` — the front/rear lane choice is
  `if (proceduralBone.m_ObjectPosition.z >= 0f == curReversed)`. That is a
  **sign test on our bone position**. Authoring `BogieRear` at `+z` is a
  one-character slip and the bogie still animates — it just tracks the wrong end
  of the car.
- `ObjectInterpolateSystem.cs:2202-2235` — the gangway anchors to
  `curGeometryData.m_Bounds.min.z/max.z`, i.e. **our** mesh bounds, with a
  degenerate-bounds guard that silently falls back to the bind pose.
- `VehicleInitializeSystem.cs:216-233` — `m_BogieOffsets` is derived from the
  `TrainBogie` bones' world z, and **with zero `TrainBogie` bones it silently
  synthesises `bbox − 15% − seed`**. This is why "wired" and "defaulted" are
  indistinguishable from gameplay.

So the clone removes the need to test the *joint maths* — the engine's own
solver — and none of the need to test that our rig was wired, that the bogies
sit on the right ends, that the gangway lands on the coupling, or that the three
prefabs in the consist agree with each other.

`reviewer` added the sharpest specific point: `m_AddReversedEndCarriage = true`
on `MultipleUnitTrainFrontPrefab` means the consist contains **our engine at both
ends** (`MultipleUnitTrainFrontPrefab.cs:55` adds
`new VehicleCarriageElement(entity, 1, 1, VehicleCarriageDirection.Reversed)`
where `entity` is the prefab itself). So the sign-test branches run in a
configuration that a single cloned engine produces and nobody tests.

## The live defects the council found in this project

Two of three vehicle prefabs have never been ported, and no gate can see it.

| prefab | `m_MaxSpeed` | `m_EnergyType` | `m_Acceleration` | `m_Braking` |
|---|---|---|---|---|
| `GOMP36PH` (engine) | 86.4 | Fuel | 1 | 2 |
| `GOMP36PHCoach` | **320** | **Electricity (2)** | **5** | **10** |
| `GOMP36PHCab` | **320** | **Electricity (2)** | **5** | **10** |

The coach and cab are the template's values wearing our mesh. `docs/MP36PH-PHYSICS.md`
argues for 86.4 km/h and `tests/test_mp36ph_physics.py` pins it — for the engine
only. `tools/preflight.py` has ~28 checks and **every one validates an asset
folder**; it never opens a prefab. It prints `PASS GOMP36PH (0 errors, 2
warnings)` on the asset that shipped a mirrored logo and a dead LOD2.

The reason this matters *today* is worth stating, because it is the opposite of
the obvious direction. `TrainLaneSpeedIterator.cs:124` takes the **minimum**
`m_MaxSpeed` across the layout. Our coach says 320 and our engine says 86.4, so
the engine governs and nothing shows. Invert it — a fast loco with a slow
coach — and the whole train silently caps at the carriage's speed with no error
anywhere. `m_EnergyType` is also not cosmetic:
`TransportVehicleSelectData.cs:449` filters dispatch by energy type and
`TransportTrainAISystem.cs:923` checks it before refuelling.

## What all three named, in their own words, as the top fix

Unanimously, first item: **validate the deployed prefab, not just the folder.**
A single reader over `%CSII_USERDATAPATH%/ImportedData/<asset>/*.Prefab` — plain
JSON, no game, no boot, seconds — asserting:

1. `LodProperties.m_LodMeshes` length == number of LOD FBX files on disk.
2. Every non-`RootBone` bone has `m_Type > 0`.
3. The two `TrainBogie` bone z values are opposite in sign, and the one nearest
   the model's front is the front one.
4. `prefabType` matches the intended consist class (`TrainEnginePrefab` for
   loco-hauled — note it has **no** `m_AddReversedEndCarriage` — versus
   `MultipleUnitTrainFrontPrefab` for a true MU).
5. Every consist member resolves to a real prefab and carries the engine's
   `m_MaxSpeed`, `m_Braking`, `m_EnergyType`.
6. The bogie-offset fallback fingerprint: `m_BogieOffsets` must equal
   `(5.80, 5.76)`, **not** `(max.z − 0.15·Size(z), −min.z − 0.15·Size(z))`.
   `reviewer`'s point: one equality separates "rig wired" from "engine invented
   bogies from the bounding box".

`oracle` stated the general lesson directly, and it is the same one this project
kept relearning:

> *"the folder is correct; what the game actually runs is stale or hand-patched
> differently. Both defects this project has shipped (mirrored logo reaching
> game, LOD2 never landing) are in this class."*

## Their sharpest self-correction: our livery gate can never catch the livery bug

`preflight.py`'s `uv.mirrored_flank` compares the two flanks **to each other**.
When both flanks sample the atlas with U reversed, they agree with each other
and the check passes — while the text reads "OG" on both sides. `preflight`'s
own INFO text concedes it: *"this measure is not calibrated against a
known-mirrored mesh, so it is not a defect gate — render the asset to judge the
livery."*

That is a relative question asked where an absolute one is needed. The fix all
three endorsed: anchor to the atlas, which already reads "GO", instead of to the
other flank, and pair it with a negative control (a deliberately flipped atlas
must fail, or the check is not an oracle).

## Things they recommend deleting

Nothing is sacred here, and several existing checks should go because they
create false confidence:

- `uv.mirrored_flank` as a gate (`preflight.py:380-429`) — superseded by an
  absolute, atlas-anchored check.
- `lod2.missing` as merely informational — superseded by the deployed
  `LodProperties` count. *Whether the file is in the folder is the wrong
  question; whether the importer took it is the only one that matters.*
- `WORKFLOWS.md` step 8's verification-by-grep — it confirms a CID ref exists,
  never that the consist is right.
- `rig.foreign_bone` (`planner`: "delete it") and `lod.bbox_mismatch` — the
  latter superseded by a two-LOD render diff, which also catches material drift
  the bbox comparison cannot see.
- `preflight`'s three separate tri-budget checks (`mesh.tris_high`,
  `lod1.tris_high`, `lod2.tris`) — one table-driven `tris.budget`.
- The per-edit boot in `WORKFLOWS.md` step 10, replaced by one calibration run
  whose artifacts are recorded.

## Where the council was wrong, and the parent corrected it

The parent's first version of the evidence pack said the consist spawns
**vanilla** carriages. It was a misread of an in-bridge JSON dump: `JSON.Load`
inlines child objects, so the dump showed template *values* with no `CID:` refs.
The saved prefab on disk —
`ImportedData/GOMP36PH/GOMP36PH_000ef3b8579b491b168c6dd26fbbf50d.Prefab` —
carries `$fstrref:"CID:e7f302ba…"` and `$fstrref:"CID:d0ec0958…"`, i.e.
`GOMP36PHCoach` 6..6 and `GOMP36PHCab` 1..1, both `m_Direction: 2` (Random).
The consist wiring is correct; the *stats* on those two prefabs are the
template's. A correction steer went to all three advisors.

The lesson is the one already in `AGENTS.md`: **an in-bridge dump is not
evidence of what is on disk.** Read the `.Prefab` file.

## One more correction, on the headless question

A parallel lane concluded the test-scenario framework "does not exist in this
build" and that writing a scenario meant "writing an assembly against
internals". Both were wrong, and the parent corrected `docs/FAST-LOOP.md`:

- It ships in `Colossal.TestFramework.dll`; `TestScenarioSystem`,
  `TestScenario`, `TestDescriptorAttribute` and `Colossal.Assertions.Assert` are
  all `public`.
- `GameManager.cs:625` calls `TestScenarioSystem.Create(cmdLine)`
  **unconditionally on every boot**.
- `RegisterScenarios` collects every `ITestStep`-derived type via
  `ReflectionUtils.GetAllTypesDerivedFrom<ITestStep>()`, which walks
  `AppDomain.CurrentDomain.GetAssemblies()` — **so a mod's scenario is in the
  scan**. Categories are `Category.Runtime = 1972`, `Category.Default = 1980`.

The one unverified step: the framework is constructed at `:625` and mods load at
`:648-661`, so discovery happens before mod assemblies exist. `ReflectionUtils`
does subscribe to `AssemblyLoad` and clear `s_TypeCache`, and
`TestScenarioSystem.scenarios` is a public dictionary only enumerated once the
main menu is reached — so a mod loaded before the menu should be in the scan.
**This has been read from the code but not yet proven by running it.** It is the
one thing worth spending a boot to confirm, because if it holds, in-engine
asserts become available to this project for the first time.

## The net answer to the operator

Keep the clone rule — it is correct and cheap, and it removes the joint maths
from the test surface. But it does not remove the need to test articulation,
because what articulates is our rig, and the rig arrives untyped on every
import. The clone moves the question from "does the engine's solver work" to
"did our rig survive the import", which is a *far* easier question — and it is
answerable in seconds, offline, from the prefab JSON, with no game at all.

That is the version of the proposal that is actually true, and it is a good one.

## Post-council verification (parent, from disk, not from a bridge dump)

The table above was taken from the advisors. Re-read directly off
`%USERPROFILE%/AppData/LocalLow/Colossal Order/Cities Skylines II/ImportedData`:

```
GOMP36PH\GOMP36PH_000ef3b857….Prefab                 speed=86.4  energy=1  accel=1  brake=2
gomp36ph_coach\GOMP36PHCoach\GOMP36PHCoach_02cb….Prefab  speed=320   energy=2  accel=5  brake=10
gomp36ph_cab\GOMP36PHCab\GOMP36PHCab_94f6….Prefab        speed=320   energy=2  accel=5  brake=10
gomp36ph_bikecoach\GOMP36PHBikeCoach\…_0715….Prefab      speed=320   energy=2  accel=5  brake=10
```

**A third unported prefab exists that no advisor listed**: `GOMP36PHBikeCoach`.
So of four ported vehicle prefabs, **one** carries the port's stats. The engine
is the only one that was ever touched.

The three carriage prefabs declare `$type: 0|Game.Prefabs.MultipleUnitTrainCarPrefab, Game`
— the correct class for a carriage — so the *class* is right and only the
`TrainData` values are wrong. That distinction matters for the fix: these need
`/prefab/set` on three prefabs, not a re-port.
