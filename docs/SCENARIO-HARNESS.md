# The in-engine scenario harness (lane: scenario)

**Status:** the mod is written and the parent's run at commit `ecd91a7` on 2026-12-14 **passed
both scenarios in a live game at the main menu** — all six facts, and the control rejected
exactly facts 1, 3, 4 and 6. §7 quotes that run line by line, with timestamps and the
archive it came from. This lane does not drive the game: it wrote the mod and the offline
pins, and every live claim below is the parent's, attributed to a file and a line number.

This document covers one thing: `tools/testcity/scenario/`, a mod that registers a real
`TestScenario` with the game's own test framework and asserts the six prefab-state facts
from `docs/council/2026-12-14-baseprefab-council.md:91-110`.

---

## 1. Why a scenario and not another offline check

`tools/prefabcheck.py` already reads the deployed `.Prefab` JSON and checks the same six
facts offline in 0.2 s. It is the right tool for "what did the importer write". It cannot
answer "what does the game run", and two of the six facts do not exist in the JSON at all:

| fact | on disk | in the engine |
|---|---|---|
| 1 LodMesh count | `LodProperties.m_LodMeshes` | `LodMesh` buffer — `MeshSystem` **drops null entries** and resizes (`Game.Prefabs/MeshSystem.cs:336-470`), so the engine's count can be smaller than authored |
| 2 bone roles | `m_Bones[].m_Type` | `ProceduralBone.m_Type`, filled by `MeshSystem` (`:485-500`) |
| 3 bogie z signs | `m_Bones[].position` (LOCAL) | `ProceduralBone.m_ObjectPosition` (WORLD) — `MeshSystem.cs:202-210` adds `parent.objectPosition + rotate(parent.objectRotation, position)` |
| 4 prefab class | `$type` string | the live object, plus the `VehicleCarriageElement` buffer `LateInitialize` writes |
| 5 consist stats | carriage `.Prefab` files | each member's live `TrainData` |
| 6 `m_BogieOffsets` | **absent** — computed, never authored | `TrainData.m_BogieOffsets`, written by `VehicleInitializeSystem.cs:216-233` |

Fact 6 is the sharpest. `m_BogieOffsets` is not authored anywhere, so no file reading can
see it; and the engine has a fallback that synthesises it from the bounding box when the rig
is untyped. One equality in the engine separates "rig wired" from "engine invented the
joints":

```
float2 float8 = new float2(bounds.max.z, 0f - bounds.min.z);
value4.m_BogieOffsets = float8 - MathUtils.Size(bounds.z) * 0.15f - value4.m_BogieOffsets;
```

So the scenario is not a nicer version of `prefabcheck`. It answers the questions
`prefabcheck` structurally cannot.

---

## 2. Discovery: the documented claim is wrong, and registration is explicit

`docs/FAST-LOOP.md:451-487` and `docs/NEXT-WAVE-BRIEF.md:372-393` both say a mod adds a
scenario "with no registration call", because `RegisterScenarios()` scans
`ReflectionUtils.GetAllTypesDerivedFrom<ITestStep>()` over
`AppDomain.CurrentDomain.GetAssemblies()`.

**That is false for a mod assembly, and the boot order is the proof.**

- `RegisterScenarios()` has exactly one call site: the `TestScenarioSystem` private
  constructor (`out/re/scenario/TestFramework.cs:1269`), which runs inside
  `TestScenarioSystem.Create` at `Game.SceneFlow/GameManager.cs:625`.
- Mod assemblies are loaded later: `m_ModManager = new ModManager(...)` at
  `GameManager.cs:648`, `InitializeModManager()` at `GameManager.cs:661` →
  `ModManager.Initialize` → `InitializeMods` → `modInfo.Load` →
  `asset.LoadAssembly(...)`.
- `ReflectionUtils` does subscribe to `AssemblyLoad` and clear `s_TypeCache`
  (`Colossal.Reflection.ReflectionUtils.OnAssemblyLoad` → `InvalidateTypeCache`), but
  nothing re-runs `RegisterScenarios()`, so the cleared cache is never re-read.

A `[TestDescriptor]` on a mod type is therefore never discovered, however correct the
attribute is. `[TestDescriptor]` is still carried on both scenario classes — it is what
supplies `TestScenario.m_Description`, and the tests pin its string against the
registration key — but it is not the mechanism.

**The door that works** is public and already populated:

