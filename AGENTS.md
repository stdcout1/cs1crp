# cs1crp — agent notes

Porting Cities: Skylines 1 assets (vehicles, mainly) into Cities: Skylines 2.
See `TODO.md` for state and `WORKFLOWS.md` for the in-game bridge recipes.

## The rule: never load the operator's cities

Port work runs against **`CS1CRP Test City`** and nothing else.

The public source checkout does not include the pinned save. Without it,
stay offline. Never load any player city or autosave, including one found
under `%CSII_USERDATAPATH%\Saves\`. Never save during a port cycle.
Read the [test fixture requirements](docs/TEST-CITY.md) before any live work.

## Getting a city, unattended

```bash
# Take the shared lease first (see below). Verify autosave is off. Never save.
python tools/testcity.py boot --wait --state-capture  # pinned save, PNG opt-in once
python tools/testcity.py status                       # require Game / LoadGame + pinned GUID
python tools/testcity.py shot                         # static placement, frame and cleanup
python tools/testcity.py consist --timeout 42         # separate controlled GO movement test
```

`boot` writes `runOnce.txt` with `-startGame=<pinned GUID>` and launches
`Cities2.exe`. `GameManager.ParseOptions` concatenates that file into the command
line and deletes it, so the flag survives exactly one launch and cannot leak into
a later human session. The city is `CS1CRP Test City`, pinned to
`SaveGameMetadata` GUID `c51c00000000000000000000000000a1`.

## The city has rail, and the rail is rebuilt every load

The stored save is empty terrain with a rail depot and no loop: a train could be
placed but never sit on track. **Do not hand-build it and do not commit a bigger
save.** `tools/testcity/mod/` is a CS2 mod that emits the loop from permanent
`NetCourse` definitions on load — the same mechanism `GenerateEdgesSystem` uses
outside the tool system — so a cold boot gives identical rail every time.
Measured on the live build: 12 edges and 1 terminus station, taking edge count
6 -> 18, node count 5 -> 17 (12 distinct corners, so the ring really closes),
`TrackLane` 211 -> 235, station count 0 -> 1.

The save on disk stays byte-identical to the store (34,468,838 B) because nothing
is ever saved from inside the game: saving would mint a new `.cok` with a new
GUID and break `-startGame=`. `docs/TEST-CITY.md` has the recipe, the mechanism
and the cost.

**The mod fails closed.** `CityConfigurationSystem.cityName` is empty because
only metadata was retargeted. Identify the fixture by the active load context's
`instigatorGuid`. The gate also requires a fresh single-use GUID file (`arm` for
the builder, `consist.arm` for movement), rejects future timestamps and expires
after 15 minutes. The builder consumes its launch arm; don't re-arm it to take
a picture. Check its log/readback for rail before testing movement.

What this city **cannot** reproduce, and what to do instead:

- **No real network.** One 60 m ring, not a city's rail graph. Good enough for
  "does the vehicle sit on track and does the prefab look right", not for path
  finding through junctions. Ask a separate question about routing and expect to
  build the shape you need, not to find it.
- **No traffic and no population.** Population 0, so there is no demand, no
  citizens, no cars. Anything about vehicle *behaviour* under load is out of
  scope here.
- **No line dispatch.** The route tool still creates a temporary route. But
  `consist` uses the game's vehicle selector and train AI without a line. It
  checks the same controller over four simulation samples, the eight actual
  layout members and their track positions. A static shot or a prefab's
  `VehicleCarriageElement` buffer alone proves none of that.
- **No exhaustive camera states.** For isolated day flanks use
  `experiments/state-capture/parked.py` with the held lease and game PID.
  The 2048 profile returns 2 for human review, not automatic approval.
  [Results and limits](docs/results/README.md) include both motion receipts
  and links to the exact parked subjects. Never remove by prefab name.

Two things about that package are load-bearing, and both were bugs once:

- **Every zip member must be STORED, not DEFLATED.** `FileSystemDataSource` reads
  packaged assets straight out of the archive and rejects a compressed member
  (`uses compression method Deflated that is not supported`). The asset never
  registers, `AutoLoad` logs `Couldn't load '<guid>'. Asset doesn't exist!`, and
  the boot parks on the main menu while still looking like a success.
  `tests/test_testcity.py` pins this.
- **No orphan `.cid` sidecars.** A `.cid` carries an asset GUID; renaming the
  entries without renaming their sidecars leaves stubs pointing at the source
  save's identity. Also pinned by a test.

The canonical package lives in `tools/testcity/store/` and is copied into
`Saves/` by `install`, so the game can never rotate or overwrite the original.
`autoSave` is forced `false`.

## One game at a time

`Cities2.exe` is a single shared resource, and several agent lanes run here at
once. Take the lock before driving the game:

```bash
python tools/gamelock.py take --lane <name> --why "<reason>"
python tools/gamelock.py drop --lane <name>
python tools/gamelock.py status
```

If it is held, do the offline work first. The lock is shared by the whole
installation (every worktree contends for one file), and the record names the
*owner process* -- a long-lived shell or `node.exe`, not the one-shot CLI -- plus
that process's start time, so a recycled pid cannot pass for a dead holder.

A **live** owner is never taken, by any flag. `--force` takes a *dead* holder
only. A running game under a dead owner is an orphaned session. Don't take
over or close an unknown session; identify the owner first.
Refresh a lease with the same `take` before 45 minutes. Release it only after
the session is closed. Concurrent short-lived shells should specify the same
long-lived ancestor with `--owner-pid`.

"Mine" is transitive: a `take`/`guard` run from a short-lived `bash -c` under
your lane's long-lived process counts as that owner's, because ownership is the
real ancestor chain plus the recorded start time rather than `os.getppid()`.

## Verifying without the game

Most questions do not need a launch. **`python tools/iterate.py <assetDir>` is the
one command**: preflight → render → diff, exit code is the verdict. It stops at
the first stage that is definitely wrong, so a broken folder costs ~0.5 s, not a
render.

```bash
git config core.hooksPath .githooks                             # once per clone: the pre-commit gate
python tools/iterate.py ProjectFiles/GOMP36PH                  # 3.9 s, renders both flanks and diffs vs the committed reference
python tools/iterate.py ProjectFiles/GOMP36PH --baseline ref    # the same, but FAIL if that asset has no reference
python tools/iterate.py --all --no-render                      # includes retired GO_MP36PH: expected failure
python tools/render.py ProjectFiles/TTCOrionVII --lod 1 --views right,left,nose,tail
python tools/preflight.py ProjectFiles/GOMP36PH                # 0.45 s, human-readable
python tools/render.py ProjectFiles/GOMP36PH --res 1920x1080    # the real material, 4.1 s
python tools/prefabcheck.py GOMP36PH                           # 0.2 s, the DEPLOYED prefab
python tools/prefabcheck.py --all                              # every imported asset
```

`preflight` reads the folder; `prefabcheck` reads what the game last loaded, and
those are two different sets of facts. A folder can be flawless while the game
runs a rig with every bone untyped, because bone roles are applied by the importer
and nothing about them is stored in the FBX. `iterate.py` therefore runs
`prefabcheck` as **stage 1b** on every iteration — reported always, fatal only with
`--require-deployed` — so a release gate gets a non-zero exit while an asset
mid-authoring does not fail a render for being ahead of the last import.

Measured, so you do not have to rediscover it: **4.1 s offline versus 95-126 s for
`testcity.py boot --wait`.** The render reads the same four PNGs through the same
UVs the importer reads, and that is enough to see a mirrored livery: flipping only
`_BaseColor.png` left-to-right turns "GO" into "OG" in the offline render. So
"is the source livery right" is a render question. It does not tell you which
UVs were deployed. A small logo-only flip can also escape the global mean.
`iterate.py` now checks both GO glyphs locally; `--require-deployed` refuses
an unreadable or uncertain check. See `docs/LOGO-ACCEPTANCE.md`.

Use `tools/vehicle_state.py verify --name <Name> --strict` for the six new
prefabs, adding `--live` for derived ECS state in the pinned world. See
`docs/FAST-LOOP.md` and `OPTIMIZE.md` for measured costs and per-port traps.

Two things make the loop survive a fresh clone, both documented in FAST-LOOP.md:

- **`.githooks/pre-commit`** — run `git config core.hooksPath .githooks` once and a
  commit that changes `ProjectFiles/<name>/...` or `ports/<name>.*` is preflighted
  first (~0.5 s per touched asset, 0.23 s if no asset is staged) and refused if
  the folder is broken. Docs and tool changes never trigger it;
  `CS1CRP_SKIP_ITERATE=1 git commit` bypasses it for one commit. The file is
  tracked `100755` and the shell has no `set -e`: if
  it cannot run (no interpreter, no `git`, an older revision, a half-imported
  `tools/`) it skips and exits 0 rather than failing the commit. The decision is
  `iterate.hook_decision`, pinned by `tests/test_iterate_hook.py` — which also
  does real `git commit` refusals.
- **`--baseline auto`, the default** — one committed reference render per asset in
  `tests/render-baselines/` (640x360, `right,left`, 8 spp; **3,858,789 bytes
  (3.68 MiB) for the whole set**, measured on disk). A bare `iterate <folder>` compares
  against it, so "did this change the picture" needs no remembered flag; `auto`
  differs from `ref` only for an asset with no reference (a `NOTE` and carry on,
  versus a failure). The manifest decides the settings, so the diff cannot fail
  on a resolution mismatch you did not ask for, and a stale reference (a PNG that
  no longer matches its recorded bytes/sha256) fails before any render.
  `--record-ref` re-records, and it is a per-asset deliberate act, not part of a
  normal iteration.

Two rules that come out of the numbers:

- **Render to find a defect, launch to prove the fix.** A launch is for an engine
  fact, never for an initial look.
- **Batch live checks.** A live answer costs a boot whether you ask one question
  or five, and the game is behind a lock.

`python -m pytest tests/ -q` is the floor: keep it green, and pin a doc claim
with a test where the claim is checkable.

A third kind of fact sits between "the folder is right" and "it works in a city":
**the imported prefab's own fields**, readable without a render or a screenshot. The
consist is the worked example. `GOMP36PH` rode at both ends of its own train because
`m_AddReversedEndCarriage` was left at the template's `true`, which appends a
reversed copy of the engine as a tail carriage
(`MultipleUnitTrainFrontPrefab.cs:52-56`). That is one boolean in one `.Prefab`
file, so `prefabcheck` now reads it instead of inferring from the class name. When a
defect is a field, check the field: a class-name check answers a different question
and would have gone on warning after the fix, which is how a checker stops being
read.

Two traps in reading those files, both already hit:

- **`/prefab/set` cannot change a prefab's class**, only fields on the object that
  exists. Changing the class means re-importing against a different template.
- **`_field()` in `prefabcheck.py` casts to float**, so it returns `None` for a JSON
  boolean and "absent" becomes indistinguishable from "false". Use `_bool_field()`.
  That is the general shape of a checker bug: a parser silently drops the value the
  check depends on, then the check agrees with itself.

## Reporting

Name the file and line, the log line, the HTTP reply, or the screenshot that
shows a claim is true. A build that "succeeded" is not a fix, and an import that
returned 200 is not a prefab — read the value back and quote it.
