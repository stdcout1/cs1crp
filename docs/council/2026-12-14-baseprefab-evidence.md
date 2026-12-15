# Council evidence pack — "if trains must clone the vanilla base prefab, do we still need to test articulation?"

Date: 2026-12-14. Convened at the operator's request. Corpus `bc470a5dea6ca917`
(game build `bc470a5d`). Follows
`docs/council/2026-12-14-editor-vs-testcity-memo.md`.

## The operator's proposal, in the operator's words

> "I dont even need to think we need to test articulation if we force that trains
> must be from the train base prefab."

Then: "I like this, ask the council if we are missing anything else to test."

So there are **two** questions: (Q1) does forcing a base-prefab clone remove the
need to test articulation, and (Q2) what else is missing from the test surface
entirely — across porting, not just rigging.

## What the clone actually does — verified

### The clone keeps every prefab/component

`Game.Prefabs/PrefabBase.cs:399-415`:

```csharp
public PrefabBase Clone(string newName = null)
{
    PrefabBase prefabBase = (PrefabBase)ScriptableObject.CreateInstance(GetType());
    ProxyObject proxyObject = JSON.Load(JsonUtility.ToJson(this)) as ProxyObject;
    if (proxyObject != null) { proxyObject.Remove("components"); proxyObject.Remove("m_NameOverride"); }
    JsonUtility.FromJsonOverwrite(proxyObject.ToJSON(), prefabBase);
    prefabBase.name = newName ?? (base.name + " (copy)");
    foreach (ComponentBase component in components) { prefabBase.AddComponentFrom(component); }
    return prefabBase;
}
```

Type is preserved (`CreateInstance(GetType())`), serialized fields are copied, and
every component is re-added. Nothing gameplay-related is dropped.

### The importer then strips only sub-objects and swaps in our meshes

`Game.UI.Editor/AssetImportPanel.cs:1305-1323`:

```csharp
if (preset == Preset.ExistingPrefab && selectedTemplate != null)
{
    ...
    prefabBase = selectedTemplate.Clone(fileName);
    prefabBase.Remove<ObjectSubObjects>();
    prefabBase.Remove<ObjectSubAreas>();
    prefabBase.Remove<ObjectSubLanes>();
    prefabBase.Remove<ObjectSubNets>();
    prefabBase.Remove<NetSubObjects>();
    prefabBase.Remove<AreaSubObjects>();
    prefabBase.Remove<EffectSource>();
    prefabBase.Remove<ObsoleteIdentifiers>();
    AssetImportPipeline.targetDatabase.AddAsset(path, prefabBase);
    PopulateMeshes(prefabBase);
```

`PopulateMeshes` (generic branch, `:1507-1517645`) sets
`objectGeometryPrefab.m_Meshes = list2.ToArray()` from the imported render
prefabs — i.e. **our** mesh. The consist definition `m_Carriages` is *not* touched.

### Confirmed on our own deployed prefab

**Careful: two dumps exist and the older one is misleading.** `scratch/pf_GOMP36PH.json`
(20:56) and `scratch/lanec/pf_GOMP36PH_d6.json` (00:17) both show the carriage child
prefabs *inlined* with `m_EnergyType = Electricity`, `m_MaxSpeed = 320`,
`m_Turning = {90,10}` and **zero `CID:` refs**. Taken alone that reads as "the clone
inherited vanilla carriages". It does not. The authoritative artefact is the **saved
prefab on disk**, `ImportedData/GOMP36PH/GOMP36PH_000ef3b8579b491b168c6dd26fbbf50d.Prefab`,
which has three `CID:` refs and reads:

```
"m_Carriages": { "$rlength": 2, "$rcontent": [
  { "m_Carriage": $fstrref:"CID:e7f302ba4329039870e9562ab77926c7",   // GOMP36PHCoach
    "m_Direction": 2, "m_MinCount": 6, "m_MaxCount": 6 },
  { "m_Carriage": $fstrref:"CID:d0ec09583c4de25c16a6b826b3e5c5f4",   // GOMP36PHCab
    "m_Direction": 2, "m_MinCount": 1, "m_MaxCount": 1 } ] }
```

So the carriages **ARE ours** — wired by a later `/prefab/set` + `/prefab/save` step
(WORKFLOWS.md:180-190), which the stale in-bridge dump does not reflect. `m_Direction`
2 = `Random` in both.