```csharp
TestScenarioSystem.instance                  // TestFramework.cs:1213, static
  .scenarios                                 // TestFramework.cs:1217, Dictionary<string, Scenario>
  .Add(description, new TestScenarioSystem.Scenario {
        category = Category.QA, testPhase = TestPhase.Default, test = type, disabled = false });
```

`TestScenarioSystem.Scenario` is a public struct with public fields
(`TestFramework.cs:1190-1200`). By
`OnLoad` the instance exists (`:625`), so this is a write into the dictionary the automation
client enumerates later. The slack is generous: the dictionary is enumerated only in
`AutomationClientSystem.Update` at `State.QueueingScenario`, reached after the first main
menu plus a 5 s hang time.

`Mod.OnLoad` fails closed if `TestScenarioSystem.instance` is `null`: it logs at **Error**
and returns, so the run cannot look green while zero of our scenarios exist.

---

## 3. The category choice: a filter is a SUBSET test

`AutomationClientSystem.Update` (`out/re/scenario/TestFramework.cs:574`) runs a scenario
only when

```csharp
if (current.Value.category == Category.Debug ||
    (m_CategoryFilter != Category.None &&
     (current.Value.category & m_CategoryFilter) != current.Value.category))
    { /* skip */ }
```

That is containment, not equality. So a narrow-looking filter can be broad, and the obvious
choice is wrong:

- `Category.Runtime` = **1972** = `Serialization|General|Gameplay|RunInAllCategories|AssetDatabase|AssetPipeline|IO`.
  It contains `Serialization` (4), so `-categoryFilter=Runtime` also runs
  **"Start New Game and Save"**, **"Test all maps"** and
  **"Start New Game, Save, Load and Save on top"** — three vanilla scenarios that load and
  save games. The first draft of `Mod.cs` used `Runtime`; that was wrong, for exactly the
  reason `AGENTS.md` puts the operator-city rule first.
- `-categoryFilter=Default` (1980) selects **24** vanilla scenarios;
  `-categoryFilter=Runtime` selects **21**, four of them save/load.
- `Category.Debug` is skipped unconditionally, so registering there means never running.
- **`Category.QA` (64)** is a bit that **no** vanilla scenario in this build declares. All
  24 `[TestDescriptor]` attributes across the **two** shipped scenario assemblies were
  decompiled — `Game.TestScenarios.dll` (23) and `AssetDatabase.TestScenarios.dll` (1) —
  giving `General` ×7, `AssetDatabase` ×6, `Serialization` ×4, `Timings` ×3, `Gameplay` ×2,
  `RunInAllCategories` ×1, `AssetPipeline` ×1. 64 and 1024 (`IO`) are the only unused bits.

  The count is `24`, and getting it right needed the runtime log, not just the decompiler:
  the first table listed 23 because it only opened `Game.TestScenarios.dll`, and a naive
  comma-split of `TestScenarios.log`'s `24 test scenario available: …` line yields 26
  because `Start New Game, Save, Load and Save on top` contains commas. Both mistakes
  undercount what a filter can select, which is the direction that matters.
  `test_vanilla_scenario_table_matches_the_installed_build` now decompiles **every**
  `*TestScenarios.dll` in `Managed/`.

`-categoryFilter=QA` therefore selects exactly the two scenarios below and nothing else,
which is what "isolated control" has to mean.

**The cost of that choice, stated so it is not discovered later:** `QA` is a semantic claim
about someone else's enum. If a future build ships a vanilla `Category.QA` scenario,
`-categoryFilter=QA` starts running it too. `tests/test_scenario_prefab_state.py` pins both
halves — that our category contains no vanilla scenario, and that the pinned table still
matches the installed DLL — so the collision appears as a failing test rather than as a
surprise in a run.

**`-categoryFilter` must be present.** With no filter, `m_CategoryFilter == Category.None`
and the client stays in `State.Standby` and runs nothing at all
(`m_State = (m_CategoryFilter != Category.None) ? WaitingForFirstMainMenu : Standby`,
`TestFramework.cs:485`).

---

## 4. Safe default: this assembly cannot load a city

The mod contains no load path. Every fact is prefab state, fully populated at the **main
menu** by `LoadPrefabs` (`GameManager.cs:667`) and the `PrefabUpdate` phase systems
(`MeshSystem`, `PrefabInitializeSystem`, `VehicleInitializeSystem`, registered in
`Game.Common/SystemOrder.cs:1067-1085`). Nothing needs a city, so nothing calls
`LoadLastSave`, `LoadGameSystem`, `AutoLoad`, or any load routine.

