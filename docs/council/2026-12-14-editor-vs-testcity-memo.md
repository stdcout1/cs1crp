# Council memo — can the asset editor replace the test city?

Date: 2026-12-14. Roster: `oracle` (fork context), `reviewer` (profile context),
`cs2-planner` (fresh context). Passes: 1 (converged; no pass 2).
Degraded roster: no `council-*` profiles are installed on this machine, so this is
the council-mode skill's documented fallback lineup. Evidence pack:
`docs/council/editor-vs-testcity-evidence.md`. Corpus build `bc470a5d`.

## Question

The operator proposed two things: that a Blender render cannot test rigging and its
interaction in a city (so they need to be able to do that), and that the test city
is unnecessary because "we can test it all in the editor".

## Recommendation

**Both claims are half right, and they resolve into one plan.**

The operator is **right** that the Blender render cannot test rigging. A still
frame never articulates anything: articulation is sampled from motion frames, so a
broken consist renders perfectly. Rendering speed is not validation speed.

The operator is **wrong** that the editor can replace the city — not because the
editor lacks a feature, but because the game deletes the data the animation reads
before the vehicle is ever placed. And the operator is **right** that the test city
as currently specified is the wrong artifact: an empty city with only track cannot
exercise a train at all.

The answer is a two-layer test rig plus the editor for what it already does well:

| Layer | Catches | Cost |
|---|---|---|
| Offline synthetic rig assertion (no boot, no render) | wrong bone role, wrong bone local position, degenerate z-bounds, reversed-carriage sign | seconds |
| A small world with a **live line and the consist saved mid-run** | does the AI spawn our carriages, is the reversed engine right, does the consist hold ~25 m/s and 6–25° on the curve | one build, then ~2 min unattended |
| Blender render | appearance, materials, UV handedness (the GO logo), LOD | 7.5 s |
| Asset editor | import, bone roles, stats, `m_Carriages`, placement, quarter-view stills | already in use |

## Evidence

Each load-bearing claim was read directly; see the pack for the full list. The
decisive one:

```csharp
// Game.Tools/GenerateObjectsSystem.cs:1247-1259
else if (m_EditorMode && m_MovingObjectData.HasComponent(component.m_Prefab))
{
    e = m_CommandBuffer.CreateEntity(jobIndex, m_MovingObjectData[component.m_Prefab].m_StoppedArchetype);
    m_CommandBuffer.RemoveComponent(jobIndex, e, in m_StoppedUpdateFrameTypes);
    if (m_PrefabVehicleData.HasComponent(component.m_Prefab))
        m_CommandBuffer.AddComponent(jobIndex, e, in m_VehiclePreviewTypes);
```

with the two sets at `:1802-1803`:

```csharp
m_StoppedUpdateFrameTypes = new ComponentTypeSet(Stopped, ParkedCar, ParkedTrain, UpdateFrame);
m_VehiclePreviewTypes = new ComponentTypeSet(Static, Moving, TransformFrame, InterpolatedTransform, UpdateFrame);
```

The editor strips `ParkedTrain` and `Stopped`. `TrainBogieFrame` is written **only**
by `TrainMoveSystem.cs:97-105`, which is registered at `GameSimulation`
(`SystemOrder.cs:350`) and nowhere else that ticks live. `ObjectInterpolateSystem`
needs either that buffer or `ParkedTrain`; an editor preview has neither, so the
bones render the authored bind pose.

And the phase gate is absolute — `SimulationSystem.cs:282-288` dispatches
`EditorSimulation` **or** `GameSimulation` per frame, never both — while the entire
`EditorSimulation` contents are nine systems (`SystemOrder.cs:73,628-635`): time,
climate, snow, wind ×2, natural resources, fire, street lights. No mover.

## Accepted feedback

- **`reviewer`: the editor does catch one real correctness property.** `VehicleInitializeSystem.cs:199-244`
  derives `TrainData.m_BogieOffsets` from the TrainBogie bones' z extents at
  `PrefabUpdate` (`SystemOrder.cs:1085`), which **does** run in the editor. So a
  bone-role mistake is readable back from the prefab entity without a city. This is
  a genuine win for the operator's position and is recorded as such.
