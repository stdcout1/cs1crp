# Faster vehicle tests: findings from the five ports

Use the cheapest check that can *disprove* the claim. The source mesh,
imported bytes, live ECS data and rendered vehicle are different things. On
CS2 1.7.0f1 we found failures at all four stages. [Acceptance results](docs/results/README.md)
link to the images, measurements and limits; [WORKFLOWS.md](WORKFLOWS.md)
has the import order. Timings below are on the port workstation.

## Spend game time on engine questions

| Question | Check | Measured cost |
|---|---|---:|
| Will the folder import as intended? | `preflight.py`, rig names, loose points, `vehicle_state.py preflight` | 0.30–0.34 s for the D4505 folder alone |
| Does the actual FBX reader see the geometry? | [standalone Colossal probe](experiments/headless-audit/README.md), engine at three LODs | 199.5 ms median of five fresh processes |
| Does the current artwork match the approved views? | `iterate.py --baseline ref --require-deployed` for four GO family members and six new prefabs | 27.5 s total; 20/20 flanks, mean difference 0.000 |
| Is the lower mesh intact? | One Blender process per asset, both ends and sides at LOD1 | 2.56–2.79 s per asset; [24 views](docs/results/vehicle-lod1.jpg) |
| Is the deployment stale? | [Decode the actual saved geometry and BC7 textures](experiments/deployed-visual/FAMILY.md) | 2.32 s for 18 GO views from a local snapshot |
| What did CS2 really draw? | [Parked PNG driver](experiments/state-capture/README.md), six exact subjects, two views each, including stale controls and cleanup | 49.2 s total in one warm world; 3.17–3.52 s GPU capture per pair |
| Does the train move? | [Four samples of a marked consist](docs/TEST-CITY.md#the-moving-go-test), not a still image | 9 simulation seconds between first and last; 40.600 m and 42.243 m on two runs |

A cold test world costs about 95–126 s. Batching six subjects instead of
booting once per subject avoids five starts (estimated **475–630 s**, not
counting shutdowns). No launch is needed to rerun the file checks or decode
the snapshots. A null graphics device failed twice before the world loaded;
[the fatal call and scope of that result](docs/results/README.md#why-the-runtime-test-uses-a-gpu)
are documented. Use the pinned **CS1CRP Test City** only, with the shared
lease and no saving. Never use an operator city.

```bash
# Replace the name, not the directory with --all: GO_MP36PH is a negative fixture.
python tools/iterate.py ProjectFiles/GOMCID4505 --baseline ref --require-deployed
python tools/render.py ProjectFiles/GOMCID4505 --lod 1 --views right,left,nose,tail --res 960x540 --samples 4
python tools/vehicle_state.py verify --name GOMCID4505 --strict
python -m pytest tests/test_vehicle_wave.py tests/test_consist_verdict.py -q
```

Use `--require-deployed` for release, not for a new asset awaiting import.
Plain `verify` checks files only and preserves the cold receipt. For ECS
verification, repeat with `--live` in the pinned world after a cold reload.

## Findings and changes, by port

### toronto-t1 — Toronto T1, workshop 1099852581

**Register the root last.** The imported car initially had two 7.437 m
bogie offsets even though its rig was correct. Applying typed meshes
*before* the vehicle gave 8.9658 and 8.679501 m in the same world. We now
verify both axes and all five named trailer rows, including directions,
rather than accepting the row count. This avoids a diagnostic restart for
a stale derived value. Source-side tests cover 445 banner triangles and
check the wheels stayed dark: a full-atlas flip fixed the numbers but
raised wheel luminance from 69.9 to 134.1. LOD1 four-view passes took
2.578 s (car) and 2.792 s (front). [T1 notes](docs/optimize/t1.md).

### mci-d4-go — GO Enviro 500, workshop 731693029

**Test the graphic's axis, not just the mesh's handedness.** Both side
badges were reversed. Mirroring a whole panel would also relocate the doors.
The 1024² atlas has **five** horizontal corrections and **seven** rotated
end corrections; a single global flip cannot do both. Rebuild from the
original with [atlasfix_enviro500.py](tools/atlasfix_enviro500.py); the
coordinate-grid test proves which pixels move and which stay put. Binary
specular values also hid the rear badge: gloss is capped at 115. Both
580-triangle levels retain the same geometry. Four LOD1 views cost 2.651 s.
Check `TransportLine` explicitly, as for the D4505. The directory nickname
is misleading: this is the 110-seat double-decker.

### ddgo — GO MCI D4505, workshop 731693229

**Check eligibility, not just capacity.** This 50-seat coach inherited
`Evacuation` from `Bus03`. No screenshot exposes that. All four bus states
now set `PublicTransport.m_Purposes` and verify the resulting ECS mask.
**Batch views.** One 1280×720 view took 2.63 s, two took 2.81 s, so the
second cost 0.18 s rather than another startup. Bounds and valid bone counts
did not catch missing side panels in an early LOD1. The 918-triangle mesh
uses separate body/tyre weights (0.2/1, factor 12); four views cost 2.615 s.
[Measurements and conversion notes](docs/optimize/ddgo.md).

### novabus — TTC Nova LFS60, workshop 2559042677

**Count UV islands before choosing what to reflect.** Cached polygon data
picked 27 roof faces as end caps; two rebuilds fixed nothing. The cap
contains 16 rear islands. Reflecting individual letters preserved the wrong
order; reflecting the entire cap moved unrelated artwork. Compute normals
from transformed vertices and fix islands as units. The rotated rear LED
also needs its own vertical correction in [novatex.py](tools/novatex.py).
The old lower mesh lost the red stripe and added a centre tyre; four
views of the replacement cost 2.557 s. The 18.6 m body is **rigid**.
[Rejected fixes and timings](docs/optimize/novabus.md).

### orion — TTC Orion VII, workshop 2520548131

**Check the internal FBX name before import.** Job `eee8469b2f90`
created `Group_032 Mesh`; neither mesh exposed the expected bone editor.
`rig.mesh_name` now rejects this locally. With the exported names fixed,
both meshes have their saved roles. This prevents a bad import and the
subsequent stop, backup and reimport. A colour-coded atlas plus both end
views resolved three failed sign repairs. The final rear `54` uses a
rotated 18×34 px window, not the wide destination banner. Four LOD1 views
cost 2.697 s. The grille over the left rear wheel also appears in the
untextured original. [Source checks](docs/optimize/orion.md).

## Reuse the negative controls

* **Render LOD1 independently.** The source LODs were not reliable proxies.
  [vehicle_lod.py](tools/blender/vehicle_lod.py) derives a candidate from
  the reviewed rig, removes unused points and checks tyre radii, weights
  and bounds. Use a separate output directory. Ratios: T1 (both) 0.52,
  Orion 0.58, MCI 0.599, Nova 0.60. Enviro does not use this reduction.
  [Wave tests](tests/test_vehicle_wave.py) hash the reviewed indexed
  positions, UVs and normals rather than a timestamped FBX file, and reject
  a missing LOD, partial view list or stale output.
* **Measure emission numerically.** In the dumped `ACIMap.png` blue channel,
  exactly 128 occupied 99.57% (MCI), 99.43% (Enviro), 91.53% (Nova) and
  93.86% (Orion). Treating 128 as brightness lights the body. The shared
  converter has an opt-in subtraction; `emissive.mid_grey_plateau` warns
  about an uncorrected source. In the final emissive PNGs the fraction
  above 128 was respectively 0.158%, 0.169%, 0.229% and 0.188%. These are
  atlas measurements, not a night-lighting test.
* **Use small asymmetric targets.** A mirrored GO badge scored 0.418
  against a global threshold of 0.5: a false pass. [Local glyph checks](docs/LOGO-ACCEPTANCE.md)
  catch it. A readable high-resolution pair still needs a human; a matching
  silhouette is not a livery verdict. Missing, duplicated, stale or
  wrong-identity states must fail regardless of how good other views look.

**Shorten deliberately failing tests, not game deadlines.** The missing-frame
and fresh-lock tests originally consumed 30.09 s and 10.03 s. Passing short
test-only deadlines through the real timeout paths took 1.08 s and 0.31 s.
The automatic checks still require that the instance was not removed in a
different world and that the fresh lock was not broken.

**Devkit follow-up.** The [QA harness](docs/SCENARIO-HARNESS.md) originally
timed out at four minutes because only `TestScenarios.log` was read. After
[council review](docs/council/2026-12-14-vehicle-devkit.md), `cs2-devkit`
now checks both loggers. Replaying the two recorded scenarios succeeds with
the `Automation.log` marker and fails without it. This is a replay, not a
timing of a new launch. Use `expectedScenarios` to require both results.

For future ports, run `cs2_asset_validate_vehicle` on each exported body
before launching. This portable file check caught the original Orion
`Group_032` Model and accepted the ten reviewed folders, retaining the
legacy GO geometry warnings. It complements this project's stricter
state and image checks. The Pi skill is `/skill:cs2-vehicle-porting`.
This follow-up does not remove the requirement for council review before
further changes to `cs2-devkit`.