This is a stronger guarantee than a gate file: a gate protects one entry point, whereas the
absence of the call protects every entry point. `tests/test_scenario_prefab_state.py` scans
the sources (comments stripped) for ECS writes, prefab mutation, save/load calls, file
writes under the user data folder, and bridge/HTTP use — and separately feeds the scanner
the writes it exists to catch, so the guard is proven to have bite rather than merely
passing on code that happens to be clean.

### Why the main-menu world is enough, traced rather than assumed

"The prefabs are already there at the main menu" is the load-bearing claim of the whole
design, so it was audited in the decompiled sources and then confirmed by the run. Three
questions, three answers:

1. **Does the prefab database survive the main-menu load?** `GameManager.MainMenu()`
   (`GameManager.cs:1318`) is `Load(GameMode.MainMenu, Purpose.Cleanup, asset: null)`, and the
   invalid-descriptor gate at `:1098` explicitly permits `Purpose.Cleanup`. That path reaches
   `LoadSimulationData` (`:1155-1161`) and runs `LoadGameSystem.RunOnce()`, which drives only
   the `Deserialize` phase (`Game.Serialization/LoadGameSystem.cs`). `ResolvePrefabsSystem`
   does end with `EntityManager.DestroyEntity(m_AllLoadedPrefabQuery)`
   (`Game.Serialization/ResolvePrefabsSystem.cs:546`), which sounds fatal — but that query is
   `WithAll<PrefabData> WithNone<LoadedIndex>`, and `LoadedIndex` is only attached at `:533`
   to prefabs that came **from a save**. With no save there is no `LoadedIndex`, the query is
   empty, and nothing is destroyed. Prefabs loaded at `GameManager.cs:667` survive.
2. **Has the `PrefabUpdate` phase run by the time the probe reads?** `MeshSystem` and
   `VehicleInitializeSystem` are registered on `PrefabUpdate`
   (`Game.Common/SystemOrder.cs:1068`, `:1085`) and the only caller of that phase is
   `PrefabSystem.OnUpdate` (`Game.Prefabs/PrefabSystem.cs:757-766`), reached from the
   `MainLoop` phase. `GameManager.Update` (`:748-760`) gates `UpdateWorld()` on
   `m_State >= WorldReady`, while `TestScenarioSystem.Update()` ticks from `UIReady`. So there
   *is* a window where the automation client is live but prefabs are not yet initialised —
   and the client closes it by itself: it waits for `m_MainMenuLoadCount > 0` plus
   `kFirstMainMenuHangTime = 5f` seconds before queueing anything, by which point
   `WorldReady` has long since been set at `:1188`. The live run bears this out: the first
   `PASS fact 5` reports `m_MaxSpeed=24.00`, and `VehicleInitializeSystem` is the only thing
   that writes that field.
3. **Is there any other load path?** No. A repo-wide scan of the four scenario sources for
   `LoadLastSave|continuelastsave|LoadGame|Purpose\.|startGame|SaveGame|\.cok|userData`
   returns exactly one hit: a comment in `Mod.cs` saying those words do not appear. The
   absence is structural, not a runtime check that could be bypassed.

The discovery order was audited the same way and is the subject of §2; §7.2 shows it
happening, with the framework's 24 scenarios logged 42.6 s before our two.

---

## 5. What the two scenarios are

| | positive | negative control |
|---|---|---|
| class | `PrefabStateScenario` | `PrefabStateNegativeControlScenario` |
| registered key | `CS1CRP Prefab State: GOMP36PH` | `CS1CRP Prefab State Control: expects failure` |
| category | `Category.QA` | `Category.QA` |
| expectation | `Expectations.Golden()` | `Mismatched()` — 3 fields perturbed |
| asserts | all six facts pass | the probe **fails**, for facts 1, 3, 4 and 6 |

The control perturbs `LodMeshCount = 99`, `FrontBogieZ += 50f`, and inverts
`ExpectReversedTail`. Each perturbed field is what proves the fact reading it is live.
Facts 2 and 5 read no expectation, so they are deliberately **not** required to trip: on a
genuinely broken asset they fail for real reasons and the control would stop being about the
checks.

The control reports its deliberate mismatch at **`log.Warn`, never `log.Error`**.
`TestScenario.InitializeTestScenario` subscribes `UnityLogger.OnErrorOrHigher`, and any
Error during a test method is appended to `m_ErrorsDetected` and fails that test — so a
control that shouted at Error level would fail itself.

