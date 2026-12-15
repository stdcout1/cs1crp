# The test city

Port work runs against **`CS1CRP Test City`** and nothing else. This file is the
recipe, the measured costs, and the honest list of what the city cannot answer.

## The numbers, measured

| Step | Time | What it proves |
|---|---|---|
| `testcity.py boot --wait` (cold) | **95–126 s** | process → in-city, no clicks |
| `testcity.py rail` on a cold city | **1.5 s** | loop + station emitted, counts read back |
| **cold → train screenshot** | **128.5 s** | the whole point of the city |
| original static shot (before identity and cleanup checks) | **0.36 s** | place → screenshot, one asset |
| place only | 0.14–0.21 s | `/object/place` |
| one iterate cycle (remove, place, camera, shot) | **0.20 s** | edit-and-look once the city is up |

Cold is dominated by the game booting; nothing in this architecture is faster
than the game starting. That is why the rule is *render to find a defect, launch
to prove the fix* — an offline render of the same asset costs 4.1 s
(`docs/FAST-LOOP.md`).

## Why the city is rebuilt instead of shipped

The stored save is 34 MB of empty terrain with one dead-end road, power pylons, a
rail depot, and **no rail loop and no station**. A train prefab could be placed in
it but never sit on track, which is not enough to prove a vehicle port.

Two ways to fix that:

1. Hand-build the city once in game, save it, commit the bigger `.cok`.
2. Emit the geometry from a script on load.

**Chosen: (2)**, because (1) is a binary blob nobody can review and it costs a
new asset GUID — `GameManager.Save` mints a fresh `.cok` and rewrites the inner
`.cid` members, so `-startGame=c51c…a1` in `AGENTS.md` would stop pointing at the
city. (2) keeps the package byte-identical to the store and makes the recipe
readable source.

## The mechanism

`tools/testcity/mod/` is a CS2 mod (`Cs1crpTestCity`; check `cs2_env`, then
build and verify deployment with `cs2_build`). On load it emits 12 permanent rail courses and one
terminus station, then reads the result back out of the world.

It works with no tool active because the net-generation phases are **ungated**:

- `Game.Common/SystemOrder.cs:60` — `UpdateAt<ModificationSystem>(MainLoop)`
  (the root that pumps everything below)
- `:97` — `UpdateAt<GenerateNodesSystem>(Modification1)`
- `:112` — `UpdateAt<GenerateEdgesSystem>(Modification2)`
- `:152` — `UpdateAt<Game.Net.GeometrySystem>(Modification4)`
- `:157` — `UpdateAt<LaneSystem>(Modification4)`

and the load-bearing line is `Game.Tools/GenerateEdgesSystem.cs:1756`:

```csharp
if (!flag) { m_CommandBuffer.AddComponent(jobIndex, oldEntity, temp); }
```

with `flag = (definitionData.m_Flags & CreationFlags.Permanent) != 0` at `:1310`.
A **permanent** course produces a real `Edge` with no `Temp` component, so it
never waits for `ApplyNetSystem` — which *is* tool-gated (`ApplyTool` runs only
when `m_ToolSystem.applyMode == ApplyMode.Apply`, `Game.Tools/ToolOutputSystem.cs:22`;
`ApplyNetSystem` requires a `Temp` query, `ApplyNetSystem.cs:912`).

The field values are copied from `Game.Simulation/BuildingConstructionSystem.cs:443-492`
(`CreateSubNet`), which builds net geometry from scratch outside any tool.

Lanes then appear on their own: `GeometrySystem` and `LaneSystem` run ungated, and
a freshly created edge is `Updated`, so it is in `LaneSystem`'s owner query
(`LaneSystem.cs:9288`); `LaneSystem.cs:4810-4812` writes `TrackLane` when the lane
prefab carries `LaneFlags.Track`.

**Node merging is what closes the loop.** `NodeKey` compares endpoint positions
with `m_Position.Equals(other.m_Position)` when both originals are `Null`
(`GenerateNodesSystem.cs:161-181`), so two edges sharing the exact same `float3`
become one node. The 12th edge ends on the *same* array element the first one
started from — same bits, no arithmetic — so the ring closes into 12 nodes rather
than 13.

## The gate: the mod fails closed

`tools/testcity.py boot` and `rail` write `Mods/Cs1crpTestCity/arm`; the mod
refuses to emit anything without it and deletes it on first use. The arm expires
after 15 minutes so a boot that died cannot license an edit hours later.

This is not belt-and-braces; it is the only cheap gate available. `CS1CRP Test
City` was retargeted from an empty save and **that save has no city name**: the
string occurs **0 times** in the 34 MB `SaveGameData` member (only the *metadata*
was retargeted), and `CityConfigurationSystem.cityName` reads back `""` in game —
confirmed live, logged every second. A guard that cannot identify the safe city
must refuse by default, so it does.

### Four checks, not one (`tools/testcity/mod/CityGate.cs`)

