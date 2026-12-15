# Vehicle state — the shared post-import gate for NEW assets

Four buses and the TTC T1 are imported with the official importer
(`preset: ExistingPrefab`, cloned from a vanilla template). The import does not
carry over the parts that make a vehicle *behave*: bone roles come back
`None`, the stats come back at the template's figures, and `m_Carriages` is
whatever the template shipped with. `tools/vehicle_state.py` is the small shared
baseline for stating what the deployed prefab must be, applying the parts the
importer dropped, and proving the result **without** trusting its own request.

`tools/asset_reimport.py` is the same idea for the GO family, whose state file is
*recorded* from a live prefab. This tool is for assets that have no "before": the
state is authored from the CS1 source and `docs/PORT-ARCHETYPES.md`. The two
tools do not read each other, and this one refuses a state file that holds
`enginePrefab` (the recorded shape) rather than overwriting it.

## The contract

`ports/<Name>.state.json`, new assets only. The following is a shortened
[actual T1 front](../ports/TTCT1Subway.state.json). Import and configure
[its car](../ports/TTCT1SubwayCar.state.json) first.

```json
{
  "asset": "TTCT1Subway",
  "preset": "ExistingPrefab",
  "template": "SubwayEngine01",
  "prefabType": "MultipleUnitTrainFrontPrefab",
  "fields": {
    "m_TrackType": "Subway",
    "m_EnergyType": "Electricity",
    "m_MaxSpeed": 72,
    "m_Acceleration": 1,
    "m_Braking": 2,
    "m_Turning": {"x":90,"y":10},
    "m_BogieOffset": {"x":0,"y":0},
    "m_AttachOffset": {"x":0,"y":0},
    "m_MinMultipleUnitCount": 1,
    "m_MaxMultipleUnitCount": 1,
    "m_AddReversedEndCarriage": false,
    "PublicTransport.m_TransportType": "Subway",
    "PublicTransport.m_PassengerCapacity": 66,
    "PublicTransport.m_MaintenanceRange": 850,
    "PublicTransport.m_Purposes": "TransportLine"
  },
  "boneRoles": {
    "TTCT1Subway_RootBone": "None",
    "TTCT1Subway_BogieFront": "TrainBogie",
    "TTCT1Subway_BogieRear": "TrainBogie"
  },
  "carriages": [
    {"m_Carriage":"TTCT1SubwayCar","m_MinCount":1,"m_MaxCount":1,"m_Direction":"Reversed"},
    {"m_Carriage":"TTCT1SubwayCar","m_MinCount":1,"m_MaxCount":1,"m_Direction":"Default"},
    {"m_Carriage":"TTCT1SubwayCar","m_MinCount":1,"m_MaxCount":1,"m_Direction":"Reversed"},
    {"m_Carriage":"TTCT1SubwayCar","m_MinCount":1,"m_MaxCount":1,"m_Direction":"Default"},
    {"m_Carriage":"TTCT1SubwayCar","m_MinCount":1,"m_MaxCount":1,"m_Direction":"Reversed"}
  ],
  "source": {"package": "TTCT1SubwayTrain (workshop 1099852581)", "leadMesh": "Object001.obj"},
  "notes": ["Six vehicles including the front. CS1 20 m/s -> CS2 72 km/h."]
}
```

`python tools/vehicle_state.py template --name NEWBUS1` prints a bus-shaped
skeleton of this (placeholders, no file written).

Rules the schema enforces, each for a reason that cost someone a day:

| rule | why |
|---|---|
| `asset` must equal the file name | two names for one thing drift apart silently |
| `preset` must be `ExistingPrefab` | cloning is an import decision, not a field write |
| `template` must be named | it is the only way `verify` can explain a wrong class |
| `prefabType` must be a known vehicle class | `/prefab/set` cannot change a class |
| `fields` keys are `/prefab/set` paths, no `[n]` | an array write is how an inherited entry survives |
| `m_Carriages` only via `carriages` | the array is resized in exactly one place |
| a carriage is a NAME, never an index | an entity index is meaningless in the next session |
| a bone name is the exact exported name | the importer matches on it; a typo writes nothing |
| `m_MaxSpeed` is km/h in 10..400 | CS1 stores m/s; 20 written as 20 instead of 72 is the unit slip |
| a train front with `carriages` must state `m_AddReversedEndCarriage` | the template default is `true`, and true appends a reversed copy of the **engine** as the tail carriage (`MultipleUnitTrainFrontPrefab.cs:53-56`) |
| `carriages: []` and an omitted `carriages` mean the same thing, and both are checked against the file | an empty list is a declaration, not an omission: a template that already carries entries cannot be emptied (`BridgeWorld.cs:288` appends but never shrinks) |
| a declared `m_Carriage` must name an imported prefab | the path is a NAME resolved by `RequirePrefab` at write time (`BridgeWorld.cs:348`), so an unimported coach is a failed write or a coach that never spawns |