### Named START/FINISH, and what a pass looks like

A passing run writes these seven lines to `Logs/TestScenarios.log`. They are quoted from the
parent's archived run (§7), not invented:

```
---| START TEST SCENARIO: CS1CRP Prefab State: GOMP36PH
---| START TEST: PrefabState
---| FINISH TEST (Success, exceptions: 0, errors: 0): PrefabState
---| FINISH TEST SCENARIO (Success, exceptions: 0, errors: 0): CS1CRP Prefab State: GOMP36PH
---| START TEST SCENARIO: CS1CRP Prefab State Control: expects failure
---| FINISH TEST (Success, exceptions: 0, errors: 0): MismatchedExpectationMustFail
---| FINISH TEST SCENARIO (Success, exceptions: 0, errors: 0): CS1CRP Prefab State Control: expects failure
```

**Both** `FINISH … SCENARIO (Success)` lines must be present, and the control's must be
`Success` too — the control passes by successfully detecting a failure. A run where the two
`CS1CRP` START lines never appear is **not a pass**: the framework reports success over an
empty queue, which is the failure mode the brief forbids.

---

## 6. The six facts, and each one's anti-vacuous guard

Every fact can be trivially satisfied by an empty input: "every non-root bone is typed" is
true of zero bones, "every consist member agrees" is true of zero members, and `0.0 == 0.0`.
So each fact first asserts its **prerequisite** and records a FAILURE when the input is
absent. `FactsEvaluated` must equal 6, and
`Passed => Failures.Count == 0 && FactsEvaluated == 6`.

| # | assertion | guard against a vacuous pass |
|---|---|---|
| 1 | `LodMesh` buffer length == authored LOD count, all entries resolve | fails on a missing buffer; a dangling entry fails |
| 2 | exactly one parentless root, every non-root bone `m_Type != None` | fails on an empty bone buffer, and on ≠1 root |
| 3 | exactly two `TrainBogie` bones, straddling z=0, inside the mesh bounds | fails on 0 or 1 bogie, and on both-on-one-side |
| 4 | class suits the consist, and `m_AddReversedEndCarriage` agrees with the buffer | cross-checks the declared field against the `VehicleCarriageElement` buffer |
| 5 | every member resolves and carries the engine's `m_MaxSpeed`/`m_Braking`/`m_EnergyType` | fails unless the engine's own `TrainData` was initialised (`m_MaxSpeed > 0`) |
| 6 | `m_BogieOffsets` came from the bones, not the bbox fallback | reports BOTH candidate values, so "invented" is distinguishable from "wrong" |

Fact 4's cross-check is worth naming: `MultipleUnitTrainFrontPrefab.LateInitialize`
(`Game.Prefabs/MultipleUnitTrainFrontPrefab.cs:52-56`) appends
`new VehicleCarriageElement(entity, 1, 1, VehicleCarriageDirection.Reversed)` **iff**
`m_AddReversedEndCarriage` is true. A field that disagrees with the buffer is the
"engine rode at both ends of its own train" defect in its detectable form — one boolean at a
template default of `true`.

Fact 2's defect is the council's primary risk: `AssetImportPipeline.cs:2557-2596` carries
bone roles over only when a same-named `BoneInfo` already exists, so a fresh import lands
every bone on `m_Type = 0`, and `ObjectInterpolateSystem.cs:2135-2145` switches on `m_Type`
with no default arm. An untyped bogie is silently never animated.

---

## 7. The live run: what the parent observed at `ecd91a7`

This lane wrote the mod and the offline pins. **The parent built, deployed and ran it**, and
the artifacts below are from that run. Nothing in this section was produced by this lane, and
nothing here is a projection: every quoted line carries its file, its line number and its
timestamp. Archive:
`out/asset-lab/20261214-171511/qa-*.txt`.

### 7.1 Build and bind

`qa-build.txt`: `# Build OK (11682 ms)`, `compiled: yes — no C# errors`, deployed
`…/Mods/Cs1crpPrefabState/Cs1crpPrefabState.dll` — 31232 bytes, written 18:25:32, platform
twins all 3 present. `qa-bound.txt`: `loaded: version 1.0.0.0 in 10.5966ms (Modding.log line
56)`, session started 18:25:52.464.

