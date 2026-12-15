# Council evidence pack — can the asset editor replace the test city?

Question: the operator proposes (a) replacing the in-city test loop with the
asset editor, and (b) dropping the test city entirely. Verify against Game.dll.

All paths below are inside the decompiled corpus at
`C:\Users\dev01\.cache\cs2-devkit\corpus-bc470a5dea6ca917` (game build bc470a5d).

## E1. The editor does not tick the game simulation — only nine systems run

`Game.Simulation/SimulationSystem.cs:273-291` — the per-step dispatch:

```csharp
m_UpdateSystem.Update(SystemUpdatePhase.PreSimulation);
if (num != 0)
{
    for (int i = 0; i < num; i++)
    {
        frameIndex++;
        if (m_ToolSystem.actionMode.IsEditor())
            m_UpdateSystem.Update(SystemUpdatePhase.EditorSimulation, frameIndex, i);
        if (m_ToolSystem.actionMode.IsGame())
            m_UpdateSystem.Update(SystemUpdatePhase.GameSimulation, frameIndex, i);
    }
}
```

`GameSimulation` is dispatched **only when `actionMode.IsGame()`**. The two phases
are mutually exclusive in a single frame.

The complete contents of `EditorSimulation` (`Game.Common/SystemOrder.cs:73`,
`628-635`):

- `DebugWatchSystem`
- `TimeSystem`
- `ClimateSystem`
- `SnowSystem`
- `WindSimulationSystem`
- `WindSystem`
- `NaturalResourceSystem`
- `FireSimulationSystem`
- `StreetLightSystem`

Nine systems. None of them is a vehicle, pathfinding, or network system.

## E2. Every train system lives in `GameSimulation`, so none runs in the editor

`Game.Common/SystemOrder.cs`:

- `:323 updateSystem.UpdateAt<TrainNavigationSystem>(SystemUpdatePhase.GameSimulation);`
- `:329 updateSystem.UpdateAt<TransportTrainAISystem>(SystemUpdatePhase.GameSimulation);`
- `:350 updateSystem.UpdateAt<TrainMoveSystem>(SystemUpdatePhase.GameSimulation);`

Each of the three is *also* registered at `LoadSimulation` (`:638`, `:642`,
`:651`), which is a real reconciliation pass but not a live tick.

`TrainMoveSystem` requires `Train`, `TrainNavigation`, `Moving`, `TransformFrame`
and excludes `TripSource` (`Game.Simulation/TrainMoveSystem.cs:362`,
`RequireForUpdate(m_TrainQuery)` at `:364`). With the phase never dispatched, a
train in the editor has no mover regardless of what is spawned.

## E3. Bogie articulation is derived from geometry frames, not authored animation

`TrainBogieFrameSystem` updates at `SystemUpdatePhase.Deserialize`
(`Game.Common/SystemOrder.cs:883`) — a deserialize-time reconciliation, not a
per-frame tick. `RequiredComponentSystem` adds `TrainBogieFrame` to any entity
that has `TrainCurrentLane` and lacks it
(`Game.Serialization/RequiredComponentSystem.cs:583`, `1357-1359`).

The renderer consumes it as a *buffer indexed by interpolated update frame*:

```csharp
// Game.Rendering/ObjectInterpolateSystem.cs:2033-2045
TrainBogieFrame bogieFrame = default(TrainBogieFrame);
TrainBogieFrame bogieFrame2 = default(TrainBogieFrame);
if (m_BogieFrames.TryGetBuffer(entity, out var bufferData))
{
    bogieFrame  = bufferData[(int)updateFrame];
    bogieFrame2 = bufferData[(int)updateFrame2];
}
```

So bogies articulate by sampling two adjacent geometry frames of the train's
motion along its lane. No lane movement implies no articulated frames.

## E4. The editor's animation controls cannot drive a bogie at all

`Game.UI.Editor/AnimationControlsPanel.cs:305-331`, `HaveRelevantOperatingBones()`
returns true only for this set:

`LookAtDirection, WindTurbineRotation, LookAtRotation, LookAtAim,
LengthwiseLookAtRotation, WorkingRotation, OperatingRotation, LookAtMovementX,
LookAtMovementY, LookAtMovementZ, LookAtRotationSide, LookAtAimForward,
LengthwiseWorkingRotation`, or a playback layer `PlaybackLayer0..7`.

