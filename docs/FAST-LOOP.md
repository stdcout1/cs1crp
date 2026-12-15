# The fast loop: answering "does this look right" without a launch

Every visual question in this repo used to cost a game launch, a save load, a
spawn and a screenshot. This is the measured case for what replaces it, what
still needs the game, and which command to reach for.

For the five ports see [the acceptance report](results/README.md) and
[per-port measurements](../OPTIMIZE.md). The table below is the original
six-folder benchmark, not the current asset count. These measurements were
taken on this machine (Windows, Blender 5.3.1,
Python 3.11.9) with `min` of 3 runs unless stated. Reproduce with the commands
in each section.

## The numbers

| path | wall clock | what it answers | needs the game |
|---|---|---|---|
| `tools/preflight.py` | **0.30 s** (1 asset) / **0.84 s** (all 6) | name, LODs, rig, textures, UV orientation | no |
| `tools/preview.py` | **0.79 s** for 2 views @640x360 | silhouette, texture placement, livery orientation | no |
| `tools/render.py` | **3.56 s** for 2 views @640x360/8spp | the real material, PBR, both flanks | no |
| `tools/render.py` | **4.07 s** for 2 views @1920x1080/16spp | the same at shipped resolution | no |
| `tools/iterate.py` | **4.12 s** end to end at 1920x1080, **3.89 s** by default | preflight + render + diff, exit code is the verdict | no |
| `tools/testcity.py boot --wait` | **111.7 s** | a city to spawn into | **yes** |
| warm `tools/live_shot.py` | **0.53 s** (0.52 / 0.51 on repeats) | the prefab in the real engine, with the real importer | **yes** |

Every row above is a stopwatch reading from this machine.

The headline was expected to be "4.1 s offline versus 111.7 s to a booted city".
The measurement inverted it: **a warm live shot is 0.53 s, cheaper than the 4.07 s
offline render at the same resolution**, because the game is already up, the asset
is already imported and the camera is already near the subject. The 111.7 s is
paid once per session, not once per iteration.

**Pick the cheapest test that sees the edit.** A warm frame of an already
imported prefab is not evidence about new files. Preflight and diff the
source first. Request `render.py --lod 1 --views right,left,nose,tail` for
each lower mesh: a bounding box missed an entire side panel. The renderer
now refuses incomplete manifests, stale files and a substituted main FBX.
Use [the saved-mesh renderer](../experiments/deployed-visual/FAMILY.md) to
see deployed GO UVs without a game. For a release, use `--baseline ref
--require-deployed`; a skipped deployed check or an uncertain GO glyph
is not a pass. Name the target folders, not `--all` (see the retired case below).

Only then pay for one pinned GPU session. Batch imports serially and collect
[isolated game PNGs](../experiments/state-capture/README.md) in one launch
with `testcity.py boot --wait --state-capture` under the game lease.
For one already loaded subject, `live_shot.py` is a quick contextual view,
not a guaranteed isolated mask. A supervised six-subject batch, including
stale-entity controls and cleanup, took 49.2 s warm. A native pair alone took
3.17–3.52 s per subject. Run `testcity.py consist` separately for GO motion.

## Option 1 — the offline render path (recommended default)