**`qa-bound.txt` also says `Cs1crpPrefabState: LOADED BUT INCOMPLETE`, and that verdict is a
false alarm worth naming.** The devkit's completeness heuristic looks for an `OnCreate`
line, which is the right witness for a mod that registers an ECS system. This mod registers
**no system of its own** — it writes into the framework's dictionary from `IMod.OnLoad` and
the framework calls the scenario — so `OnLoad` is the only lifecycle line it has, and
`qa-bound.txt`'s own `Next:` paragraph describes a situation that does not apply. The
sibling `Cs1crpTestCity` mod gets the same verdict (`qa-fixture-bound.txt`) for the same
reason. Judge this mod by its `OnLoad` + registration lines, which are below.

### 7.2 Registration, and the filter actually filtering

`Cs1crpPrefabState.Mod.log`, four lines, all `[INFO]`:

```
18:26:35.019 line 1: OnLoad
18:26:35.020 line 2: registered scenario 'CS1CRP Prefab State: GOMP36PH' -> Cs1crpPrefabState.PrefabStateScenario (Category.QA)
18:26:35.020 line 3: registered scenario 'CS1CRP Prefab State Control: expects failure' -> Cs1crpPrefabState.PrefabStateNegativeControlScenario (Category.QA)
18:26:35.020 line 4: registered 26 scenario(s) total now: PDX SDK Services, … , CS1CRP Prefab State: GOMP36PH, CS1CRP Prefab State Control: expects failure
```

`26` is the count read back from `system.scenarios.Count`, and it is 24 vanilla + our 2 — the
framework's own `24 test scenario available: …` line (`TestScenarios.log` line 1,
18:25:52.463) is the independent half of that sum. Two scenarios registered, not one, and
not zero.

The filter did the isolating. `Automation.log` lines 27-30, and these are **all** the skips:

```
18:27:21.660 Skipping AssetDatabase scenario: Test TextureAsset
18:27:21.678 Skipping Gameplay scenario: Water
18:27:21.690 Skipping General scenario: Test Sun Moon Data
18:27:21.706 Skipping General scenario: Test Variant Merge
```

Four vanilla scenarios sat outside `QA`; nothing inside it was skipped, and no save/load
scenario (`Start New Game and Save`, `Test all maps`, `Start New Game, Save, Load and Save on
 top`) appears in the queue. `-categoryFilter=QA` selected exactly our two.

### 7.3 The six facts, as read out of a live game

`TestScenarios.log` lines 2-15, `[INFO]`, positive scenario:

```
18:27:21.722 line 2:  ---| START TEST SCENARIO: CS1CRP Prefab State: GOMP36PH
18:27:21.728 line 3:  ---| START TEST: PrefabState
18:27:21.759 line 4:  expectations: front z=5.80 rear z=5.76 lod=2 reversedTail=False
18:27:21.760 line 5:  prefab=Game.Prefabs.MultipleUnitTrainFrontPrefab
18:27:21.760 line 6:  bogie z=5.800, -5.760  m_BogieOffsets=(5.8000, 5.7600)  bbox fallback=(6.5836, 6.5836)
18:27:21.760 line 7:  lodMeshes=2  carriageElements=2  engineTrainData=initialised
18:27:21.760 line 8:  PASS fact 1: LodMesh buffer has 2 entries (expected 2: the authored GOMP36PH_LOD1/LOD2 FBX count), 0 dangling.
18:27:21.761 line 9:  PASS fact 2: 4 bone(s), 1 parentless root(s) (expected exactly 1), 0 non-root bone(s) on m_Type None. Roles: bone[1]=TrainBogie, bone[2]=TrainBogie, bone[3]=VehicleConnection.
18:27:21.761 line 10: PASS fact 3: bogies straddle z=0: front 5.80, rear -5.76 (body z range -9.41..9.41)
18:27:21.761 line 11: PASS fact 4: MultipleUnitTrainFrontPrefab with m_AddReversedEndCarriage=False; VehicleCarriageElement buffer has 2 entries and 0 reversed self-reference(s) (expected 0).
18:27:21.761 line 12: PASS fact 5: 2 real member(s), 0 generic slot(s), engine m_MaxSpeed=24.00 m_Braking=2.00 m_EnergyType=Fuel.
18:27:21.761 line 13: PASS fact 6: m_BogieOffsets=(5.8000, 5.7600), expected (5.80, 5.76) from the bogie bones; the bbox fallback would be (6.5836, 6.5836).
18:27:21.762 line 14: facts evaluated 6/6, failures 0
18:27:22.040 line 15: ---| FINISH TEST (Success, exceptions: 0, errors: 0): PrefabState
18:27:24.308 line 23: ---| FINISH TEST SCENARIO (Success, exceptions: 0, errors: 0): CS1CRP Prefab State: GOMP36PH
```