## Commands and write order

From the repo root (substitute one of the [six imported names](results/README.md)):

```bash
python tools/vehicle_state.py template --name NEWBUS1
python tools/vehicle_state.py preflight --name TTCT1Subway --strict
python tools/vehicle_state.py plan --name TTCT1Subway --json
python tools/vehicle_state.py apply --name TTCT1Subway --dry-run
python tools/vehicle_state.py verify --name TTCT1Subway --strict
# Only with the lease in the pinned city, after import and plan review:
python tools/vehicle_state.py apply --name TTCT1Subway
python tools/vehicle_state.py verify --name TTCT1Subway --live --strict
# Alternative to the two commands above: run --name TTCT1Subway --live --strict
```

`plan` and file verification require a deployment, not a process. Live reads and
writes use the pinned-city guard. `run` includes a write, except with `--dry-run`.
Save the meshes **before** the root: registering the T1 car first picked up
7.437 m fallback bogies, while re-registering after the typed meshes yielded
8.9658 and 8.6795 m. Import and finish the car before the head. All four
Bus03 clones explicitly replace Evacuation with TransportLine. Confirm the
derived values after a fresh boot, not only in the mutation session.

Live receipts go to `ports/<Name>.verify.json`. With the standard ports directory
file-only verification goes to `out/vehicle-state/<Name>.verify.json` to avoid
erasing live evidence. A separate `--ports` workspace receives its own reports.

## What `verify` reads, and why it can disagree with `apply`

`/prefab/set` replies `{"ok": true}` about the in-memory object. Everything
interesting lives behind that reply, so `verify` never consults it:

1. **the saved `.Prefab` text** — parsed by `tools/prefabcheck.py`'s readers
   (`_field`, `_bool_field`, `_vec2`, `_bones`, `_carriages`), a different
   implementation from the one that built the request. A bool is read with the
   bool reader: reading `m_AddReversedEndCarriage` as a number makes `false` and
   *absent* the same answer.
2. **the FBX on disk** — triangle count × 3 against `m_IndexCount`, vertex count,
   and the AABB converted from centimetres to metres against `m_Bounds`.

   `m_Bounds` is compared **per axis, as an interval** (`bounds_mismatch`), never
   endpoint by endpoint. A mirrored export negates the online interval — prefab
   `-1.705539 .. 1.70208287` for an FBX of `-1.702082977 .. 1.705538940` — and an
   endpoint-wise `abs` turns that into `1.705539 .. 1.70208287` against
   `1.702082977 .. 1.705538940`, i.e. a minimum above its own maximum, reported as
   a size error on both corners of a correct D4505 import. The mirror is accepted
   on **x only**, because a y or z flip is a mesh upside down or a vehicle facing
   the wrong way, and it is recorded as `facts.geometry.<LOD>.bounds.xMirrored`
   rather than silently absorbed. `abs` per endpoint also excuses an inverted
   interval, whose two magnitudes are the FBX's own pair.
3. **the `.Prefab.cid` sidecar chain** — `m_Meshes[0].m_Mesh` and each
   `m_Carriages[i].m_Carriage` are CIDs; the sidecars resolve them to files, so
   the consist is checked by *name* rather than by trusting the array.
4. **the LOD chain** — `LodProperties.m_LodMeshes` lists the levels **above**
   LOD0 (`"$rlength": 2` for three FBX files, measured on GOMP36PH). Comparing
   against the file count fails a correct import.
