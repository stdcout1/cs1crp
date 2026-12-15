# GO family logo: acceptance and recovery

**Cold load verified, CS2 1.7.0f1.** The locomotive was already correct. The
three deployed car variants still had the older UVs. The original 28 engine
files were restored byte for byte after the three car imports, rather than
re-importing the locomotive. The cold-load check covers static appearances and
the engine's prefab wiring. It does not infer train motion from static views.

## 1. The 30-second version

```bash
# from the repository root
python tools/iterate.py ProjectFiles/GOMP36PHCoach --no-render --json
```

Expect `"ok": true` and an `emblem` block reading `unflipped` on both flanks.
That single command now answers the question this lane exists for, in ~0.1 s,
without Blender and without a launch.

## 2. The false pass, proven closed

Before the local gate, flipping only the logo rectangle of `GOMP36PH_BaseColor.png`
left `iterate.py --baseline ref --require-deployed` at exit 0, because two
glyphs are 0.68 % of a flank render and the whole-frame mean moved 0.418 against
a 0.5 threshold.

```bash
python -m pytest tests/test_offline_loop.py::TestEmblemGate -q
```

The gate is stage 1c in `tools/iterate.py`, between `prefabcheck` and the render.
It renders only the logo faces, cuts the mask to the emblem, and asks which glyph
is on which side. Measured on the real asset, each of the three coaches:

    untouched  ok=True   structural unflipped  +0.441  disagree=False
    flipped    ok=False  structural reflected  -0.693  disagree=True

The flipped case asserts `box == (228, 1010, 698, 861)` — your exact rectangle —
so the regression cannot silently drift to a different region. With the gate,
that engine flip scored −0.687 on both sides and exited 1. The release check
also fails if a required reader throws or a structural verdict is uncertain.

**The honest limit.** The `structural` arm needs the emblem to be the only thing
in the mask. On a full 640x360 screenshot the emblem fragments into livery
pieces and all four control frames return `uncertain`, so the gate runs on the
*asset's atlas fed through the mesh's UVs*, not on a screenshot. Screenshots
remain the proof of the in-game result, but they are not the decision surface.

## 3. Attribution before re-import: stale deployment, correct source

This is the claim to check if you check only one.

```bash
python tools/logo_mirror.py --assets ProjectFiles/GOMP36PHCoach   # +0.441 unflipped
python -m pytest tests/test_logo_mirror.py::TestAtlasFlipRegression -q
```

| evidence | engine | coach |
|---|---|---|
| source FBX logo-face handedness, current | `+1.0` | `+1.0` |
| same, pre-repair `aecebc3` | `-1.0` | `-1.0` |
| deployed BaseColor mtime | 09:32:19, **after** repair `372164a` (07:07:21) | 19:54:58 the day **before** |

`372164a` changed 12 corners per member, `u` only (`max |dv| = 0`), on both. The
engine was re-imported afterwards; the coaches were not. Feeding the pre-repair
FBX to the same classifier reproduces your observation exactly — `reflected
-0.696`, and crucially `template reflected` with `disagree False`, which is what
distinguishes "the UVs are mirrored" from "only the atlas is mirrored" (the
latter is the `disagree True` case the gate fails on).

**So: do not undo the engine's UV repair.** The engine is right; the coaches are
what needed re-importing. No second UV flip was needed.

## 4. The deployment plan (review before any live action)

Read-only against the real `ImportedData` — you can run all four now:

```bash
python tools/logo_deploy.py plan --name GOMP36PHCoach
python tools/logo_deploy.py plan --name GOMP36PHCab
python tools/logo_deploy.py plan --name GOMP36PHBikeCoach
python tools/logo_deploy.py plan --name GOMP36PH
```

Verified output: the coaches each resolve to exactly one seed directory
(`gomp36ph_coach` / `gomp36ph_cab` / `gomp36ph_bikecoach`, 22 files each) and
name the other three members as `untouched`. The engine resolved to 21 moves / 28 files
(its flat directory plus loose Geometry/Texture/Surface and their `.cid`
sidecars), `seed: None`, and does not touch a single coach.

`plan` writes nothing. Only `backup` and `restore` move files, and both require
`--yes` and proof that the game is stopped. `import` only writes a request.

The safety rules you asked for, each with its test:

- **exact-name ownership** — `GOMP36PH` prefixes all three coaches, so
  `resolve_owner` raises rather than moving a directory holding a file it cannot
  prove is its own. `TestExactNameOwnership`.
- **journal before the first move** — `backup` writes root/seed/assetFolder and
  each move before making it, so `restore` can finish a killed run.
  `test_backup_records_the_seed_before_moving`.
- **seed read back, never derived** — `import_request()` reads it from the
  journal. This was a real bug: calling `plan()` again after `backup` found no
  seed and passed `seed: None`, forking a coach while the engine's `m_Carriages`
  still pointed at the old CIDs. `TestImportRequest`.
- **no clobbered journal** — `moving`/`backed-up`/foreign/unreadable are refused.
  `TestJournalIsNotClobbered`.
- **restore proves what it writes** — backup under `backup_root()`, nothing into
  the scanned tree, every entry owned by exact name. `TestRestoreProvesWhatItWrites`.
- **restore refuses an incomplete journal before it moves anything** — the file set
  is enumerated from the moves (a directory move carries its contents), and any
  file in the backup no move accounts for aborts with both roots untouched.
  `test_a_file_the_journal_does_not_list_refuses_the_whole_restore`,
  `test_a_mixed_backup_is_refused_by_the_content_check`,
  `test_a_backup_containing_a_link_is_refused`.
