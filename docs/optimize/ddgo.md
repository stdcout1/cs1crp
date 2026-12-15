# Lane: ddgo — MCI D4505 GO Bus

Asset: `GOMCID4505` (CS1 workshop 731693229, `mci-d4505-go`), a 45 ft highway coach.
CS2 archetype: `CarPrefab` cloned from `Bus03` (`docs/PORT-ARCHETYPES.md`).
These are measurements from development. The [final comparison](../../OPTIMIZE.md)
uses the revised LOD1, verified transport mask and final atlas. Shared tooling now
supports `subtract_neutral_emissive=True`; `preflight.py` warns on
`emissive.mid_grey_plateau`. The tests hash indexed geometry, not FBX timestamps.

## Measured, offline

| step | command | time |
|---|---|---|
| folder checks (55 rules, no render) | `python tools/preflight.py ProjectFiles/GOMCID4505` | **0.30–0.34 s** |
| rebuild the whole rig from the source dump | `blender -b --python tools/blender/rig_d4505.py -- ports/GOMCID4505.rig.json` | **2.17 s** |
| one 1280x720 flank render (EEVEE, 16 spp) | `python tools/render.py ... --views right` | **2.63 s** |
| two flank renders | `... --views right,front-quarter-right` | **2.81 s** |
| four views at 1920x1080 (what `iterate` runs) | `python tools/iterate.py ProjectFiles/GOMCID4505` | **3.52 s** render, **3.87 s** total |
| the asset's own tests | `python -m pytest tests/test_port_gomcid4505.py -q` | **1.2 s**, 37 passed / 3 skipped |

The marginal cost of a view is ~0.18 s (`2.63 -> 2.81`), and Blender's start-up is
~2.4 s of the 2.63 s single-view number. So batching views is nearly free and
launching Blender per view is not: `--views right,left,front-quarter-right,rear-quarter-left`
costs what one view plus a quarter does.

## Entries

### Rebuilding a rig re-dates the FBX for no reason
- **Cost now:** 2.17 s per rig rebuild, and the resulting `GOMCID4505.fbx` is never
  byte-identical to the previous one. Measured: two consecutive runs of
  `rig_d4505.py` against the same spec and the same source OBJ produced the same
  99,500 bytes but differed at byte offset 315 — inside the FBX `CreationTime`
  property (`Hour`/`Minute`/`Second`/`Millisecond`). Every derived number (vert
  count, tri count, per-bone vertex counts, bone transforms, bounds) was identical.
- **Cause:** the Blender FBX exporter stamps the current wall-clock time into the
  file header; nothing in `tools/blender/fbxrig.py` post-processes it.
- **Fix:** after `export_rigged()`, rewrite the seven header time integers to a
  fixed value (or strip the `CreationTime` node) so a rebuild that changes nothing
  is a no-op in git. Alternatively keep the FBX out of git and commit only
  `ports/<Name>.rig.json`, which already reproduces it — but then the folder cannot
  be imported without Blender, and `preflight`/`tests` read the FBX.
- **Saves:** a spurious diff of a 99 KB binary every time a
  lane touches the rig spec for an unrelated reason. More importantly it makes
  "did the rig change?" a `git diff --exit-code` question instead of an eyeball.
- **Owner:** shared tooling (`tools/blender/fbxrig.py`); the lane that owns it can
  add the header rewrite.

### A test that hardcodes the sign it is checking cannot catch a swapped side
- **Cost now:** one full pass through `tests/test_port_gomcid4505.py` (1.2 s) can
  pass while `_L` and `_R` are swapped, because the expectation table was written
  with the source's own labels (`TireFront_L -> x = -1.047`). The parity flag then
  moves the packaged `_L` to +1.047 m and the test reads that as correct.
- **Cause:** `TYRE_CENTRES_M` keyed by the *source* bone name, while
  `tools/blender/rig_d4505.py:213-227` deliberately re-derives the side suffix from
  the parity-corrected sign (`_side(x_final)`), because vanilla `Bus03` puts
  `TireFront_L` at x = -1.08. Two naming conventions, one table.
- **Fix (done here):** key the table by axle stem and derive the suffix from the
  parity, so the expectation follows the file rather than the dump. Pinned by
  `test_tyre_bones_sit_on_the_real_wheel_centres` and
  `test_rig_spec_reproduces_the_shipped_bones`.
- **Saves:** the failure mode itself. A swapped pair is silent in a render, silent
  in `preflight`, and silent in a straight line on the test city's ring — the only
  way to see it is a measurement of the bone against the wheel geometry.