5. **optionally the ECS buffer** (`--live`) — `VehicleCarriageElement` is written
   by `MultipleUnitTrainFrontPrefab.LateInitialize`, which no `/prefab/set` path
   can reach, so a matching buffer cannot be an echo of the request. Its expected
   length is `len(carriages) + (1 if m_AddReversedEndCarriage else 0)`, and each
   element is checked by **target** as well as by count: the declared
   `m_Carriage` name is resolved to its own prefab entity (`/prefab/ecs` with no
   fields returns `{entity}`) and compared with the element's `m_Prefab.Index`.
   Counts and direction can agree while the element names a different vehicle —
   that is exactly the GOMP36PH defect, so a count-only check would pass it.
   A road vehicle has no such buffer, and for a `CarPrefab` that absence is
   reported as `live.no_consist` (INFO), not as a failure — but it does not end
   the report, because the derived-component checks below still apply to a bus.
   With `--live` the buffer and the saved file are ALSO compared to each other:
   the buffer is built once at registration, so a field written afterwards yields
   a file that matches the state and a buffer that does not — the fix there is a
   re-import, not another write.

   The same request reads the components the engine **derives** from the prefab
   fields, and one round trip is the whole point (the game is behind a lock):
   `CarData` (and `TrainData`) are built by `VehicleInitializeSystem` at
   registration, and `PublicTransportVehicleData` by `PublicTransport`
   (`PublicTransport.cs:62`). Two of those comparisons are not obvious:

   - **speed is divided by 3.6.** `VehicleInitializeSystem.cs:381` (and `:364`
     for trains) writes `m_MaxSpeed = prefab.m_MaxSpeed / 3.6f`, so a declared
     72 km/h must read back as **20 m/s**. A live value of exactly the declared
     number means the vehicle moves 3.6× too fast, and it is also what a checker
     that forgot the division would call correct.
   - **the purpose mask is derived, not declared.** The file carries
     `PublicTransport.m_Purposes`; the ECS component carries `m_PurposeMask`, and
     the two are compared against each other. `PublicTransport.cs:33` gates the
     whole transport-line dispatch on `(m_Purposes & TransportLine) != 0`, so a
     bus imported over `Bus03` inherits **Evacuation** and never runs a line while
     `m_TransportType` reads back perfectly healthy. That is measured, not
     hypothetical: it is what the real D4505 import did. `m_PurposeMask` is
     therefore refused in `fields` (`state.fields.purpose_mask`) — a write there
     is a value the engine rebuilds at the next registration.

   An ECS enum arrives as its MEMBER NAME (`"m_SizeClass": "Large"`,
   `"m_PurposeMask": "Evacuation"` in the receipt) rather than as the file's
   integer, so both sides go through `_ecs_number`/`declared_number`. Comparing a
   name with an int is how a correct import gets reported as a mismatch.

   **a declared value the reply does not carry is an ERROR**, `live.derived_absent`
   — "UNCHECKED, not correct". The component being present while the field is
   missing is exactly where a `continue` turns a skip into a pass, so speed,
   energy, acceleration, braking, `m_SizeClass` (a `CarData` field only,
   `CarData.cs:10` — `TrainData` has no equivalent), capacity, transport type and
   the purpose mask all have to be answered once declared.

   **the container is chosen by family, not guessed.** A train front and a train
   *car* both carry `TrainData`; only a road vehicle carries `CarData`
   (`CarData.cs:8`, `TrainData.cs:9`). Measured in
   `out/asset-lab/.../before-members`: `SubwayEngine01` replies with
   `TrainData {Subway, Electricity, 66.66667, 6, 12}` and no `CarData`; `Bus03`
   replies with `CarData` and `"TrainData": null`. The container being absent is
   an ERROR in both directions (`live.car_data`, `live.train_data`) and does not
   depend on a declaration: the engine adds the component from the prefab's own
   statistics, so a train with no `TrainData` is not the class the state claims.
   Skipping that check for one family is how one family passes for being silent.

   **a missing carriage buffer is excused only by the CLASS.** Exactly two
   prefab classes add `VehicleCarriageElement` — `MultipleUnitTrainFrontPrefab`
   (`:35`) and `TrainEnginePrefab` (`:24`) — and the two car classes add
   `TrainCarriageData` instead (`MultipleUnitTrainCarPrefab.cs:13`,
   `TrainCarPrefab.cs:13`); `NA_TrainPassengerCar01` and `SubwayCar01` both reply
   `"VehicleCarriageElement": null`. So a car declaring no consist is INFO
   `live.no_consist`, while a front or an engine with `carriages: []` and no
   buffer is still `live.no_buffer` — the absence is a wrong class, and an empty
   declaration is not evidence to the contrary. A car that *does* declare a
   consist is `live.no_buffer` too.