A fresh arm file is evidence about a *launch*, not about a *world*. The case that
breaks it is the one this project keeps hitting: the launch does not reach the
pinned save, so the file is still inside its 15 minutes and every system that
trusts it alone edits somebody else's 40 MB save. `PinnedCity.ArmAllows` therefore
requires all of:

1. the file **exists**, and
2. its **content** is the pinned `SaveGameMetadata` GUID (`c51c…a1`) — an empty
   leftover from an older revision, or a hand-written file with the right name,
   is not an arm, and
3. its timestamp is neither **older than 15 minutes** nor **dated in the future**
   (a future stamp is not "very fresh": negative age satisfies `age <= lifetime`
   forever), and
4. the world really has that save loaded: `LoadGameSystem.context.instigatorGuid`
   normalised to lowercase hex equals the pinned GUID. That is the provider's own
   answer — `GameManager.cs:1159` builds the context from the asset the session
   was started from, and `MapPanelSystem.cs:584` reads the same field.

Point 4 is why the arm alone was not enough. Note that the gate **cannot** test
`context.purpose == Purpose.LoadGame`: `SerializerSystem.cs:139-152` rewrites
`Purpose.LoadGame => Purpose.NewGame` (and `LoadMap => NewMap`) during
`Deserialize` and publishes that context at `:154`, so on a save without
`FormatTags` a perfectly good load reads `NewGame` afterwards. A gate that refused
that would refuse the test city on alternate boots. Identity rests on the GUID;
the purpose check only rules out `LoadMap`/`SaveGame`/`Cleanup`.

`tools/testcity.py guard [--role capture|consist|state]` answers the same question
from *outside* the game before a verb runs, with exit code 2 on refusal. It judges
the arm by the same four rules (content included) and additionally requires
`phase == in-city`, `last_load.purpose == LoadGame` **and** a parseable pinned
asset identity — the tool reads the log line at `GameManager.cs:1097`, which
records the purpose `Load` was *called* with, so here the strict test is correct.
Unknown is a refusal, not a warning.

### Popups: the reason an unattended run can tick

A blocking popup pauses the simulation, and `GameSimulation` only runs while
unpaused (`SimulationSystem.cs:213-290`), so a run that hits `MILESTONE 1
UNLOCKED` sits at `frame=1` and every screenshot is a confident picture of the
wrong thing. `SuppressBlockingPopupsSystem` clears the one flag all three blocking
popups read — `SharedSettings.instance.userInterface.blockingPopupsEnabled` — and
is registered in **`MainLoop`**, not `GameSimulation`, for exactly that reason. It
puts the operator's value back when the session starts quitting, because
`GameManager.TerminateGame` saves the settings file at `GameManager.cs:832-835`
*before* it disposes the mod manager at `:839`: an `OnDestroy`-only restore would
persist `false` and silently turn the operator's popups off. Nothing here unlocks
progression; `MilestoneSystem.UnlockAllMilestones()` was tried first and is worse
(achieving a milestone queues a signature-building popup, so it swaps one pause
for another).

## Live read-back (what "it worked" means here)

```
railEdges        6 -> 18      (12 emitted; 6 were already there from the depot)
railNodes        5 -> 17      (12 distinct corners: the ring closed, no hairpin gap)
trackLanes     211 -> 235     (Geometry/LaneSystem really derived lanes)
trainTrackLanes 109 -> 133
stations         0 -> 1
```

Read from the ECS world by the mod itself (`TestCityBuilderSystem.ReadBack`), not
parsed out of the request. `railEdges` counting 12 more is only possible if
`GenerateEdgesSystem` really ran; `trackLanes` is only possible if the lane phases
really ran.

## The moving GO test

The launch builds the loop. Wait for the counts above before issuing
`python tools/testcity.py consist --timeout 42`. The client removes the old
result, sends a request and writes the dedicated `consist.arm`. It waits for
a fresh **final** report. The mod's intermediate checkpoints are diagnostics,
not completed samples. A timed-out or rejected run is nonzero. Do not use
`--no-wait` as an acceptance check.

`ConsistSystem.cs` calls the stock `TransportVehicleSelectData.CreateVehicle`.
A marker identifies the actual new controller after command-buffer playback;
there is no “first train” fallback. The station serves as home. The initial
layout is spaced around the ring once, at creation; the code targets a track
node three corners ahead and leaves the actual movement to the game. An
existing marked layout is a refusal, not permission to delete other trains.

After 120 settling ticks the system samples the controller four times,
180 simulation ticks apart. `tools/consist_verdict.py` checks schema 3,
identity including versions, prefab and layout order, lane, target, speed,
odometer, plausible displacement and final spacing. A parked vanilla train,
an old schema or a partial sample set cannot pass. Two [recorded runs and
screenshots](results/README.md) show 40.6 m and 42.24 m of movement over
540 ticks each. Re-evaluate them without a game with
`python -m pytest tests/test_consist_verdict.py -q`.

