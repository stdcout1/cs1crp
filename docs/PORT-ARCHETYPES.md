# CS1 → CS2 vehicle port: the archetype decision

Which CS2 template should a port use? These are the choices tested in the
[five-port wave](results/README.md), with the fields that cannot be inherited.

Verified against the installed `Game.dll` (decompile) and the live prefab
database (bridge `GET /prefab`, `POST /prefabs`), not from a wiki.

## The answer

| CS1 asset | CS2 archetype | template to clone | why |
|---|---|---|---|
| metro train (Toronto T1) | `MultipleUnitTrainFrontPrefab`, `m_TrackType = Subway` | `SubwayEngine01` with `SubwayCar01` for the trailers | stock subway, no third-party dependency; the lead owns the carriage list |
| single-unit bus (Enviro 500, MCI D4505, Orion VII) | `Game.Prefabs.CarPrefab` | `Bus03` (Fuel) | explicitly set `PublicTransport.m_Purposes` to `TransportLine` |
| articulated bus (Nova LFS60) | `CarPrefab` — **do not** model the articulation | `Bus03` | CS2 has no articulated bus archetype; see below |

## Evidence: a bus is a `CarPrefab`, and there is no `BusPrefab`

`Game.Prefabs.CarBasePrefab` (abstract) carries exactly the vehicle physics a bus
needs, and `CarPrefab : CarBasePrefab` adds the ECS wiring:

```csharp
public abstract class CarBasePrefab : VehiclePrefab {
    public SizeClass m_SizeClass;
    public EnergyTypes m_EnergyType = EnergyTypes.Fuel;
    public float m_MaxSpeed = 200f;
    public float m_Acceleration = 5f;
    public float m_Braking = 10f;
    public float2 m_Turning = new float2(90f, 15f);
    public float m_Stiffness = 100f;
}
```

`CarPrefab.GetArchetypeComponents` adds `Car`, `BlockedLane`, and when `Moving`:
`CarNavigation`, `CarNavigationLane`, `CarCurrentLane`, `PathOwner`, `PathElement`,
`Target`, `Blocker`, `Swaying`. `GetPrefabComponents` adds `CarData` + `SwayingData`.

There is no separate bus vehicle class. A bus is a car whose
`PublicTransport` component says so. But checking the transport **type** is
not enough. The loaded vanilla `Bus03` on 1.7.0f1 was a large fuel-powered
`CarPrefab`, speed 150, acceleration 6, braking 12, with:

```text
PublicTransport.m_TransportType       Bus
PublicTransport.m_PassengerCapacity   80
PublicTransport.m_Purposes            Evacuation
```

The component and ECS mask agree (local receipts
`out/asset-lab/20261214-171511/before-members/Bus03.prefab.json:111–113`
and `Bus03.ecs.json:26–28`). The D4505 initially inherited this mask.
All four bus states explicitly set `TransportLine` and their cold ECS checks
require it. Check the imported component list too: the D4505 did **not**
inherit the template's `EffectSource`. See [the measurements](optimize/ddgo.md).

## Evidence: a metro is a `MultipleUnitTrainFrontPrefab` with `TrackTypes.Subway`

```csharp
public abstract class TrainPrefab : VehiclePrefab {
    public TrackTypes m_TrackType = TrackTypes.Train;
    public EnergyTypes m_EnergyType = EnergyTypes.Electricity;
    public float m_MaxSpeed = 200f;  public float m_Acceleration = 5f;  public float m_Braking = 10f;
    public float2 m_Turning = new float2(90f, 15f);
    public float2 m_BogieOffset = new float2(4f, 4f);
    public float2 m_AttachOffset = new float2(0f, 0f);
}

[Flags] public enum TrackTypes : byte { None = 0, Train = 1, Tram = 2, Subway = 4 }
```

`TrainCarPrefab : TrainPrefab` is the *car*; `MultipleUnitTrainFrontPrefab` is
the *consist* (it owns `m_Carriages`, `m_AddReversedEndCarriage`,
`m_Min/MaxMultipleUnitCount`). `TrainEnginePrefab` is the loco-hauled variant and
carries no `m_Carriages`, so it cannot express "N mixed cars" — see `TODO.md`.