`tools/render.py` drives Blender with a scripted orthographic camera and builds
the material the way the game does: `_BaseColor` RGB → Base Color (alpha →
Alpha), `_Normal` → NormalMap (TANGENT, the mesh's own UV layer), `_MaskMap`
R → Metallic, G → Coat Weight, `1 − A` → Roughness, `_ControlMask` read and
reported. Views are **nose-relative**, and the nose is *derived* from
`BogieFront`'s world position, not assumed — the armature carries a 0.01 scale
and a 90° X rotation, so bone-local numbers point the wrong way (`FRONT_BONE
GOMP36PH_BogieFront world_y -5.8 sign -1.0`).

```bash
python tools/render.py ProjectFiles/GOMP36PH --views right,left --res 1920x1080
```

### Is it faithful enough? The acceptance test

The defect that actually happened was a mirrored livery: the GO logo read "OG"
on one flank in game (`scratch/_cmp_game_mirror.png`). The offline path must
make that obvious.

It does, and the control is exact — flip only `_BaseColor.png` left-to-right and
nothing else, re-render, and the livery reads "OG":

```
out/render/needle/needle.png   ("GO" clean on top, "OG" flipped below, 1280x720, 4 s)
```

That is the whole argument for the render being good enough to replace most
launches: it reads the same four PNGs the importer reads, through the same UVs,
so a texture-space defect cannot hide from it.

What it does **not** prove: that the *importer* wired the textures to the right
slots, that the prefab's LOD chain is what the engine uses, or that the asset
stands on its wheels in a city. Those are engine facts and they need
`tools/live_shot.py` — but they are one launch at the end, not one launch per
edit.

## Option 2 — the middle path (asset editor / near-empty city)

Measured, and it does not pay for a per-iteration loop:

- The **asset editor** (`-startEditor`, `GameManager.cs:686`) skips the save
  load but still pays the full boot: prefabs, PDX SDK, mod manager, Unity
  prefabs. It removes the *city* from the 111.7 s, not the *game*.
- A **spawned prefab in the near-empty test city** is what `tools/live_shot.py`
  does, and it is the cheapest possible in-game answer: no manual placement, no
  clicking, one HTTP call per step. Its cost is dominated entirely by the boot
  that precedes it. The warm frame measurement is above.

So the middle path is not a middle path: **if the game is already up, a live
shot is a handful of HTTP calls; from cold we measured ~116 s.** The
[headless audit](../experiments/headless-audit/README.md) explains why
`-batchmode -nographics` failed before autoload on 1.7.0f1 with and without
mods. A windowless GPU session is a different question. That asymmetry is the
reason to render offline, and the reason to batch live checks instead of
interleaving them with edits.

## Option 3 — the automated in-game path, and what it can't do

The launched-game machinery was investigated properly rather than guessed at,
because the wiki (`docs/wiki/Launch_Parameters.md`) documents only
`--disableModding --disableCodeModding --developerMode --uiDeveloperMode
--burst-disable-compilation` and none of the automation flags.

- `-startGame=<hash>` — **proven here.** `GameManager.ParseOptions`
  (`samples/gamemanager.cs:381`, `.Add("startGame", …)` at `:442`) parses it, and
  `:474-482` reads `runOnce.txt`, concatenates its text into the command line,
  and deletes the file — so it survives exactly one launch. `testcity.py` uses
  this and it is how the 111.7 s number is achieved with zero clicks.
- `-startEditor` — same mechanism, `:686`; booted the editor unattended.
- `-automation=local` / `-categoryFilter=` — **not** in `ParseOptions`, because
  they are not GameManager's to parse. They are read by
  `Colossal.TestFramework.ServerSettings` via `GetCommandLineArgs`
  (`AutomationClientSystem.cs:255-276`, `.Add("automation=", …)` / `.Add("categoryFilter=", …)`).
  The framework itself is **real and always constructed**: `GameManager.cs:625`
  is `await TestScenarioSystem.Create(cmdLine)` — unconditional, no flag check,
  on every boot. `-automation=local` only picks the transport.
  `-automation=local` starts a DryDock server on `127.0.0.1:27070`; with nothing
  connected it logs "Testing without connectivity" and proceeds. An empty
  `-categoryFilter` leaves `m_CategoryFilter == Category.None` and **runs
  nothing**; `Default` = 1980 = Runtime|Nightly|Performance.
- The framework is live on this machine: `Logs/Automation.log` has
  `Starting Automation client system..`, and `Logs/TestScenarios.log` lists the
  **24** shipped scenarios — "PDX SDK Services", "Test JSON", "Start New Game
  and Save", "Test all maps", "Test AssetImporter Settings", "Test Editor",
  "Test Modding Toolchain", "Test AssetDatabase", … .

**None of the 24 shipped scenarios judges a ported vehicle — but a MOD can add
one, and this is the finding that changes the loop.** An earlier draft of this
section said the framework "does not exist in this build" and that writing a
scenario meant "writing an assembly against internals". Both are wrong:

- The framework is shipped, public, and in `Colossal.TestFramework.dll`
  (`TestScenarioSystem`, `TestScenario`, `TestDescriptorAttribute`,
  `Colossal.Assertions.Assert` — all `public`).
- `TestScenarioSystem.RegisterScenarios` collects **every**
  `ITestStep`-derived type in the process via
  `ReflectionUtils.GetAllTypesDerivedFrom<ITestStep>()`, which walks
  `AppDomain.CurrentDomain.GetAssemblies()` (`Colossal.Core.dll`
  `GetAllAssemblyTypes`).
- **CORRECTION (source-verified, and observed in a live run): a mod cannot rely on that scan.**
  `RegisterScenarios()` has exactly one call site — the `TestScenarioSystem`
  private constructor (`TestFramework.cs:1269` in the decompiled build) — and that
  constructor runs inside `Create` at `GameManager.cs:625`. Mod assemblies load
  much later, at `GameManager.cs:648`/`:661` (`ModManager.Initialize` →
  `InitializeMods` → `modInfo.Load` → `asset.LoadAssembly`). `ReflectionUtils`
  does subscribe to `AppDomain.AssemblyLoad` and clear its `s_TypeCache`, but
  **nothing re-runs `RegisterScenarios()`**, so the cleared cache is never
  re-read. A `[TestDescriptor]` on a mod type is therefore never discovered,
  however correct the attribute.
  - What *does* work: `TestScenarioSystem.instance` (`TestFramework.cs:1213`) and
    its **public** `scenarios` dictionary (`TestFramework.cs:1217`) are both
    reachable from `IMod.OnLoad`, which happens after `Create`. Register
    explicitly there. `AutomationClientSystem` takes
    `TestScenarioSystem.instance.scenarios.GetEnumerator()` at the
    `WaitingForFirstMainMenu → QueueingScenario` transition, which is after the
    first main menu plus a 5 s hang, so an `OnLoad` write is in the dictionary in
    time.
  - Status: the correction is read from the decompiled sources above, and it has
    since been **observed in a live game** — the parent ran the mod at commit
    `ecd91a7` on 2026-12-14: the framework logged its 24 vanilla scenarios at
    18:25:52.463 and our two registered at 18:26:35.020, 42.6 s later, both
    scenarios finished `Success` at 18:27:24.308 and 18:27:26.256, and
    `Automation.log` line 39 logged `Finished test scenarios.` at 18:27:26.295.
    `docs/SCENARIO-HARNESS.md` §7 records why the original `cs2_test` reported
    a timeout. The updated two-log reader passes this replay and rejects it
    when the queue-end marker is withheld.

So the scenario framework *is* the answer to "assert unattended", and
`tools/live_shot.py` is the answer to "show me a picture". They are complements,
not rivals: a scenario asserts on ECS/prefab state in-process (no HTTP, no
screenshot interpretation), a live shot proves the pixels.

### `tools/live_shot.py` — the smallest unattended loop that ends in a PNG

```bash
python tools/live_shot.py GOMP36PH --view three-quarter --out out/live/x.png
python tools/live_shot.py GOMP36PH --boot                 # cold, unattended
python tools/live_shot.py GOMP36PH --diff out/live/base.png   # judged delta
```

Timed per step, and it reads back rather than trusting the envelope:

- `/object/place` returns `ok:true` with `spawned:0` when the spawn silently
  failed, so the loop fails unless `spawned >= 1` — the failure mode that cost
  the most time historically — and it diffs `/object/list` around the call, because
  one place can create two instances while naming one entity.
- `/screenshot` writes the PNG at *end of frame*, so the loop polls for the file
  and rejects one whose mtime predates the request.
- `--diff` writes a difference image and exits **2** when the mean absolute
  difference exceeds `--max-diff`.

**It reports two different claims, and the difference is the point:** that a PNG
came out, and that the PNG shows *the object this run placed*. The second is proven
causally — remove the exact entity, re-shoot the same verified camera, diff — never
by a colour count, and never by `/camera focusPrefab`, which frames the first
instance of that prefab and not necessarily the one just placed. `claims` carries
both, and `claims.visual_acceptance` is always `false`: a static shot is permission
to look, not an acceptance.

A **skipped gate is not a passed gate**, and the exit code says so. `--allow-occluded`
(when a milestone modal is up) skips the overlay probe, so the run cannot claim the
frame is free of an occluding panel — it reports `verdict: "framed-occluded"`,
exits **5**, and sets `claims.overlay_checked: false` with the reason. It buys a
picture to look at, not a verdict: the flag exists for exactly the situation the
check was built to catch, so letting it also buy `pass` would make the check
optional in the one case it matters. A CI job that tests `rc == 0` is safe by
construction.

`docs/CAPTURE-CONTRACT.md` is the contract in full — exit codes, the report schema,
the subject bounds and how they were calibrated. The tests run against a stub bridge
that models a whole world (`tests/bridge_stub.py`), in seconds, so the client cannot
rot silently while the game is busy: `tests/test_live_shot.py`,
`tests/test_live_shot_scenarios.py` (two bridges, stale frames, unknown city,
zero-entity, no-subject), `tests/test_subject_gate_calibration.py` (the bounds
measured on real 4K frames) and `tests/test_capture_contract_doc.py`. What they
cannot cover — whether the real bridge spawns and whether pixels look right — needs
a live game.

## Option 4 — the number

| loop | wall clock |
|---|---|
| **before**: manual — launch, click through the menu, load a city, spawn, screenshot | 111.7 s boot + human clicks |
| booted-city path, unattended (`live_shot.py`, game already up) | **0.53 s**, including the overlay probe's second screenshot |
| cold unattended (`live_shot.py --boot`) | **~116 s** |
| `tools/render.py`, 2 flanks @1920x1080 | **4.07 s** |
| `tools/iterate.py` (preflight + render + diff) | **4.12 s** at 1920x1080; **3.89 s** since the committed reference made 640x360 the default |
| `tools/preflight.py` alone | **0.30 s** |

A file edit → verdict cycle is **4.1 s offline**, or **0.30 s** when the question
is a file-level one that preflight can answer, versus **111.7 s** to get a city
at all. Roughly **27× faster**, and 240× for the file-only questions.

But the in-game column is now the cheapest row in this table, not the most
expensive: **0.53 s warm**, an order of magnitude under the offline render it was
supposed to replace. The 111.7 s is the cost of *getting* a city, and it is paid
once if the session is kept alive. Treat a boot as a session-scoped resource, the
way this repo already treats the game lock.

## What a port cycle can be validated from files alone

`tools/preflight.py` — every check names a defect that was actually hit:

| tier | what it catches |
|---|---|
| name | `_` in the name (importer splits it, skips the folder, reports "0 root prefabs" with no error); non-ASCII |
| folder | a stray file not prefixed `<name>_` (the importer treats the folder as one asset) |
| mesh | missing main fbx; scale not cm-baked; mesh not grounded at y≈0; triangle budget; LOD2 10–500 tris |
| lod | LOD bounds differing from the **main** mesh (this found the shipped LOD1/LOD2 being 300.76 raw cm wide against the main mesh's 279.21 — the asset grows at the LOD switch, never caught because the old tests only compared LOD1 with LOD2) |
| rig | foreign bone prefix (CS2 reads bone roles by name); LOD bone-set mismatch; empty skin cluster |
| textures | missing slot; `settings.json` sharedAssets coverage per LOD; non-square/non-POT; **MaskMap B must be 0**; flat glossiness; normal B mean ≈255; ControlMask all-zero |
| uv | `uv.handedness` — livery UV orientation, **reported as INFO, not judged** (the withdrawn check) — see below. The livery defect itself is gated by `tests/test_uv_logo.py` off the exported FBX, and repaired by `tools/uvaudit.py` inside the rig stage |
| prefab | `prefabcheck.check` — stage 1b. Reads the **deployed** prefab: bone roles non-zero on every LOD, bogie signs, consist class vs `m_AddReversedEndCarriage`. A folder can be perfect while the game runs a rig with every bone untyped. Reported by default; fatal with `--require-deployed` |

`python tools/preflight.py --all --json` is the machine-readable form;
`python tools/iterate.py --all --no-render` is the one-line sweep (1.3 s for
6 assets, exit 1 if any folder is broken — right now `GO_MP36PH` fails, which is
correct: that folder is the old underscore-named copy).

The prefab stage is deliberately not fatal by default. `preflight` reads the
folder; `prefabcheck` reads what the game last loaded, and an asset under active
authoring is routinely a few edits ahead of that. Failing the render for it would
teach the reader to skip the stage — so it reports, and a release gate passes
`--require-deployed` to get the non-zero exit.

### The livery-mirror check: what was withdrawn, and what replaced it

Two different questions live here. Confusing them is what shipped an "OG".

**Withdrawn: uv handedness as a defect gate.** The tempting invariant — "a
two-sided livery needs opposite UV handedness per flank, so equal handedness means
one side is mirrored" — **is not enforced**, because on this asset family it
flagged `GOMP36PHCab` (which renders identically and correctly on both flanks, no
known defect) and it cleared `GOMP36PH`, the asset that actually showed the
mirrored "OG" in game. Two independent file-only formulations of it disagree with
each other here, and neither had a ground-truth pair — a known-good asset and a
known-mirrored copy of the same mesh — to calibrate against. So `uv.handedness`
stays an INFO measure with a message saying it is not a gate, and
`tests/test_offline_loop.py::TestUvHandednessMeasure` (including
`test_the_cab_is_not_flagged`) pins that so the wrong check cannot quietly return.

**Replacement: per-face handedness of the logo faces, plus a repair.**
`tools/uvaudit.py` asks the question the withdrawn check was trying to ask, but
per triangle and only on faces that sample a named rectangle:

    dp/du, dp/dv   the affine map from UV space to the surface (2x2 solve)
    handed = sign( (dp/du x dp/dv) . n )      n = the face's outward normal

`handed > 0` means u runs screen-right and v screen-up to a viewer outside the
surface, so the texture reads unmirrored. This is winding-independent and
end-independent, so it holds for the flank decal *and* the cab's nose badge. The
equivalence that makes it printable as one number on a flank: a viewer on +X sees
screen-right = −Z, on −X screen-right = +Z, so `du/dz` must have the sign
−`normal.x`.

The difference from the withdrawn version is that it does not *infer* mirroring
from a symmetry argument. It measures the actual basis of the faces that carry the
glyphs, and the island rectangles are per-asset data in `ports/*.rig.json`
(`logo_islands`), so nothing is assumed about where a livery put its badge.
`uvaudit.repair` then reflects u about each mirrored rect's own u-centre — every
face keeps sampling the same patch of atlas, only the direction of traversal
flips, so no other part of the body moves. Measured on this family before repair:
coach logo quads `handedness −1.000`, `du/dz ±931.5`; loco `−523.6`; the cab's
nose badge 0.981–0.992 (already correct, so untouched).

The repair runs inside `tools/blender/rig_train.py`, the stage that writes the
shipped FBX, not as a post-pass over the output. A port re-run therefore cannot
reintroduce the defect, which is the whole reason it is placed there rather than
in a one-off script. `tests/test_uv_logo.py` asserts the result straight off the
exported FBX — no renderer, no Blender, no game — and states the same fact two
ways (sign of handedness; sign of `du/dz` against `−normal.x`) so a regression
cannot pass by satisfying one formulation.

## What this means for a fresh agent

What you must know, and where it is written now:

1. **Do not launch a game for a routine question.** Render it. `AGENTS.md` says
   this; this document is the measured reason.
2. **One command per iteration**: `python tools/iterate.py <assetDir>`. It stops
   at the first stage that is definitely wrong, so a broken folder costs 0.30 s,
   not a render.
3. **Batch the live checks.** The game is a single shared resource behind
   `tools/gamelock.py`, and every live answer costs a boot whether you ask one
   question or five. Ask them together.
4. **Turn the gate on once per clone**: `git config core.hooksPath .githooks`.
   Then a folder that no longer preflights cannot be committed, and a bare
   `iterate <folder>` compares against a render that is in the repo rather than
   against a directory your clone does not have. Both are in the next section.

## The gate, and a baseline that survives a fresh clone

These were the two "cheap, but they need a decision" items. Both are now
implemented, with the decisions taken as follows.

### `tools/iterate.py` as a pre-commit hook

`.githooks/pre-commit` is tracked in the repo and calls `tools/iterate.py --hook`.
Turn it on once per clone:

```bash
git config core.hooksPath .githooks
```

A tracked directory rather than a file written into `.git/hooks`, because
`.git/hooks` is neither shared nor reviewable — a hook nobody can see in a diff
is a hook that quietly stops working. **Cost: ~0.5 s per touched asset**, and
0.23 s for a commit that touches no asset. Measured end-to-end as a fresh
process (min-of-5, this machine): `git diff --cached --name-only` 0.03 s; the
gate with nothing asset-shaped staged **0.23 s** and silent; **0.52 s** with one
staged asset; 0.70 s with two. Of that 0.52 s, 0.20 s is the folder check itself
(`iterate.iterate(do_render=False)`) and the rest is interpreter start plus the
imports — which is why the cost is per-`git commit` rather than per-file.

It is versioned *and* executable in the index (`100755`), which matters because
`core.filemode` is false on this Windows checkout: the mode recorded in the index
is what a POSIX clone gets, and a non-executable hook is one git silently
declines to run.

The gate is deliberately narrow, because a hook that fires on a docs commit is a
hook the second person turns off:

| staged change | gate |
|---|---|
| `ProjectFiles/<name>/...` | preflights `ProjectFiles/<name>` |
| `ports/<name>.rig.json` (`.state`, `.verify`) | preflights `ProjectFiles/<name>` — the rig JSON is what produces the FBX |
| `docs/`, `tools/`, `tests/`, anything else | runs nothing |
| a deleted or renamed-away asset folder | skipped; there is nothing to preflight |

The rules live in `iterate.hook_decision(staged_paths, env)`, a pure function;
`tests/test_iterate_hook.py` drives it directly (which paths trigger, which do
not, the bypass) and then drives a scratch repo with real `git commit` calls —
because the one claim worth testing end to end is "git refused".

Quiet on success. On failure it names the asset and prints the errors that
caused it:

```
$ git commit -m "add a texture"
pre-commit: the staged asset change does not preflight.
pre-commit: FAIL GOMP36PH  (ProjectFiles/GOMP36PH)
  ERROR folder.stray   leftover_copy.png does not start with 'GOMP36PH_' -- the
                       importer reads the folder as one asset and this file is orphaned
pre-commit: fix the folder, or bypass once with CS1CRP_SKIP_ITERATE=1
```

**A gate that cannot run skips, loudly, and never crashes.** The shell has no
`set -e`: a missing `git`, an unresolvable toplevel, no interpreter, a revision
with no `--hook`, or a half-imported `tools/` all exit 0. The ones that fire on a
commit it cannot judge (an older worktree sharing this git dir) are silent; the
ones that mean "this commit went unchecked" say so and name the asset. Without
that, the first failure mode anyone hits is a stack trace in the middle of a
commit and `--no-verify` as the only way out — which is how a gate gets disabled
permanently.

Bypass for one commit, when the folder is genuinely mid-edit:

```bash
CS1CRP_SKIP_ITERATE=1 git commit -m "wip: half-built LOD2"
```

`CS1CRP_SKIP_ITERATE=0` (or `false`/`no`/`off`/unset) means *run* it — the
variable is a switch, not a presence check, so exporting it once at the top of a
session does not silently disable the gate.

The gate only ever runs the `--no-render` path. It is a folder check, not a
release gate: `prefabcheck` (stage 1b) still reports and is not fatal unless
`--require-deployed` was passed, so an asset under authoring that is a few edits
ahead of the last import does not block a commit.

### `--baseline auto` (the default): a committed reference render per asset

`out/` is gitignored, so `--baseline prev` compares against a directory that does
not exist on a fresh clone. `tests/render-baselines/<AssetName>/` is the same
idea, committed, one directory per asset with the two flanks:

```bash
python tools/iterate.py ProjectFiles/GOMP36PH                # renders + diffs, no flag needed
python tools/iterate.py ProjectFiles/GOMP36PH --baseline ref # the same, but FAIL if there is no reference
python tools/iterate.py --all --record-ref                   # re-record the whole set
```

**`--baseline` defaults to `auto`**, and `auto` compares against the committed
reference whenever one exists. That is the decision this section is about: a
flag you have to remember is a flag half the runs forget, and the references were
committed so that "did this change the picture" is answered by the command a
fresh agent already types. `auto` and `ref` differ in exactly one case — an asset
with **no** recorded reference: `auto` prints a `NOTE` naming `--record-ref` and
carries on with the preflight/render verdict (a folder being authored is not
broken), while `ref` fails (you asked for a comparison and cannot have one).
`--baseline none` skips the comparison; `--baseline prev` is the old behaviour;
a directory still works.

**Resolution: 640x360, views `right,left`, 8 spp, EEVEE** — 2 views per asset,
**~320 KB per asset and 3,858,789 bytes (3.68 MiB) for the whole directory**,
measured with `os.path.getsize` over `tests/render-baselines/` including the LF
manifest. Lossless re-encoding cut the original engine pair from 436,236 to
336,057 bytes. These views catch large texture changes. A small reversed logo
can still pass the global mean threshold; use the local glyph check for the GO
train, and inspect the native-size detail views before accepting new artwork.
`tests/test_render_baselines.py::TestTheDocStatesTheSetsSize` reads this total off
the disk and fails if either doc still quotes a stale figure, so the number here
cannot drift away from the bytes.

The record decides the settings, not the CLI defaults. `--baseline auto`/`ref`
read `tests/render-baselines/manifest.json` and render at that asset's recorded
`res`/`views`/`samples`, so the comparison cannot fail on a size mismatch the user
did not ask for — and `iterate.py` is right to fail on a genuine one rather than
report mean 0.0 (see `tests/test_offline_loop.py::TestTheDiffCannotPassWhenItDidNotRun`).
Explicit `--views`/`--res`/`--samples` still win, which is what re-recording uses.

**A stale reference is a failure, in both modes, before any render.** The record
carries a byte size and a `sha256` per file, and `verify_reference()` checks both
against the PNG on disk (both, not either: a same-size re-encode passes a size
check). A reference that no longer matches its own record is not a baseline — an
interrupted re-record or a hand-edited PNG would otherwise produce a confident
`worst_mean 0.000` against a picture that describes nothing, which reads as a
pass. The check costs 2 ms and needs no Blender, and
`tests/test_render_baselines.py::TestAStaleReferenceIsRefused` pins it: edited,
truncated, missing and extra PNGs, a missing directory, and the real CLI in the
default `auto` mode exiting non-zero with the re-record command in the message.

The manifest names each asset, its directory, views, resolution, sample count,
engine and a size+sha256 per file; `tests/test_render_baselines.py` pins that it
matches the files on disk (sizes and hashes), that the images really are at the
recorded resolution, that every `ProjectFiles/<name>` with a `<name>.fbx` has a
reference, and that the whole directory stays under 4 MB.

A reference is a snapshot, not a gate. `--record-ref` records a folder that
currently fails preflight too, with a warning — `GO_MP36PH` (the retired
underscore-named copy) has one, and it describes a broken folder on purpose. What
you must not do is treat a zero diff against a reference recorded from a broken
folder as evidence of correctness — preflight fails `GO_MP36PH` first, so the
render is never reached.

The reference set is **12 folders, 3,858,789 bytes on disk (3.68 MiB)**.
It includes the bridge experiment `MP36TestCar` and the retired `GO_MP36PH`.
The latter fails
preflight by design, so it is the one asset that proves a reference does not
imply a pass. Recording it cost 313 KB and is the honest answer to "what does a
retired asset look like"; dropping it would leave the retired folder as the only
`ProjectFiles/` entry `--baseline auto` had nothing to say about.

`--baseline ref` is still a **picture** question. It cannot see the importer, the
prefab or the LOD the engine picked, which is what the next section is about.

### The expensive one: a scenario, for the questions a PNG cannot answer

Judging by `live_shot.py --diff` is cheaper than a scenario *for visual
questions*. But for
the questions that actually shipped defects here — is the LOD2 in
`LodProperties`, is `m_Bones[].m_Type` set, does the coach carry the engine's
stats, does the joint land in the right place — a PNG cannot answer at all, and
a scenario asserts on the values directly. The two failures this project shipped
both passed every picture-free gate *and* would have been caught by a ~200-line
scenario.

**Correction, since an earlier draft of this document said the opposite.** It
claimed the scenario framework "does not exist in this build" and that a
scenario would be "written against internals". Both wrong:

- It ships. `Colossal.TestFramework.dll` exposes `TestScenarioSystem`,
  `TestScenario`, `TestDescriptorAttribute(string description, Category category,
  bool skipBeta = false, TestPhase testPhase = TestPhase.Default, bool disabled = false)`
  and `Colossal.Assertions.Assert` as `public`.
- A mod registers one **explicitly, from `OnLoad`** — the auto-discovery scan does
  not see a mod, contrary to an earlier draft of this bullet (corrected above at
  the top of this document, with the call sites). `RegisterScenarios()` runs once
  in the `TestScenarioSystem` constructor at `GameManager.cs:625`; mod assemblies
  load at `GameManager.cs:661`. Use the public
  `TestScenarioSystem.instance.scenarios` dictionary instead. An
  abstract-free `TestScenario` subclass with `[TestDescriptor(...)]` and
  `[Test]`-attributed zero-argument `void`/`Task` methods is what runs.
- `GameManager.cs:625` calls `TestScenarioSystem.Create(cmdLine)`
  **unconditionally on every boot** — the framework object exists even with no
  `-automation` flag. `-categoryFilter=` only chooses which of the registered
  scenarios run. So the in-engine assert path is available without a DryDock
  server, and `TestScenario.log`/`TestScenarios.log` records the result.

**Implemented:** `tools/testcity/scenario/` registers a six-fact check and
a deliberate corruption control. See [the QA proof](SCENARIO-HARNESS.md#7-the-live-run-what-the-parent-observed-at-ecd91a7).
The scenarios operate at the menu, not in the pinned city. Do not widen the
filter into shipped save/load scenarios. For actual movement, use the
[controlled consist](TEST-CITY.md#the-moving-go-test) in the test city;
for the static livery, use the native detail PNGs and inspect both sides.