Remaining true facts about the deployed prefab:
- `prefabType = MultipleUnitTrainFrontPrefab`, cloned from `NA_TrainPassengerEngine01`
- `m_AddReversedEndCarriage = true`, `m_MinMultipleUnitCount = m_MaxMultipleUnitCount = 1`
- engine fields ported: `m_EnergyType = Fuel`, `m_MaxSpeed = 86.4`, `m_Acceleration = 1`,
  `m_Braking = 2`, `m_BogieOffset = {0,0}`
- **the coaches did NOT get the same treatment**: `GOMP36PHCoach_02cb762….Prefab` still
  carries `m_MaxSpeed = 320`, `m_EnergyType = 2`, `m_Acceleration = 5`, `m_Braking = 10`
  — the template's values. So the consist is a 86.4 km/h diesel pulling 320 km/h
  electric-spec coaches. Whether that matters depends on whether carriage `m_MaxSpeed`
  is consumed at runtime; nobody has checked.
- `m_AddReversedEndCarriage = true` means the consist ENDS with a reversed copy of the
  *engine*, so our locomotive appears at both ends, with 6 coaches + 1 cab between.

### No importer code ever rewrites `m_Carriages`

`grep -rn "m_Carriages\|m_AddReversedEndCarriage\|MultipleUnitTrainFrontPrefab\|TrainEnginePrefab" Game.UI.Editor/AssetImportPanel.cs Game.AssetPipeline/*.cs` → **no hits.** Whatever `m_Carriages` the template had is what ships.

### What that means for the consist

`Game.Prefabs/MultipleUnitTrainFrontPrefab.cs:56-63`:

```csharp
if (m_AddReversedEndCarriage)
{
    buffer.Add(new VehicleCarriageElement(entity, 1, 1, VehicleCarriageDirection.Reversed));
}
```

`entity` here is the prefab itself. With `m_AddReversedEndCarriage = true`, the
consist is therefore: **our engine**, then the template's two carriages, then
**a reversed copy of our engine**. Our engine appears twice per consist, the second
time mirrored in Z, and `VehicleCarriageDirection.Random` on both middle carriages
means the game randomises their orientation too.

## The two functions that consume the rig — both sign-sensitive

### Bogies — `ObjectInterpolateSystem.cs:2113-2125` (dispatch)

```csharp
case BoneType.TrainBogie:
{
    float num = 2f;
    Entity entity, entity2;
    if (proceduralBone.m_ObjectPosition.z >= 0f == curReversed)
    { entity = bogieFrame1.m_RearLane; entity2 = bogieFrame2.m_RearLane; }
    else
    { entity = bogieFrame1.m_FrontLane; entity2 = bogieFrame2.m_FrontLane; }
```

The front/rear assignment is `(z >= 0) == curReversed` — **a sign test against the
reversal flag.** A bogie authored on the wrong side of z, or a `curReversed` that a
mod got wrong, silently puts the front bogie on the rear lane.

### Connections — `ObjectInterpolateSystem.cs:2202-2235`

`AnimateVehicleConnectionBone` picks the neighbour's edge from geometry bounds and
flips with the same flag:

```csharp
if (proceduralBone.m_ObjectPosition.z >= 0f == curReversed)
{
    if (nextGeometryData.m_Bounds.max.z == nextGeometryData.m_Bounds.min.z) { /* degenerate: bind pose */ }
    @float = new float3(proceduralBone.m_Position.xy, math.select(curGeometryData.m_Bounds.min.z, curGeometryData.m_Bounds.max.z, curReversed));
    ...
    if (nextReversed != curReversed) { quaternion2 = math.mul(quaternion2, quaternion.RotateY(MathF.PI)); }
}
```

Two properties matter here and both are **functions of our own geometry data plus
our own bone position**, with the neighbour's bounds supplying only a z:

1. the walkway is anchored to `curGeometryData.m_Bounds.max.z`/`min.z` **of our own
   mesh** — so our mesh length and pivot decide where the walkway sits relative to
   a carriage we do not control;
2. `nextReversed != curReversed` inserts a `RotateY(PI)` — the reversed-end-carriage
   path is a distinct code path, exercised only when `m_AddReversedEndCarriage` is
   true, which is exactly our configuration.

### And a missing rig is silent — `VehicleInitializeSystem.cs:216-229`