- **Owner:** ddgo (applied to this lane's test).

### "Is this the right asset?" needs a source-side census, not a render
- **Cost now:** ~0. Disambiguation of the mesh to import was done by inspection:
  `manifest.json` lists `Cube_Instance` (1492 v / 1534 tri) and `Cube.001`
  (114 v / 98 tri), and the OBJ dump shows `Cube.001` is an axis-aligned box, not a
  decimation of the body. So the LOD1 is decimated from the body rather than
  imported, and `preflight`'s `lod1.missing` rule is satisfied by the decimation.
- **Cause:** no tool reports "which mesh in this package is the body" — every lane
  re-derives it from vertex counts and bounds.
- **Fix:** a `tools/recon_report.py` line per mesh: verts, tris, bounds, and
  bounding-box fill ratio (a box scores ~1.0), which separates a real body from a
  placeholder in one number.
- **Saves:** the judgement call, per package. Five lanes, five calls.
- **Owner:** shared tooling.

### A cloned bus is the right shape and the wrong purpose
- **Cost now:** not time — a bus that exists, drives, seats 50, and is never
  dispatched onto a bus line. Measured on the real import
  (`asset-lab/20261214-171511/GOMCID4505-post-apply/ecs.json`):
  `PublicTransportVehicleData.m_PurposeMask == "Evacuation"` on entity 272499.
- **Cause:** `Game.Prefabs/PublicTransport.cs:21` defaults `m_Purposes` to
  `TransportLine`, but the `Bus03` template **overrides** it to `Evacuation`, and an
  import inherits the override. `TransportVehicleSelectData.cs:391`, inside
  `case TransportType.Bus:`, then skips the prefab for every bus-line request:
  `if ((nativeArray20[num6].m_PurposeMask & publicTransportPurpose) == 0) continue;`
  `Evacuation` is a real purpose, not garbage — it makes the vehicle an emergency
  shelter bus (`EmergencyShelterAISystem.cs:389` requests exactly that mask). So the
  clone was a correctly configured evacuation bus, which is why nothing looked broken.
- **Fix (applied here):** `"PublicTransport.m_Purposes": "TransportLine"` in
  `ports/GOMCID4505.state.json`, because the state file is the replay a re-import is
  repaired from (`docs/PROJECT-MAP.md` §5) and this field would otherwise be reset
  to the template's value every time. `PublicTransportPurpose` is a flag enum
  (`TransportLine = 1, Evacuation = 2, PrisonerTransport = 4, Other = 8`,
  `Game.Prefabs/PublicTransportPurpose.cs:6-12`) so a combined mask is legal.
- **Saves:** a silent no-show that reproduces in every vehicle cloned from `Bus03`.
  The field is one string; the symptom is nothing at all.
- **Owner:** ddgo (applied); verified after a cold load in [the receipt](../../ports/GOMCID4505.verify.json).

### The import keeps 4 of the template's 5 components, and drops `EffectSource`
- **Cost now:** ~0 to know, but it changes what a lane is allowed to declare.
  Measured `vehicle.json` for the import lists PublicTransport, VehicleSideEffects,
  UIObject, ActivityLocation; vanilla `Bus03.prefab.json` lists those four **plus
  `EffectSource`** (`m_Effects`, `m_AnimationCurves`).
- **Cause:** not established — the import is observed, not explained, and
  `EffectSource` is the single component that does not survive.
- **Fix:** none available from the asset side. A lane declaring
  `EffectSource.m_Effects` would be writing a field on a component the import never
  creates, so the note in the state file says the silence is expected rather than a
  missing declaration.
- **Saves:** the next lane re-deriving it. The general lesson: a `.state.json`
  `fields` entry is only meaningful for a component the import actually produces;
  the component list has to be measured per asset, not assumed from the template.
- **Owner:** shared (import behaviour), recorded here.

## What is *not* claimed here

The mesh's wheel-island centroids are 0.10–0.12 m outboard of the CS1 tyre-table
x, and that is correct, not a defect: the table gives the axle (the axis the
shader spins the tyre about) and the island centroid includes the outboard rim
disc. Measured on the shipped FBX, each bone's x is the midplane of the vertices
it owns to 0.0 mm and every owned vertex is within `radius + eps` of the axle in
YZ — that, not the centroid, is the alignment claim.

### An emissive map copied from `_ACIMap` makes the whole vehicle glow
- **Cost now:** not time — a defect that ships. The `_ACIMap` I channel is a
  *response* map with a neutral midpoint, not an off/on mask: 99.57% of the
  `mci-d4505-go` atlas is exactly 128. CS2 reads emissive RGB as brightness, so
  copying it into `_Emissive.png` gives 0.502 over 99.9% of the surface. Measured
  surface-weighted mean: **0.5064**, with **25 of 1534** triangles carrying
  anything bright enough to be a lamp. The whole coach glows and the headlights
  are invisible inside it.
- **Cause:** `tools/tocs2.py:158 emissive_from_aci()` thresholds at 0.9 and
  returns the channel unchanged if anything exceeds it — to decide *whether* to
  write a map, not what the map should contain. That is the right question for
  "is there a lamp at all" and the wrong one for "what is the body's value".
  Compounding it: `tools/preflight.py` originally had no emissive rule, and
  neither `cs2_render.py` nor `render.py` samples the map, so the armour renders
  perfectly while the map is wrong. Three gates, all blind.
- **Fix (applied here):** subtract the modal baseline and rescale --
  `out = clip((I - 128) * 255 / 127, 0, 255)`. Surface-weighted mean falls to
  **0.0089**, the atlas is 99.82% black, and the 1440 surviving lamp pixels sit
  on the front headlamp faces at z = +5.04..+5.23 m and the rear clusters at
  z = −8.4 m. Verified against four vanilla CS2 emissive atlases
  (`.cache/Mods/pdx_mods/95823_16/atlases/main/LineBg*_Emissive.png`): 0.00–0.13%
  mid-grey, 12–52% pure black — a uniform 0.5 field is not a light.
- **Saves:** the defect itself, on every vehicle in this wave. `GO_Enviro_update`,
  `TTCNovaLFS60` and `TTCOrionVII` all show the same modal 128 and the same
  0.13–0.19% lit fraction, so any lane that ran `emissive_from_aci` has it too.
  The three lanes with no `_Emissive.png` at all (`GO_MP36_Classic_8-Car`,
  `TTCT1SubwayTrain`, and this lane before the fix) are correct by omission —
  which is why this was invisible until someone measured the map that *was* written.
- **Owner:** shared tooling (`tools/tocs2.py`; `tools/preflight.py` now checks for
  mostly mid-grey, but not yet for lit pixels outside every UV island).
  The tests in `tests/test_port_gomcid4505.py` also rejected the old map.