`PublicTransport.m_Purposes` may be one member name or a comma-joined set: the
bridge parses enums with `Enum.Parse(t, s, true)` (`BridgeWorld.cs:351`), so
`"TransportLine, Other"` is a real value (9). Comma-joining is accepted for
`PublicTransportPurpose` **only because it is `[Flags]`** (`PublicTransportPurpose.cs:5`),
where the members are OR-ed and every combination is a meaningful mask.

Two rules here are the tool's **policy**, not a copy of what the bridge does —
the difference matters, because a claim about `Enum.Parse` that is wrong is how a
checker starts agreeing with itself:

- **a comma list is refused on a plain enum.** `Enum.Parse` does NOT reject it
  (probed against .NET: `Enum.Parse(typeof(DayOfWeek), "Monday,Tuesday")` does not
  throw); it returns a number that is no member at all, which would reach the
  engine as a garbage vehicle class. So `"Bus, Car"` is refused in
  `state.fields.enum`, deliberately stricter than the bridge.
- **member names must be bare.** Probed: `Enum.Parse(typeof(DayOfWeek), "Friday")`
  succeeds, while both `"DayOfWeek.Friday"` and `"System.DayOfWeek.Friday"` throw
  `Requested value ... was not found`. A dotted declaration is therefore refused
  rather than stripped — it is a value the bridge cannot take, so the tool must
  not emit it.

`plan` re-runs the schema for that reason: it is fed straight to `/prefab/set`,
and `apply_plan` validates nothing of its own. Accepted — on the write side
*and* on the read-back: `read_field` resolves a joined value through the same
`_enum_value`, because a membership test against the single member names turned a
correct 9 into "the field is absent". A declaration with
no `TransportLine` bit is a **warning** — correct for an evacuation or prisoner
asset, wrong for anything that should run a line — and an *undeclared* purposes
on a passenger vehicle warns too, because the value is then the template's and
invisible in every other field.

The file is also read for its own consistency, without consulting the state at
all: `m_TrackType` and `PublicTransport.m_TransportType` must pair
(`Train↔Train`, `Subway↔Subway` — nothing in the engine relates the two fields,
so a mismatch imports cleanly and the vehicle then dispatches onto track it
cannot use), the `PublicTransport` component must exist, and its capacity must
be above zero.

Failures are errors, never warnings: wrong class, missing asset, an untyped bone,
a track/transport/stat mismatch, a mismatched or reversed coach, a declared coach
whose prefab was never imported, a carriage element pointing at the wrong
vehicle, and a template that carries **more** carriage entries than the state
declares (the bridge can append but never shrink, so refusing is the only honest
answer).

`plan` and `verify` reach the consist verdict from ONE reading — `consist_shape`
and `consist_problem` in `tools/vehicle_state.py`, called by both. They used to
derive it separately and disagreed twice: `carriages: []` was falsy to `plan` (it
wrote nothing) while `verify` failed on the entries still in the file, and then an
*omitted* `carriages` key had the same defect from the other side. Both were plans
that could not be carried out reporting `ok` until the read-back. The shape
verdict now comes from one function, so a third phrasing cannot reintroduce it
without failing `TestOmittedConsist::test_the_plan_and_the_read_back_agree_on_the_omitted_key`.

They still differ where the evidence differs, and that is deliberate: `plan` can
only ask whether the declared name is loadable (a name lookup, before the write),
while `verify` follows the CID the file actually holds (a sidecar lookup, after
it). One is the pre-write half of "this coach will spawn", the other the
post-write half.

That last pair differs from `tools/prefabcheck.py` on purpose. `prefabcheck`
reports a dangling consist CID as `prefab.member_unresolved` **WARN**, because it
inspects a prefab with nothing to compare against and the CID may belong to an
asset imported elsewhere. Here the state *names* the member, so the absence
answers a question that was asked — a coach that will not spawn.

Every engine citation the tool prints (`Foo.cs:123`) is pinned by
`tests/test_vehicle_state.py::TestCitations`: the cited line has to *contain* the
quoted expression, and a citation the test does not know about fails the suite.
Three of these were wrong by several lines before that test existed, and the
messages still read plausibly.