A useful comparison, but **not** the import template, is the Paradox mod
`MetroRusichx5`:

```
prefabType: MultipleUnitTrainFrontPrefab
m_TrackType: Subway      m_EnergyType: Electricity
m_MaxSpeed: 180          m_Acceleration: 6   m_Braking: 12
m_MinMultipleUnitCount: 1  m_MaxMultipleUnitCount: 1
m_Carriages: 8 entries
m_AddReversedEndCarriage: true
```

The bridge can append to a carriage array, not shrink it. Eight rows cannot
be reduced to the five needed here. Use vanilla `SubwayCar01`
(`MultipleUnitTrainCarPrefab`) for the car, then `SubwayEngine01` for the
front. Both are subway vehicles already, unlike `NA_TrainPassengerEngine01`.
Disable the extra reversed front, specify all five car rows and check the
derived buffer after reloading. [Actual T1 evidence](optimize/t1.md).

## The articulated bus (Nova LFS60) — the honest limit

`Nova LFS60` is an articulated 60 ft bus: the CS1 package carries a
`TrailerTTCNovaLFS600` GameObject next to the main one, which is how a 60-foot
articulated bus is built in CS1.

CS2 has `CarTrailerPrefab`, but it is **not** this:

```csharp
public class CarTrailerPrefab : CarBasePrefab {
    public CarTrailerType m_TrailerType = CarTrailerType.Towbar;
    public TrailerMovementType m_MovementType;
    public float3 m_AttachOffset = new float3(0f, 0.5f, 0f);
    public CarBasePrefab m_FixedTractor;   // the tractor it is towed by
}
```

`CarTrailerType.Towbar` + `m_FixedTractor` + `CarTrailerLane` is a *towbar tow*,
a trailer articulated behind a tractor unit. A transit agency articulated bus is
a single vehicle whose two halves pivot on a turntable under one body; nothing in
the enum models that. Vanilla CS2 ships no articulated bus at all.

**Decision for the Nova lane:** import it as a single rigid `CarPrefab`. The two
articulation halves get joined into one mesh at the pivot, the turntable
bellows is modelled as part of the body, and the vehicle turns as a rigid unit.
That is wrong on a tight corner — a real 18 m articulated bus cuts the corner
differently — and the lane must write that limitation into the port's notes
rather than claim it is right. Do **not** try to reach the correct behaviour by
cloning `CarTrailerPrefab`: `m_FixedTractor` needs a tractor prefab that is not a
bus, so the result would be a towed trailer, not a bus that carries passengers.

## Physics: CS1 metres per second × 3.6 = CS2 km/h

`docs/MP36PH-PHYSICS.md` settled this for the train and the rule carries over:
CS1's `VehicleInfo.m_maxSpeed` is **m/s**, CS2's `m_MaxSpeed` is **km/h**
(×3.6); `m_acceleration` and `m_braking` are m/s² in both and pass through
unchanged. Every vehicle in this wave reads `m_maxSpeed = 20.0` in CS1, i.e.
**72 km/h**.

Vanilla CS2 buses read 150 km/h, which is not a realistic bus speed. The MP36PH
precedent chose the CS1 asset's own figure over "whatever vanilla does", and the
wave follows it: **72 km/h**, accel 1.0, braking 2.0, taken from the asset. Note
the divergence in the lane's notes so the next person does not "correct" it.

`m_EnergyType`: `EnergyTypes { None=0, Fuel=1, Electricity=2, FuelAndElectricity=3 }`.
The Enviro 500, D4505 and Orion VII are diesel in CS1 → `Fuel`. The T1 subway is
electric → `Electricity`. The Nova also uses `Fuel`.

## What each lane must produce

1. `out/recon/<Package>/` — already dumped by the supervisor, do not re-dump.
2. `ProjectFiles/<PascalName>/` — `<Name>.fbx`, `<Name>_LOD1.fbx`, optionally
   `_LOD2.fbx`, the four PNGs, `settings.json`. **No underscore in the asset
   name** (`AssetUtils.ParseName` splits on `_`; see `WORKFLOWS.md`).
3. A `ports/<Name>.state.json` recording the clone template, the field values
   written, and the prefab name created.
4. An `OPTIMIZE.md` section under the lane's heading.