Read the substance, not the PASS words. `m_BogieOffsets=(5.8000, 5.7600)` against a bbox
fallback of `(6.5836, 6.5836)` is fact 6's whole point: the engine took the joint positions
from the typed bogie bones, not from the bounding box, and the two candidate values are
visibly different. Fact 2 shows 4 bones with exactly 1 root and 2 typed `TrainBogie` bones —
the rig is wired. Fact 5's `m_MaxSpeed=24.00` is `VehicleInitializeSystem` having run
(`m_MaxSpeed = prefab.m_MaxSpeed / 3.6f`, i.e. 86.4 km/h ÷ 3.6), which is the witness that
the `PrefabUpdate` phase reached this prefab at all. `engineTrainData=initialised` is the
same fact from the other side.

### 7.4 The control, and that it rejected only what it was given

`TestScenarios.log` lines 24-45, control scenario. Its `log.Warn` lines (the control never
logs at Error — §5):

```
18:27:24.361 line 24: ---| START TEST SCENARIO: CS1CRP Prefab State Control: expects failure
18:27:24.364 line 25: ---| START TEST: MismatchedExpectationMustFail
18:27:24.389 line 26: expectations: front z=55.80 rear z=5.76 lod=99 reversedTail=True
18:27:24.390 line 30: PASS fact 2: 4 bone(s), 1 parentless root(s) …
18:27:24.391 line 31: PASS fact 5: 2 real member(s), 0 generic slot(s), engine m_MaxSpeed=24.00 …
18:27:24.391 line 32: FAILED fact 1: LodMesh buffer has 2 entries (expected 99: …), 0 dangling. …
18:27:24.391 line 33: FAILED fact 3: bogies straddle z=0: front 5.80, rear -5.76 (body z range -9.41..9.41) -- expected the bones at +55.80 / -5.76 …
18:27:24.391 line 34: FAILED fact 4: … -- but this asset is expected to have m_AddReversedEndCarriage=True.
18:27:24.391 line 35: FAILED fact 6: m_BogieOffsets=(5.8000, 5.7600), expected (55.80, 5.76) from the bogie bones; the bbox fallback would be (6.5836, 6.5836). The value did not come from this rig.
18:27:24.392 line 36: facts evaluated 6/6, failures 4
18:27:24.406 line 37: ---| FINISH TEST (Success, exceptions: 0, errors: 0): MismatchedExpectationMustFail
18:27:26.256 line 45: ---| FINISH TEST SCENARIO (Success, exceptions: 0, errors: 0): CS1CRP Prefab State Control: expects failure
```

Four rejections, exactly the four perturbed expectations — **1, 3, 4, 6** — and facts 2 and 5
still `PASS` because they read no expectation. That is the isolated control working: it fails
for the reason it was given, not for a reason of its own. The control's `FINISH TEST` is
`Success` because the framework records the *test method* passing, and the test method's
assertion is "the probe reports these four failures".

### 7.5 No errors anywhere, and the deliberate failures are visible in `Player.log`

`qa-errors-Cs1crpPrefabState.Mod.log`, `qa-errors-TestScenarios.log` and
`qa-errors-Player.log` each report `(no entries matched the filters)` — zero Error or worse in
all three, with levels seen `INFO`, `WARN`. The four `FAILED fact` lines are also mirrored
into `Player.log` lines 197-201 under `[WARN] [TestScenarios]`, so they are visible without
the framework log.

### 7.6 Timings, and why the original `cs2_test` reported a false timeout

Each `delta` is measured from the row immediately above it.

| event | time | delta from the row above |
|---|---|---|
| session start (`qa-bound.txt`) | 18:25:52.464 | — |
| framework's `24 test scenario available` | 18:25:52.463 | −0.001 s (logged first) |
| `Mod.OnLoad`, both registrations | 18:26:35.019 | +42.6 s (boot to mod load) |
| positive `START TEST SCENARIO` | 18:27:21.722 | +46.7 s (main menu + the 5 s hang) |
| positive `FINISH TEST SCENARIO` | 18:27:24.308 | +2.59 s |
| control `START TEST SCENARIO` | 18:27:24.361 | +0.05 s |
| control `FINISH TEST SCENARIO` | 18:27:26.256 | +1.90 s |
| `Automation.log` `Finished test scenarios.` | 18:27:26.295 | +0.04 s |

Both scenarios together are **4.53 s** of work. Everything else is boot.

