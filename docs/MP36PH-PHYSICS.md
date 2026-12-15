# MP36PH physics: what the numbers mean and what was chosen

The port's physics values used to be a guess (`150 km/h`, accel `3`, braking `6`). This
records the evidence behind the values now applied, and the one place they are stored.

## The decision table

<!-- Keep the columns and their order: `tests/test_mp36ph_physics.py` parses this table
     and fails if it disagrees with the values the port actually applies. -->
| CS2 key | CS1 asset | CS2 vanilla | Chosen | Unit | Reason |
| --- | --- | --- | --- | --- | --- |
| `m_MaxSpeed` | `24.0` | `320` | `86.4` | km/h | CS1 is m/s and CS2 is km/h, so the faithful transfer is `24.0 * 3.6`; 320 is a 320 km/h electric multiple unit, not a diesel commuter. |
| `m_Acceleration` | `1.0` | `5` | `1.0` | m/s² | Neither game converts it (`VehicleInitializeSystem.cs:365` copies it straight through), and 1.0 m/s² is realistic for a diesel: 0-86 km/h in ~24 s. |
| `m_Braking` | `2.0` | `10` | `2.0` | m/s² | Same pass-through, and `VehicleUtils.cs:787` consumes it as `v²/2a`, so 2.0 m/s² stops from 86 km/h in 144 m over 12 s — a plausible commuter-train stop. |
| `m_EnergyType` | *(absent)* | `Electricity` | `Fuel` | `EnergyTypes` | CS1 `VehicleInfo` has no energy field; an MP36PH-3C is diesel, and the vanilla cargo engine (`EU_TrainCargoEngine01`) is `Fuel` too. |

## Where the values actually live

`ProjectFiles/GOMP36PH/settings.json` **cannot hold these keys**. Its schema is
`Colossal.AssetPipeline.Settings`, whose only instance fields are `sharedAssets`,
`ignoreSuffixes`, `mainAsset`, `useProceduralAnimation`, `animations`, `texturesOnly`,
`createProceduralAnimationForPrefab` and `setupLODs` — there is no speed, acceleration,
braking or energy field anywhere in it (`ilspycmd -t Colossal.AssetPipeline.Settings
Colossal.AssetPipeline.dll`), and `AssetImportPipeline.GenerateJSONSchema()` closes the
document with `additionalProperties = false`, so an extra key is not an extension point.

So the physics is applied to the imported prefab instead, and the authoritative values are:

* `tests/test_port_mp36ph.py:42` — the `STATS` dict, asserted live against `/prefab`.
* `WORKFLOWS.md` step 8 — the same values in the `/prefab/set` call that applies them.
* `tools/build_cs2_train.py::cs1_vehicle_to_spec` — derives them from the CS1 manifest for
  the `.cok` route (`24.0 * CS1_MPS_TO_CS2_KPH` = 86.4, accel/braking copied).

`tests/test_mp36ph_physics.py` holds those three plus this table in agreement.

## What the CS1 numbers mean

From `out/GO_MP36_Classic_8-Car/manifest.json`, the `GO MP36 Classic 8-Car_Data`
object (`"GO MP36 Classic 8-Car_Data": {` at manifest line 3787; the fields quoted
below are lines 3949-3952) — the one that also carries the 8-entry `m_trailers`
list (line 3873) and is therefore the consist's head:

```json
{"m_maxSpeed": 24.0, "m_acceleration": 1.0, "m_braking": 2.0,
 "m_turning": 0.1, "m_attachOffsetBack": -0.1, "m_attachOffsetFront": 0.0}
```

The three `TrailerGO MP36 Classic 8-Car{0,1,2}` coaches carry the identical
`m_maxSpeed`/`m_acceleration`/`m_braking` (manifest lines 2953/3328/3703), so the
consist is uniform and CS2's `min(...)` aggregation cannot pick up a slower car.

Those are `VehicleInfo` defaults with no unit annotation
(`decomp/Assembly-CSharp/VehicleInfo.cs:270-277`: `m_acceleration = 1f`,
`m_braking = 2f`, `m_turning = 0.2f`, `m_maxSpeed = 20f`), so the unit has to be read off
the consuming code:

* `TrainAI.cs:955` — `Mathf.Min(m_info.m_maxSpeed, 8f * speedLimit)` compares it against a
  lane speed limit, and `TrainAI.cs:494` clamps a velocity delta to `braking`; both are
  velocity-family quantities, so `m_maxSpeed` is a speed, not a ratio or a `0..1` factor.