```csharp
if (num4 >= 2) { value4.m_BogieOffsets = new float2(bounds2.max.z, 0f - bounds2.min.z) - value4.m_BogieOffsets; }
else if (num4 == 1) { float num7 = MathUtils.Size(objectGeometryData2.m_Bounds.x) * 0.5f; value4.m_BogieOffsets = MathUtils.Center(bounds2.z) + num7 - value4.m_BogieOffsets; }
else { float2 float8 = new float2(objectGeometryData2.m_Bounds.max.z, 0f - objectGeometryData2.m_Bounds.min.z); value4.m_BogieOffsets = float8 - MathUtils.Size(objectGeometryData2.m_Bounds.z) * 0.15f - value4.m_BogieOffsets; }
```

With zero `TrainBogie` bones the game **invents plausible bogie offsets from the
bounding box** rather than failing. A train with no rig at all therefore still
moves along the rails and looks approximately right in a straight line — the defect
only shows on curves, which is why our earlier curve screenshot was the thing that
revealed it.

## Other things this evidence pack noticed, not yet tested anywhere

- `m_BogieOffset = {0,0}` on our prefab vs `TrainPrefab` default `{4,4}`
  (`TrainPrefab.cs:22`). `m_BogieOffsets` (plural) is derived from bones at
  `PrefabUpdate`; whether the singular `m_BogieOffset` is also consumed at runtime
  has not been checked.
- `m_Turning = {90,10}` on the engine vs its carriages `{90,10}` — matching, fine.
- The coach/cab prefabs still carry the template's `m_MaxSpeed = 320` / `Electricity`
  while the engine was ported to `Fuel` / 86.4. Whether a carriage's `m_MaxSpeed` is
  consumed at runtime (and so whether this is cosmetic) is unchecked.
- `m_AddReversedEndCarriage = true` puts a reversed copy of the ENGINE at the far end,
  so a consist is engine, 6 coaches, 1 cab, reversed engine. That is a deliberate
  vanilla pattern (push-pull), but nobody has confirmed it looks right with a
  locomotive-shaped asset at BOTH ends.
- `ProceduralAnimationProperties.BoneInfo.m_ConnectionID` and `m_SourceID` exist
  (`AssetImportPipeline.cs:258x`) and are copied by name; our recorded rig lists
  `_WalkwayRear` as a single `VehicleConnection`. Whether a consist needs *two*
  connection bones (one per end) is unchecked.

## Questions for the council

**Q1 — Sufficiency.** Does requiring every ported train to be an `ExistingPrefab`
clone of a vanilla `TrainPrefab` remove the need to test articulation at all? If
not, name precisely which properties remain ours to break, given the consist above
(our engine, vanilla carriages, reversed copy of our engine).

**Q2 — Completeness.** Independent of the clone decision, what is *missing from the
whole test surface* for this project — not only rigging? Read
`WORKFLOWS.md`, `TODO.md`, `AGENTS.md`, `tools/preflight.py` (its checks are:
`folder.missing`, `name.underscore`, `name.charset`, `folder.stray`,
`mesh.missing`, `lod1.missing`, `mesh.unreadable`, `mesh.unit_scale`,
`mesh.pivot_ground`, `lod.bbox_mismatch`, `mesh.tris_high`, `lod1.tris_high`,
`lod2.tris`, `rig.foreign_bone`, `rig.lod_mismatch`, `rig.empty_cluster`,
`rig.unreadable`, `textures.missing`, `settings.json`, `settings.missing`,
`lod.textures_unshared`, `textures.not_pot`, `maskmap.blue`,
`maskmap.gloss_flat`, `normal.blue_low`, `textures.size_mismatch`,
`uv.mirrored_flank`). What class of defect can pass every one of those and still
ship broken? Priorities matter: this project ports CS1 assets to CS2 and the
operator wants the loop faster, so cheap-and-decisive beats thorough-and-slow.

## Standing constraints

- `AGENTS.md` forbids loading the operator's own cities; a test city is the only
  world available, and it is mid-build.
- There is **no scenario framework** in this build (`cs2_api_search query=TestScenario`
  → only `TestScenarioHelperUnhandledException`), so no unattended in-game assertion
  runner exists.
- Measured: cold boot → in-city 111.7 s; Blender 640×360 offline render 7.5 s.