`TrainBogie` and `VehicleConnection` are **absent**. The panel is for
building/efficiency animation (its own locale key is
`Editor.ANIMATION_UPDATE_BUILDING_EFFICIENCY`).

## E5. The only editor-side "TrainBogie" animation is a decorative wiggle

`Game.Rendering.Debug/RenderPrefabRenderer.cs:613-619`:

```csharp
if (type == BoneType.SteeringTire || type == BoneType.VehicleConnection ||
    type == BoneType.TrainBogie || type == BoneType.SteeringRotation ||
    type == BoneType.SteeringSuspension)
{
    target.Rotate(Vector3.up, Mathf.Cos(Time.time * 0.5f) * Time.deltaTime * 10f, Space.World);
}
```

It wiggles the bone about world-up on a cosine. It cannot show whether a bogie
sits on the rails at the right height, whether a walkway stretches, or whether
the car inverts through a curve. `RenderPrefabRenderer` is instantiated by
`AssetImportPipeline.cs:3259` and `:3284` for import thumbnails, and by the debug
`PropRenderer`/`CharacterGroupRenderer`.

## E6. The editor exposes only four tools, none of which builds track

`Game.UI.Editor/` implementations of `EditorTool`: `EditorAssetImportTool`,
`EditorBulldozeTool`, `EditorPhotoTool`, `EditorPrefabTool` only.

`NetToolSystem` does contain editor branches (`Game.Tools/NetToolSystem.cs:5562`,
`:5938`, `:6261`, `:6526`, `:6666`, `:7079`, `:7700`), so net construction is not
structurally excluded from editor mode — but no editor UI exposes it, and
`ToolUISystem` gates on `gameMode.IsEditor()` at `:977`. Whether a mod could
drive `NetToolSystem` in editor mode is an open question, not an established fact.

## E7. This repo already tried the editor and went to a city to finish

`WORKFLOWS.md` steps 5-9 put the editor to work for import, bone-role setting,
stats and carriage wiring, and placement/screenshots. The articulation verdict was
then taken in a **loaded city**, `WORKFLOWS.md:206-211` verbatim:

> **Then watch it run.** Put a consist in a loaded city and confirm it
> articulates: sample `/object/list {"prefab":"GOMP36PH"}` twice ~0.5 s apart for
> ~25 m/s and a heading that changes 6-25 degrees on curved track, then `/camera`
> + `/screenshot`. A consist that does NOT articulate through a curve is a
> bone-role problem (`TrainBogie` on the bogie bones, `VehicleConnection` on the
> walkways), not a mesh problem.

TODO.md records the same division: the editor proves appearance, the city proves
motion. `scratch/todo-verdicts/curve-20deg.png` is the city-side artifact.

## E8. Measured costs in this environment

- cold `Cities2.exe` -> main menu -> in-city on the test city: **111.7 s**
  (`tools/testcity.py boot --wait`, zero clicks, pinned GUID)
- editor launch (`cs2_restart {editor:true}`) reaches the editor; import + place
  in it is what WORKFLOWS steps 5-9 already do
- offline Blender render, factory startup, 640x360: **7.5 s**

## E9. What the operator's two claims decompose into

1. "Blender cannot test the rigging and its interaction in the city" — **true**,
   and E3 explains why: articulation is a function of lane geometry frames, which
   only exist when a train is navigating a real network.
2. "We don't need a test city at all, we can test it all in the editor" —
   **contradicted by E1/E2/E3/E4/E5** for anything involving motion. It is
   supported for appearance, materials, LOD selection, placement scale and
   lighting, which is what the editor already does.

## Evidence the council does not have, and could be asked for

- Whether a mod can legally drive `NetToolSystem` in editor mode to lay track
  (E6 leaves this open).
- Whether `-startGame=` can be pointed at an editored/saved *map* rather than a
  city, i.e. whether an editor session can persist a scratch world.
- What fraction of real articulation defects (bone roles, bogie height, walkway
  stretch, inversion on curves) are visible in an editor placement shot versus a
  moving-consist shot.