- **template per member** — `NA_TrainPassengerEngine01` vs
  `NA_TrainPassengerCar01`; `/prefab/set` cannot change a prefab's class, so a
  wrong-template import is only repairable by another import. `TestTemplatePerMember`.
- **no raw HTTP** — there is no bridge-posting flag. The mutating verbs refuse to
  run while the game is up, and the moment it is up the devkit tool owns the
  import. `TestNoRawHttpPath`.

## 5. The live sequence (only for a stale deployment)

The cycle crosses both process states, and they are not interchangeable:

| step | game must be |
|---|---|
| `backup` | **stopped** — the journal must describe a tree nothing else writes |
| `import` (emit request) | either — one JSON file beside the journal |
| `cs2_asset_import` | **running** — the importer is in-process |
| `restore` | **stopped** — it writes into the live deployment |

Take the installation-wide lock first. Archive the member and mesh prefab
readbacks from the pinned world. Stop the game. If handling all three coaches,
back up the engine too: don't boot with its references dangling. Emit each car
request with its recorded seed, then boot only the pinned test save. Import
one at a time. Inspect the replay plans and apply the name-keyed writes with
`save: true` to the **imported prefabs**, never the city or template. Check the
values again. Stop before restoring the engine. Never roll back the corrected
coaches as part of that engine restore. Example commands for one member:

```bash
python tools/logo_deploy.py backup  --name GOMP36PHCoach --yes   # fails closed if the game is up
python tools/logo_deploy.py import  --name GOMP36PHCoach         # emits the request payload
#   -> start the game, hand <NAME>-import-request.json to cs2_asset_import
python tools/logo_replay.py diff --recorded <before-dir> --fresh <after-dir> --name GOMP36PHCoach
python tools/prefabcheck.py GOMP36PHCoach                        # what the game actually loaded
```

The request payload is generated while the game can be in any state, because it
is a file write the game never reads. Only the import itself needs the game.

Then read the replay plan for what the import reset:

```bash
python tools/logo_replay.py plan --archive <before-dir> --name GOMP36PHCoach
```

Verified against your `before-members/` archive, it emits 4 LOD1 repairs by
exact bone name (`_BogieFront`/`_BogieRear` → `TrainBogie`,
`_WalkwayFront`/`_WalkwayRear` → `VehicleConnection`), leaves
`GOMP36PHCoach_RootBone` alone with a note, and never emits `m_Carriages`
(announcing `does not carry m_Carriages` for a car). It will not borrow a role
from another member.

**Rollback, mid-run:** `python tools/logo_deploy.py restore --name <NAME> --yes`
reconciles from the journal idempotently, moves rather than deletes, and preserves
whatever the game wrote in `<NAME>-<stamp>-superseded/`.

## 6. Cold-load evidence

On the pinned test save, PID 24696, the 94 deployed files still matched the
post-repair snapshot. The ECS carriage entries resolved to **6 × coach 22704
and 1 × cab 22682** in that session, with no reversed engine and no bike coach
in that consist. The bike coach was checked separately. Each car's two meshes
read back two TrainBogie and two VehicleConnection roles. The locomotive kept
its 900-index LOD2. `ports/GOMP36PH.verify.json` records the engine read-back;
entity indices are not stable across launches.

[Native flank crops](../tests/fixtures/go-cold-flanks.png) from the opted-in
[parked batch](../experiments/state-capture/README.md), columns −90° and +90°,
top to bottom. Source coordinates are (left, top, width, height), not resized:

| subject | receipt run ID | minus90 | plus90 |
|---|---|---|---|
| engine | `5a3a5ad5a86346b58414b5a7b626ee50` | 1219,1012,122,32 | 689,1012,122,32 |
| coach | `71213aa2843549a39efc68831510c216` | 978,1017,90,28 | same |
| cab | `8f516e6d91ea4269a7b32f2a7cd15e3f` | 978,1017,90,28 | same |
| bike coach | `56615c30ae624295abfc29bff768e4dd` | 978,1017,90,28 | same |

The four positive pairs and corresponding stale-version failures are archived
locally in `out/asset-lab/20261214-171511/cold-detail/`. Both HDRP grids were
2048² in each view. The split G is on the left in **all eight**; the O on the
right. The structural classifier alone abstained on these small glyphs.
Against the reviewed engine template the eight correct orientations scored
0.947–0.969, at least 0.138 above reflection. Each horizontally reversed
crop was rejected (`tests/test_logo_mirror.py -k native_cold`). This tests a
fixed crop and reference, not general scene recognition. No numerical LOD
was asserted by the GPU capture. The separate deployed-byte renderer compared
both flanks of nine declared mesh states: all six car states changed, the
three locomotive states did not. No LOD2 was added to the cars.

## 7. Tests

Isolated offline, never the whole suite:

```bash
CSII_INSTALLATIONPATH="C:/nonexistent" CSII_USERDATAPATH="$(mktemp -d)" \
CS2_BRIDGE_BASE="http://127.0.0.1:9" \
python -m pytest tests/test_logo_mirror.py tests/test_logo_deploy.py \
  tests/test_logo_replay.py tests/test_offline_loop.py tests/test_prefabcheck.py -q
```

    205 passed in 28.41s          (working tree)
    188 passed, 17 skipped        (from a clean `git archive HEAD`)

Verify HEAD by archiving it, not by trusting the working tree: `4977ab3` once
left `iterate.py`'s emblem stage on top of an uncommitted `logo_mirror.py`, and
only the archive run showed it. Every process and HTTP check in the suite is
monkeypatched; no test touches a real `Cities2.exe`, bridge or user-data tree.