- **`reviewer` and `cs2-planner`: track alone is a dead end.** A vanilla train
  reaches rails only through depot → station → line → assignment
  (`TransportDepotAISystem.cs:452-460`, `TransportTrainAISystem.cs:534-541`), and
  `/object/place` assigns no route, so a placed train becomes a parked/preview
  entity. The world must be saved with a working line and the consist mid-run.
  This invalidated the brief already dispatched to the test-city lane; corrected.
- **`cs2-planner`: there is no scenario framework in this build.** Only
  `Game.Debug.TestScenarioHelperUnhandledException` exists. Independently
  confirmed by `cs2_api_search query=TestScenario` → 2 types, both that helper.
  The "automated in-game scenario run" option must not be budgeted on. A lane was
  briefed assuming it existed; corrected.
- **`oracle`: the offline synthetic assertion is the cheapest honest catcher**, and
  `cs2-planner` located the math to copy — `ObjectInterpolateSystem.cs:2237-2294`
  (distance-to-bezier, tangent, 0.5-slerp between car transforms). Reimplementing
  those two functions against a synthetic bezier tests the rig class in seconds.

## Rejected feedback

- **`oracle`'s and `reviewer`'s ranking of the offline assertion as the single best
  answer is rejected as a *substitute*.** It catches rig-class defects but cannot
  see how the game composes `m_Carriages`, applies `m_AddReversedEndCarriage`, or
  derives bogie offsets at runtime. It complements the world test; it does not
  replace it. The disagreement is about ordering, not about which to build.
- **Reusing an operator save read-only — rejected outright** by all three, for the
  same reason: the game autosaves every 60 s once a city is open, so "read-only" is
  not achievable, and `AGENTS.md` forbids loading those cities. Reading a `.cok` is
  permitted; loading one is not.
- **Editor-mode network built by a mod — rejected.** `NetToolSystem` is
  editor-aware (`NetToolSystem.cs:5938-5940` has an editor-only `Mode.Point`
  branch), so it is not structurally impossible, but the phase gate still excludes
  every mover. Ceiling: a parked consist, which the offline assertion already gives
  for far less. This corrects my own evidence pack, which had framed it more
  pessimistically than the code supports.

## Owner decisions

1. **Does a test world stay, and in what form?** The technical answer is that some
   world with curved rail is mandatory for integration-class articulation, and that
   it should be saved with a live line and the consist mid-run — not built as empty
   track. The product answer is the operator's. The honest framing is "you need a
   world, here is how small it can be", not "you are wrong".
2. **Whether a CS2 map asset can carry a pre-built rail network.** `oracle` found
   that `-startGame=<guid>` also accepts a `MapData`/`MapMetadata` and loads it as
   `GameMode.Game` + `Purpose.NewGame` (`GameManager.cs:1294-1299`, `:683-685`), so
   `GameSimulation` **does** tick. If a map can ship a rail loop, the test world
   becomes a small rebuildable map instead of a multi-MB save. Unverified; worth one
   experiment. Caveat from the same advisor: a `NewGame` launch generates a fresh
   session GUID, so seeded state does not persist across runs unless saved.
3. **Whether the headless assertion is worth building**, given it needs a live sim
   anyway and so does not save the 111.7 s boot. It saves human judgement and
   eyeballing, not wall clock. Recommended: yes, because it is the only thing that
   makes the verdict a boolean rather than a screenshot.

## Confidence

High for the central conclusion: four independent code facts each rule out
editor-mode articulation on its own (phase exclusivity, the nine-system
`EditorSimulation` list, the stripped preview archetype, and the single writer of
`TrainBogieFrame`). The one claim that could have changed the answer — that net
construction is structurally impossible in editor mode — proved weaker than my pack
stated, and the conclusion holds without it.

## What would change the decision

- A demonstration that a mod can fabricate `ParkedTrain` + a curved lane in editor
  mode and get `ObjectInterpolateSystem`'s static path to articulate. This would
  move the editor from "cannot tick motion" to "cannot tick motion, but can show
  stopped articulation on a curve" — narrower, still disqualifying for speed and
  coupling-load defects.
- Proof that a map asset can ship a rail network, which would let the test world
  satisfy the operator's request in spirit.
- If the operator's real objection is the 34 MB save rather than the concept of a
  world, then dropping the *save* while keeping a rebuildable *world* is the
  concession to make.

## Artifacts

- `docs/council/editor-vs-testcity-evidence.md` — the evidence pack.
- Run ids: oracle `e916f4e4`, reviewer `6e3b692f`, cs2-planner `38c8def4`
  (workflow `ec34d05e`).
