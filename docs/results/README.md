# Vehicle acceptance — CS2 1.7.0f1, 2026-12-14

**Five ports, six new vehicle prefabs.** The T1 has a separate car. We used
the local workshop packages for app 255710, not the names of the enclosing
folders to infer which bus was inside. These are local imports, not published
packages. Capacity is per vehicle.

| Workshop / request | ProjectFiles folder and cold readback | CS2 template | Seats | LOD0 / LOD1 triangles |
|---|---|---|---:|---:|
| 1099852581 Toronto T1 | [TTCT1SubwayCar](../../ports/TTCT1SubwayCar.verify.json) | SubwayCar01 | 66 | 2653 / 1379 |
| 1099852581 Toronto T1 | [TTCT1Subway](../../ports/TTCT1Subway.verify.json) | SubwayEngine01 | 66 | 2653 / 1379 |
| 731693029 mci d4 go | [GOEnviro500](../../ports/GOEnviro500.verify.json) (double-decker) | Bus03 | 110 | 580 / 580 |
| 731693229 ddgo | [GOMCID4505](../../ports/GOMCID4505.verify.json) (single deck) | Bus03 | 50 | 1534 / 918 |
| 2559042677 Nova | [TTCNovaLFS](../../ports/TTCNovaLFS.verify.json) | Bus03 | 120 | 4576 / 2745 |
| 2520548131 Orion | [TTCOrionVII](../../ports/TTCOrionVII.verify.json) | Bus03 | 40 | 3375 / 1957 |

**Cold readback, PID 8864.** All six had zero errors and zero warnings in
`vehicle_state.py verify --live --strict`. File and ECS checks are separate:
each mesh has its own named bone roles, and each root produced 20 m/s from
72 km/h, `TransportLine`, and the capacity above. The four fuel buses are
not evacuation vehicles. The electric T1 front has five one-count entries
for the same car, Reversed/Default/Reversed/Default/Reversed, no extra
reversed engine. The six-car capacity is 396. Entity indices in these
reports are local to this boot. See [repeatable steps](../../WORKFLOWS.md)
and [template and replay rules](../VEHICLE-STATE.md).

## Pictures, including what they cannot say

* Native in-game contact sheets: [T1 car and front](cold-port-review-0.png),
  [Orion and D4505](cold-port-review-2.png), [Nova and Enviro](cold-port-review-4.png).
  Each subject appears twice; the small captions identify run and side.
* [Authored LOD1](vehicle-lod1.jpg): both sides and ends, Blender, not an
  inferred game LOD. [Regression tests](../../tests/test_vehicle_wave.py)
  pin the reviewed corner positions, UVs and normals, not FBX timestamps.
* [GO train: eight native crops](../../tests/fixtures/go-cold-flanks.png) and
  [orientation controls](../LOGO-ACCEPTANCE.md). Re-importing the three car
  variants fixed their deployed UVs. Six car/LOD pairs changed in the
  deployed-byte renderer; none of the three engine LODs changed. The engine
  retained the 900-index LOD2. The bike coach was checked separately.

**Limitations.** The Nova's 18.6 m body, including its bellows, is rigid;
there is no working bus articulation. Its uniform gloss (115) is intentional.
The Enviro has the same triangle count in both meshes, not a cost reduction.
The Orion has an inherited grille overlapping its left rear wheel in an
orthogonal view. Some lamps share one decorative mapping; independent
indicators and headlight timing were not tested. The legacy GO LOD bounds
warnings and six unused vertices per car LOD1 are still reported. No claim
about passenger service, T1 coupling gaps, road handling, night, doors,
crowds or which numerical LOD the running game selected.

## What “complete” means for the PNG test

The plan is a **nonempty list of exact vehicles × two fixed parked views**.
A valid run has the same ordered IDs as its plan, not just two output files.
Yaw offsets −90° and +90°, pitch 12°, FOV 10°, clear 14:30 thumbnail lighting,
EV14, stock single-LOD path. The bridge places one model above the trees at
(158, 600, 204); the capture mod renders depth with and without that exact
entity. It is not a shot of a train standing on the rails.

[Receipt index](parked.json) records both the positive and the failed request
for every placement, with the PID, entity/version, SHA-256s and mask counts.
The three batches were run in two boots; do not count the earlier D4505 as
another port.