**Historical failure:** the original `cs2_test` reported a timeout at four minutes.
The scenarios passed. These references describe the pre-fix parser in
`cs2-devkit` at `90ef8dd`, not the current implementation:

- `cs2-devkit/src/core/tests.ts:229` `testScenariosLogPath` returns
  `join(userDataPath, "Logs", "TestScenarios.log")` — the parser reads **one file**.
- `parseTestRun` sets `completed = true` only when it sees `SCENARIOS_FINISHED`
  (`tests.ts:83` = `/^Finished test scenarios\.$/`, used at `tests.ts:159`), and
  `tests.ts:174` makes `ok = completed && results.length > 0 && failed.length === 0`.
- That line is written by a **different logger**: `Finished test scenarios.` is emitted at
  `TestFramework.cs:585` on `log`, which is `LogManager.GetLogger("Automation")`
  (`TestFramework.cs:479`). It lands in `Logs/Automation.log` — the file that actually
  contains it here is `qa-automation.txt` line 39 — and **never** in `TestScenarios.log`.
- So `completed` can never become true. The wait loop breaks only on `parsed.completed`, on
  process exit, on a FATAL, or on the deadline (`tests.ts:278`, `:305`), and the game does
  not self-quit (there is no `-quit` option in the game), so the call burns its whole budget
  and returns `Timed out after N minutes with the run unfinished.` (`tests.ts:348`).

**Follow-up:** after [review](council/2026-12-14-vehicle-devkit.md), the devkit's
`src/core/tests.ts` reads both logs on polls and on the final read. Replaying the
stamped records now returns the two matching results and the queue end at
18:27:26.295. Withholding the marker fails. The named cases live in
`cs2-devkit/tests/tests-run.test.ts`. This verifies the reader against recorded
data, not a fresh end-to-end launch. Never infer a passing result from a timeout.

---

## 8. Parent acceptance recipe

Prerequisites: the `GOMP36PH` prefab is in `ImportedData/` (it is: four `.Prefab` files plus
`.cid` sidecars), and the game lock is held by the parent.

1. **Offline floor first** — fast, and it catches a stale expectation before paying a boot:

   ```bash
   python -m pytest tests/test_scenario_prefab_state.py -q
   ```

2. **Build and deploy through the devkit** — `cs2_build { "projectPath":
   "…\tools\testcity\scenario\Cs1crpPrefabState.csproj" }`. Do not drive `dotnet`/MSBuild by
   hand: the devkit's build path is the one that verifies the deployed DLL, emits the three
   platform twins and records the byte count (§7.1 shows that report). This lane has no build
   permission at all and did not run one.

   Deploys to `%CSII_USERDATAPATH%/Mods/Cs1crpPrefabState/`. `AssemblyName`, `TargetName`
   and the csproj name are all `Cs1crpPrefabState`, so the path `cs2_build` verifies —
   `Mods\<csproj name>\<csproj name>.dll` — is exactly where it lands.

   **Do not be alarmed by a small `Cs1crpPrefabState_win_x86_64.dll`.** The post-processor
   emits a ~2 KB native stub under that name plus the real managed assembly as
   `Cs1crpPrefabState.dll` (measured on the sibling deployed mods: `Cs2Bridge`,
   `SampleMod` and `ttc-pack` all carry both). The 2 KB file is the stub, not the mod.

3. **Audit the filter before restarting.** Confirm the installed build and
   other mods have not added save-touching scenarios to the QA category. On
   the measured install, `-automation=local -categoryFilter=QA` selected our
   two scenarios and no vanilla one. Never widen the filter as a fallback.
   Use the updated devkit with these `cs2_test` arguments:

   ```json
   {
     "category": "QA",
     "modName": "Cs1crpPrefabState",
     "timeoutMin": 4,
     "expectedScenarios": [
       "CS1CRP Prefab State: GOMP36PH",
       "CS1CRP Prefab State Control: expects failure"
     ]
   }
   ```

   Only the category controls selection. The two names are assertions on what
   actually ran. Do not run this in a live city or during a port import.