`verify` also refuses to be handed the plan: `verify_deployed(name, state,
imported, ...)` takes no plan object, so it cannot agree with a request it never
saw.

## Choosing a template is half the decision

The vanilla metro fronts are not interchangeable, because a clone inherits their
consist and `/prefab/set` can append to `m_Carriages` but never shrink it:

| template | class | `m_TrackType` | `m_AddReversedEndCarriage` | carriage entries |
|---|---|---|---|---|
| `MetroRusichx2` | `MultipleUnitTrainFrontPrefab` | 4 (Subway) | true | 2 |
| `MetroRusichx3` | `MultipleUnitTrainFrontPrefab` | 4 (Subway) | true | 4 |
| `MetroRusichx5` | `MultipleUnitTrainFrontPrefab` | 4 (Subway) | true | 8 |

(measured from `samples/reference_train/*.Prefab`, pinned by
`tests/test_vehicle_state.py::TestVanillaTemplates`.) So a T1 declaring fewer
than eight carriage entries **cannot** be cloned from `x5`: the plan refuses with
"the template carries 8 m_Carriages entries but the state declares N", which is
the honest answer — the alternative is shipping five inherited coaches. Pick the
`xN` whose entry count is at most what you declare, and declare the rest.

## A second import of the same asset is refused, not resolved

An import writes `<Name>_<32hex>.Prefab`. Import the same folder twice and there
are two, with different hashes; the game registered one of them and the file name
cannot say which. `tools/prefabcheck.py` sorts by size and returns the first,
which is right after exactly one import and a coin flip after two — so both
`plan` and `verify` refuse (`verify.ambiguous_asset`, `verify.ambiguous_lod` for
a duplicated `LODn Mesh`). Stop the game, back up only verified member files
outside the scanned tree, and re-import into a clean seed folder. Reading the wrong file and passing is worse than not reading at all.

## What this tool will not do

* No import, no stop/start of the game, no `/object/*`, no file deletion, no
  `shutil`, no subprocess: it is a prefab writer. `tests/test_vehicle_state.py`
  reads this module's own source to keep it that way (the route allowlist is
  `/prefab/set`, `/prefab/ecs`).
* No write to a prefab that is not `<Name>`, `<Name> Mesh` or `<Name>_LODn Mesh`
  — `/prefab/set` resolves a name globally, so a wrong name silently edits the
  vanilla template every clone shares.
* No write when the city is unknown, and never when it is not the pinned test
  city (`c51c00000000000000000000000000a1`).
* No fallback to the vanilla prefab, and no bulk removal of anything.

## Parent acceptance recipe

```bash
# 0. offline gate (seconds, no game)
python -m pytest tests/test_vehicle_state.py -q
python tools/vehicle_state.py preflight --name <Name>   # exit 0

# 1. import (parent owns this), then plan and read the plan before writing:
python tools/vehicle_state.py plan --name <Name>        # exit 0, ops listed with --json

# 2. write and read back in the pinned test city; verify again after cold boot:
python tools/vehicle_state.py run --name <Name> --live --strict
python tools/vehicle_state.py verify --name <Name> --live --strict --json

# 3. independent cross-check of the same files:
python tools/prefabcheck.py <seed> --asset-dir ProjectFiles/<Name>
```

The two-source check the parent can do by hand, without rerunning anything:

1. open `ports/<Name>.verify.json`. `facts.fields` holds what `verify` read out
   of the **saved file**, and `facts.carriages.entries` the consist. Grep the
   deployed `.Prefab` for the same values — same numbers, different tool.
2. `facts.bones.<LOD>` is what the mesh prefab says, `facts.lodEntries` the
   `m_LodMeshes` length (levels above LOD0, so one fewer than the FBX count),
   `facts.geometry.<LOD>` the FBX triangle count next to `m_IndexCount`.
3. with `--live`, `facts.live.ecsTargets` lists, per carriage, the entity the
   state named and the entity the engine's buffer points at. Those two are the
   only place a wrong coach is visible; equal counts prove nothing.

If `apply` says `ok` and `verify` says `field_absent`, the save never happened.
If `verify` passes but `--live` reports `live.file_vs_ecs`, the write landed
*after* the engine built the buffer and the prefab has to re-register.