| Archive | Required subjects | Result |
|---|---|---|
| `cold512` | one coach | 2,006 ms; 7,500 foreground pixels per side; independent silhouette comparison, exit 0 |
| `cold-detail` | engine, coach, cab, bike coach and pre-LOD-update D4505 | 3,255–3,381 ms per pair; exit 2 |
| `cold-ports` | final six prefabs above | 3,170–3,523 ms per pair; 49.2 s total including guards, placement, controls, verification and cleanup; exit 2 |

All **24 colour PNGs and 24 masks** were decoded again from the local archive.
Both actual HDRP grids had to be 2048² per detail view. Every placement also
requested its own index with version +10,000: 12 stale refusals, **zero PNGs**,
then confirmed removal by exact identity. Verifying disposable copies of the
T1 car receipt rejected a missing view, duplicate view, 512 grid, wrong
prefab, changed entity, night light and changed digest. A real tree-obscured
coach also failed isolation; its mask is a negative fixture, not a baseline.

**Exit 2 means a human still has to look.** The reviewer checked both sides
of the final vehicles. The verifier certifies coherent fresh pixels, not
livery correctness. Only the independent 512 coach silhouette has an
automatic positive reference. See [capture setup and negative tests](../../experiments/state-capture/README.md).
The local root is `out/asset-lab/20261214-171511/`; append the batch name
and `positive` path from the index. Retain file modification times when copying.
For example, with the game stopped:

```bash
python experiments/state-capture/capture.py verify out/asset-lab/20261214-171511/cold-ports/01/positive/4721741f59394072bb5814efe22149ea
# Expected: review-required, exit 2; not a failed capture (1) or a livery pass.
# Full offline audit against parked.json; requires all three local batches.
python experiments/state-capture/audit_acceptance.py -v
# Synthetic controls and tracked fixtures work without that archive:
python experiments/state-capture/test_capture.py -q
python experiments/state-capture/test_parked.py -q
python -m pytest tests/test_vehicle_wave.py tests/test_consist_verdict.py -q
```

## Actual movement, independently of the parked test

The [first](../../tests/fixtures/go-motion-4.json) and
[second](../../tests/fixtures/go-motion-5.json) accepted runs used different
controllers. Both had a GOMP36PH, six coaches and one cab, on the temporary
test loop. The checker recomputes straight-line displacement from the sampled
positions: **40.600 m and 42.243 m in nine simulation seconds**. Run 5
sampled controller 272563:3 on four different lanes at ticks 17289353,
17289533, 17289713 and 17289893. Speed rose from 1.232 to 7.807 m/s;
odometer 0.678 → 42.398 m. All eight final members occupied track with
adjacent centres 21.28–24.18 m apart. The unrounded engine report differs
from the rounded-coordinate calculation by 1 mm.

[Earlier frame](motion5-6-sm.jpg) · [Later frame](motion5-12-sm.jpg).
These are reduced game-view screenshots, including UI; timing and identity
come from the simulation samples, not the screenshots. This is a controlled
AI run targeting a track node, **not dispatch on a line**. See
[the mechanism and guard](../TEST-CITY.md) and [failure cases](../../tests/test_consist_verdict.py).

## Why the runtime test uses a GPU

Two WindowsPlayer launches, normal playset (PID 7940) and
`--disableModding` (PID 23948), both used `-batchmode -nographics`.
Both stopped before loading the fixture. In each `SceneFlow.log` line 83
(17:17:17.215 and 17:20:55.715), the same fatal error preceded autoload:

```text
Attempting to create a graphics buffer that requires compute shader support, but compute shaders are not supported on this platform. Target: Structured
  at Game.Rendering.BatchMeshSystem.ResizeShapeBuffer ()
  at Game.Rendering.BatchMeshSystem.OnCreate ()
```

See the local `null/` and `null-stock/` trial JSON and fatal evidence, and
[the installed-code call chain](../../experiments/headless-audit/README.md).
This rules out that **unmodified null-device bootstrap on this build**.
GPU batch mode reached D3D11 but the current playset hit Move It/QKeyboard;
disabling the PDX SDK hit a different editor UI failure. Neither proves all
windowless GPU configurations impossible. Normal unattended GPU mode works.
The [FBX probe](../../experiments/headless-audit/README.md), [saved geometry
renderer](../../experiments/deployed-visual/FAMILY.md) and [file checks](../FAST-LOOP.md)
require no running city. The [menu scenarios](../SCENARIO-HARNESS.md) did
run in a real client and both logged success; the separate tool timeout is
documented there. None of these substitutes for the two runtime tests above.