4. **Read the verdict** and check the two logs with `cs2_logs`. Confirm, in order:
   - `registered N scenario(s) total now: …` appears in `Logs/Cs1crpPrefabState.Mod.log` and
     **the list it prints contains both `CS1CRP` names**. Read the number, do not expect
     `26`: it was 26 on the recorded run because that install had exactly the 24 vanilla
     scenarios and our 2, and any other scenario mod on the machine changes it. What proves
     registration is our two keys being in the printed dictionary, not the total; and the
     framework's own `24 test scenario available:` line (which counts only vanilla) is the
     independent half of the check.
     (`test_shared_docs_do_not_claim_a_scenario_count` exists to keep a shared doc from
     turning a one-run number into a fact.)
   - both `CS1CRP` **START** lines appear;
   - both `CS1CRP` **FINISH TEST SCENARIO (Success, …)** lines appear;
   - `Finished test scenarios.` appears in `Logs/Automation.log` **after** those
     results — this is the queue end the original tool missed (§7.6).

   A missing START line is a failure even if the run reports success overall. Also check
   `Logs/Cs1crpPrefabState.Mod.log` for the `Error` line that means the framework instance
   was absent.

5. **The negative control must already have passed** in that same run. If the control reports
   `Failure`, the probe's checks are not live and the positive result means nothing.

### What would make this fast

Now measured, not estimated (§7.6): the two scenarios are **4.53 s**; the whole recorded run
from session start to `Finished test scenarios.` was **93.8 s**, of which 42.6 s was boot to
`Mod.OnLoad` and 46.7 s was the wait for the main menu plus the framework's own 5 s
`kFirstMainMenuHangTime`. **The scenario is 5% of the cost; waiting for the main menu is the
other 95%**, and none of that wait is ours to tune — it is `GameManager` loading prefabs and
the automation client's fixed hang.

The scenario needs **no city**, so a boot that stops at the main menu is sufficient — there
is nothing to load and nothing to place. That is already what `-automation=local` does. A
future `--no-city` shape would not help: the recorded run never loaded a city either. The
prefab half is unavoidable because prefab load *is* the subject.

The thing that would actually make acceptance fast is **not a faster run, it is not needing
the run**: the six facts are already re-checked offline against the deployed prefab by
`tools/prefabcheck.py` (0.2 s) and by this lane's pytest module (3.3 s), so a live boot is
only needed when something about the *engine's* handling could have changed — a game update,
an importer change, or a new asset. On the recorded run it was needed exactly once, to move
the status from "unverified" to "observed", and it is done.

---

## 9. Outcomes and remaining checks

1. **The live run has happened, and it passed** (§7). The discovery order was source-verified
   before it and is now also observed: the framework logged its 24 scenarios at 18:25:52.463
   and our two registered at 18:26:35.020, 42.6 s later, which is the ordering §2 argues from
   `GameManager.cs:625` vs `:661`.
2. **The original parser mismatch is fixed in the devkit.** See §7.6 for the
   replay. A live rerun is only needed when the underlying engine, harness or
   deployment has changed; the historical failure should not be treated as a
   normal result.
3. **The false claim in the shared docs is corrected** (commit `docs: correct the
   scenario-discovery claim`). `docs/FAST-LOOP.md` and `docs/NEXT-WAVE-BRIEF.md` no longer
   say a mod is discovered "with no registration call"; both state the ordering, cite the
   single `RegisterScenarios()` call site (`TestFramework.cs:1269`) and both sides of the
   boot order (`GameManager.cs:625` vs `:661`), point at the `OnLoad` registration, and
   defer the live result to this document.
   `FAST-LOOP.md` previously called the ordering "the one unverified step" and deferred to
   `TODO.md`, which contains nothing about it; that pointer is gone.
   `tests/test_scenario_prefab_state.py` pins both docs: the paragraph that carries the
   correction must now say the run **was** observed, must still carry the source argument,
   and must name the commit — and must not attribute the observation to this lane.
4. **A `Category.QA` collision** in a future build is possible in principle; the pinned
   table test is the tripwire, and it re-reads the installed DLL on every run.
5. **`qa-bound.txt` says `Cs1crpPrefabState: LOADED BUT INCOMPLETE`, and that is a false
   alarm the parent will hit again** (§7.1). The devkit's completeness heuristic wants an
   `OnCreate` line, i.e. an ECS system registered with `updateSystem.UpdateAt<T>`. This mod
   deliberately registers none — it writes into the framework's dictionary from `OnLoad` and
   the framework invokes the scenario — so `OnLoad` is the whole lifecycle it has, and it is
   working (`Cs1crpPrefabState.Mod.log` has all four lines). The same verdict appears for
   `Cs1crpTestCity`. Either the heuristic should accept `OnLoad`-only mods, or the verdict
   should be phrased as "no ECS system", not "incomplete". Devkit change: **parent's call**.