* `TrainAI.cs:977-980` fixes the units dimensionally, which is stronger than any UI string:
  `float num = 0.5f * lastFrameData.m_velocity.sqrMagnitude / m_info.m_braking;` is then
  compared against `Vector3.Distance(position2, bezier.a)` — a distance in **metres**.
  `v²/2b` only yields metres if `v` is m/s and `b` is m/s², so both are SI simulation
  quantities, and `TrainAI.cs:1229-1234` (`CalculateMaxSpeed`) solves the matching
  `v² = u² + 2as`. So `m_braking` is an **acceleration** and `m_acceleration` its mirror;
  neither is a "per step" multiplier.
* The `* 3.6f` at `MeteorWorldInfoPanel.cs:42` is the km/h display conversion, and the
  `* 3.75f` inside `Vehicle.cs:920` is render-side smoothing (`3.75 = 15/4`) on the same
  m/s value. Neither redefines the simulation unit, and nothing in the AI divides these
  fields by a frame rate.

### The "320" was two different things

* In the CS1 asset, `320` is `PassengerTrainAI.m_passengerCapacity` (manifest lines
  2990 and 3365). It is a **seat count**: two of the coach objects carry 320, the third
  carries 280 (line 3740), and the `_Data` object carries 10 (line 3986). It is not a
  speed.
* In CS2, `320` **is** a real `m_MaxSpeed`: the live `/prefab` capture in
  `tests/test_vanilla_train_spec.py:42` and `:58` records `m_MaxSpeed: 320` for
  `EU_TrainPassengerEngine01` and `NA_TrainPassengerEngine01`, and `:186` re-asserts it.

Both are true, which is why the TODO conflated them. The vanilla 320 km/h figure could not
be re-derived from shipped content: the base-game `.cok` files hold only
Geometry/Surface/Material/Texture entries, no `.Prefab` at all, so the numbers rest on the
recorded live capture (plus `TrainPrefab.m_MaxSpeed = 200f` as the code default).

## The CS2 unit, and why it bounds the number

`Game.Prefabs/VehicleInitializeSystem.cs:364-366` bakes a prefab into runtime data:

```csharp
value.m_MaxSpeed = prefab.m_MaxSpeed / 3.6f;
value.m_Acceleration = prefab.m_Acceleration;
value.m_Braking = prefab.m_Braking;
```

So prefab `m_MaxSpeed` is **km/h** and is converted to m/s for simulation, while
acceleration and braking are **already m/s²** and pass through untouched. That is the
whole conversion, and it is why `1.0`/`2.0` transfer but `24.0` does not.

Downstream, `Game.Vehicles/VehicleUtils.cs:797-800` uses both as accelerations
(`currentSpeed + new float2(-m_Braking, InverseSmoothStep(...) * m_Acceleration) * timeStep`)
and `:785-787` computes `GetBrakingDistance` as `0.5 * speed * speed / m_Braking`.

Crucially, `Game.Simulation/TrainNavigationSystem.cs:862` caps the train at
`min(prefabTrainData.m_MaxSpeed, trackLaneData.m_SpeedLimit)`, and `TrackPrefab.m_SpeedLimit`
defaults to `100f` km/h. A prefab's `m_MaxSpeed` is therefore an upper bound that track
geometry can lower; 86.4 km/h sits just under the default track limit, so it is a value a
player can actually see rather than a number the track overrides.

Also relevant to consist choice: `TrainNavigationSystem.cs:408-410` (inside `UpdateTrainLimits`)
takes the **minimum** of `m_MaxSpeed`, `m_Acceleration` and `m_Braking` across every vehicle
in the layout, so a slower coach drags the whole train down to its numbers.

## What would change the decision

* **If the train visibly crawls in game**, raise `m_MaxSpeed` toward the vanilla family's
  scale. The CS1 asset is the floor, not a cap: a modded asset may legitimately be faster
  than the workshop original.
* **If it feels sluggish off the line**, move `m_Acceleration`/`m_Braking` toward the
  vanilla cargo diesel (`EU_TrainCargoEngine01`: `4`/`8`) rather than the passenger electric
  (`5`/`10`). The 1.0/2.0 figures are physically realistic but are the slowest in the game.
* **If the bilevel coaches are ported** (`TODO.md`), check their `m_maxSpeed` first: the
  consist minimum above means a slower coach would override the loco.
* **If a battery/electric variant is ever made**, change `m_EnergyType` (`Fuel` = 1,
  `Electricity` = 2, `FuelAndElectricity` = 3).