## What this city cannot do

- **No real network.** One 60 m ring on flat terrain. Fine for "does the vehicle
  sit on track and does the model look right". Not fine for junction pathing,
  gradients, or a station's own platform subnet meshing with a larger graph —
  build the shape a routing question needs.
- **No traffic, no population.** Population 0, so no demand, no citizens, no
  cars, no economy worth reading. Anything about behaviour under load is out of
  scope; the 1,000,000 starting money is there only so placement is not blocked.
- **No scheduled service.** `Game.Tools/GenerateRoutesSystem.cs:113` emits a
  temporary route. The controlled test does not dispatch from a depot, create
  a line or board passengers. It also says nothing about the T1 or buses.

## Operations

```bash
python tools/gamelock.py take --lane check --why "pinned fixture"
python tools/testcity.py status              # refuse an existing unknown session
# Only for initial setup, with the game stopped: python tools/testcity.py install
python tools/testcity.py boot --wait --state-capture  # omit last switch for no PNG mod
python tools/testcity.py status              # require Game/LoadGame + exact asset
# Confirm builder readback. 'rail' is an explicit build request, not a status check.
python tools/testcity.py shot --prefab GOMP36PH --out out/shot/x.png
python tools/testcity.py consist --timeout 42
# After closing the test session without saving:
python tools/gamelock.py drop --lane check
```

Use the same long-lived shell, or specify its PID with `take --owner-pid`.
A refusal means stop, not continue with the next line. Check `cs2_game_status`
for a ready world and `cs2_verify_mod` after a build, plus the builder's actual
counts. Rebuild only with the game stopped: Windows can hold the deployed
DLLs open. See the [PNG driver](../experiments/state-capture/README.md)
for batching several vehicles in a single opted-in session.

The store lives in `tools/testcity/store/CS1CRP Test City.cok` and is copied into
`Saves/` by `install`, so the game can never rotate the original. `autoSave` is
forced `false`.

`python tools/testcity.py guard [--role capture|consist|state]` answers "may I
mutate the loaded city" without doing anything, prints the report as JSON, and
exits 2 on a refusal. It is the cheapest way to diagnose "the mod did nothing":
the report separates *not in a city*, *in a city that was not reached by a save
load*, *wrong save*, *unknown identity*, *not armed* and *another lane's session*,
and refusing to tell the difference is how a lane re-writes a correct arm file.
After a successful build of the loop, “not armed” for capture is expected.
`shot` checks the city and requires the lease, not a second builder arm.
`boot` refuses to clobber `runOnce.txt`. Verify global autosave is also off
before launch, never save, and check the installed package against the store
after shutdown (34,468,838 B, SHA-256
`c17dc3c8830ce55a4e37537d3dc15721e636b47329c8647acf4a4c3dab03afb9`).

## Testing this tool without the game

The whole cycle above is offline-testable, and that is the point: the tool's
failure modes are file formats and log parsing, not engine behaviour. Every test
runs against a throwaway user-data tree, so it cannot see the operator's saves,
their settings, or whichever lane happens to be driving the game:

```bash
CSII_INSTALLATIONPATH=/nonexistent-cs2 \
CSII_USERDATAPATH="$(mktemp -d)" \
CS2_BRIDGE_BASE=http://127.0.0.1:9 \
  python -m pytest tests/test_testcity.py tests/test_testcity_session.py \
                   tests/test_testcity_guard.py tests/test_citygate.py \
                   tests/test_testcity_doc.py tests/test_gamelock.py \
                   tests/test_popup_suppression.py -q
```

`CSII_INSTALLATIONPATH` points nowhere so an install check cannot pass by finding
a real game; `CS2_BRIDGE_BASE` names a port nothing listens on, so a bridge call
fails fast instead of reaching a live one; and the `ud` fixture re-points
`CSII_USERDATAPATH` **and** `CS1CRP_GAMELOCK_DIR` at the temp dir. That second
override is load-bearing and cost a debugging session: the lock is shared per
installation, so a test without it reads the real lock and fails with "held by
lane 'asset-proof'" while stubbing everything else.

The cases that matter, all temp-dir: a log whose *newest* load marker is
malformed (phase `unknown`, not "in city"); a load of a *different* save (identity
`False`); a city reached with no parseable asset string (identity `None`, which is
a refusal, not a warning); a save reached by a map autoload rather than a save
load (`purpose != LoadGame`); an arm file with the right name and the wrong
content; an arm dated in the future; and two checkouts contending for one lock
(two `LOCKDIR`s are one lock only if they are the same directory — the test
asserts one winner, and that a dead holder is taken over immediately rather than
after a 45-minute lease).

The C# has no such test: nothing here compiles or launches the mod. `CityGate`
and the popup suppressor are pinned at *source* level (`tests/test_citygate.py`,
`tests/test_popup_suppression.py`), which cannot prove they run — only that the
fields, phases and ordering that were measured wrong once have not come back.
