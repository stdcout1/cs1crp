# Deploying a GO family member without losing it

The GO family is one engine and three coach variants that ride behind it:

| member | seed directory | prefab type |
|---|---|---|
| `GOMP36PH` | `GOMP36PH` | `MultipleUnitTrainFrontPrefab` |
| `GOMP36PHCoach` | `gomp36ph_coach` | `MultipleUnitTrainCarPrefab` |
| `GOMP36PHCab` | `gomp36ph_cab` | `MultipleUnitTrainCarPrefab` |
| `GOMP36PHBikeCoach` | `gomp36ph_bikecoach` | `MultipleUnitTrainCarPrefab` |

They are not four independent assets. `GOMP36PH`'s `m_Carriages` names the coach
prefabs by CID, so a re-import of one member can silently detach the train from
its own coaches while every check still reports success.

## Why the engine's reimport tool cannot do a coach

`tools/asset_reimport.py` migrates the **engine**. Its on-disk steps are written
against the engine's deployment shape:

    ImportedData/GOMP36PH/                        the prefabs
    ImportedData/GOMP36PH_<hash>.Geometry         loose files at the top level

The coaches deploy in the *other* shape, under a seed named after the seed rather
than the member:

    ImportedData/gomp36ph_coach/                  16 loose Geometry/Texture/Surface
    ImportedData/gomp36ph_coach/GOMP36PHCoach/    3 prefabs

So `asset_reimport.py`'s top-level, case-sensitive `entry.startswith(name)` rule
finds **nothing** for `GOMP36PHCoach`: `inventory()` returns `{}`, `backup` raises
"nothing to back up", and `_saved_prefab_text` reads an empty string so `verify`
would compare zero `m_Carriage` refs to zero and pass. A coach re-import through
that tool imports with no backup and verifies against nothing. That is the gap
`tools/logo_deploy.py` closes.

## Exact-name ownership. No prefix sweeps.

`GOMP36PH` is a **prefix of all three members**. A prefix sweep on the engine's
name therefore steals the members' deployments, and the engine's `m_Carriages`
point straight at those prefabs. The result is an engine that lost its coaches,
which presents as "the import forgot the carriages" rather than "the backup ate
them".

So ownership is decided by **exact name equality** against a discovered owner
set, never by `startswith`. `resolve_owner()` raises if it cannot prove the whole
directory belongs to the member it is about to move. `plan` names the members it
will not touch:

```json
"untouched": ["GOMP36PH", "GOMP36PHCab", "GOMP36PHBikeCoach"]
```

The same rule now applies in `tools/prefabcheck.py`: a prefab belongs to a name
when its stem is exactly that name or `name_<hex>`, so `prefabcheck GOMP36PH`
does not resolve to the coach's seed and report the engine deployed.

## The procedure

Every mutating step is dry-run by default and needs `--yes`. `plan` touches
nothing and needs no game, so it is the reviewable artifact.

```bash
python tools/logo_deploy.py plan    --name GOMP36PHCoach
python tools/logo_deploy.py backup  --name GOMP36PHCoach --yes
python tools/logo_deploy.py import  --name GOMP36PHCoach          # emits the request
python tools/logo_deploy.py restore --name GOMP36PHCoach --yes    # if it goes wrong
```

`backup` writes `out/imported-backups/<NAME>-journal.json` **before** the first
move and updates it after each one, so a crash mid-move leaves a journal that
`restore` can drive to completion. `restore` is idempotent and never deletes: a
live file the backup also holds is moved to `<NAME>-<stamp>-superseded/`, because
a failed attempt is evidence.

## `import` emits, it does not drive

`cmd_import` writes `out/imported-backups/<NAME>-import-request.json` and prints
it. That is the whole command: the tool has no bridge-posting option.

**The import itself is not offline.** `cs2_asset_import` needs a running game --
the importer is in-process. So the cycle has two different process states and
they are not interchangeable:

| step | game | why |
|---|---|---|
| `backup` | **stopped** | the journal must describe a tree nothing else is writing |
| emit the request | either | it is a pure read of the journal |
| the import (`cs2_asset_import`) | **running** | the importer lives in the game |
| `restore` | **stopped** | it writes into the live deployment |

Only the preparation, the moves and the request generation are offline. A
bridge-posting flag in this tool could not have worked: the mutating verbs refuse
to run while the game is up, and the moment it is up the devkit tool is the thing
that owns the import. Two contradictory switch sets in one tool is how the unsafe
one gets used by mistake.

The request is read from the **journal**, never re-derived. This was a real bug:
calling `plan()` a second time after `backup` re-reads a tree the backup had
already changed, finds no seed, and passes `seed: None` -- which deploys a coach
under a fresh identity while the engine's `m_Carriages` still point at the old
prefab CIDs. Everything reports success and the train loses its coaches. The
request now fails closed on: no journal, journal state not `backed-up`/`imported`,
journal lacking a seed, any journaled entry present again on disk, any journaled
backup absent, an asset folder outside `ProjectFiles`, an asset folder inside the
game's user-data tree.

`--seed` must agree with the journal, or the import is refused:
`--seed '...' contradicts the journal's recorded seed '...'`.

## The template is chosen from the member, never defaulted

The engine is a `MultipleUnitTrainFrontPrefab`; the three coaches are
`MultipleUnitTrainCarPrefab`. `/prefab/set` changes fields on the object that
exists and can never change its class, so a member imported against the wrong
template can only be repaired by another import. `template_for()` therefore
returns the template per member (`NA_TrainPassengerEngine01` for `GOMP36PH`,
`NA_TrainPassengerCar01` for the coaches), and an explicit `--template` that
disagrees is refused rather than obeyed.

## The precondition: the game must be provably stopped

`require_game_stopped(action)` guards **every** mutation -- `backup`, `import`
and `restore` alike. It refuses when `Cities2.exe` is running **and** when it
cannot prove it is not. "Cannot tell" is not "stopped": a backup under a
running game races the autosave and the game re-creates the seed directory it
holds open, so the journal describes a tree that moves underneath it; a restore
writes into a live tree. It never starts, stops or kills anything.

## The journal is not clobbered

`backup` refuses to overwrite a journal that records unfinished or foreign work,
because that file is the only record of where a member's files went. Refused:

| journal state | why it is refused |
|---|---|
| unreadable | the only evidence left; inspect by hand |
| `moving` | an unfinished run; the message names `restore` as the way out |
| `backed-up` | still points at a backup no import has consumed; overwriting orphans it |
| another `asset` or deployment `root` | two operations mixed into one file |

`imported`, `restored` and `failed` are replaceable -- after a normal
backup/restore cycle a fresh backup has to be possible, or the tool is single-use.

`restore` re-proves what the journal cannot be trusted to still mean:

- the **backup** is a direct child of `backup_root()` and is itself outside the
  game's scanned tree. Only the backup -- an earlier version also rejected
  `imported_root()`, which is ALWAYS `<userdata>/ImportedData`, so it refused every
  real restore. The deployment is inside that tree by definition.
- every move is deployment-root/<one component> -> backupDir/<same basename>:
  nothing nested, nothing renamed, nothing from another location.
- the journal's `root` matches this machine's `imported_root()`.
- the backup holds files named for **this** member. The seed string alone cannot
  say so -- `gomp36ph_cab` is as plausible a component as `gomp36ph_coach` -- so
  `_seed_matches_the_moves` requires the seed to name the directory the journal's
  own moves archive, and `_seed_ownership` scans the archive for a file named for
  this member, naming the sibling it found otherwise. Both compare whole names:
  `GOMP36PH` is a prefix of `GOMP36PHCab`, and a prefix test here is the sweep
  this whole module exists to avoid.

`restore` does not consult `ownedFileCount` or any per-entry `fileCount`. Those
are for a human reading the journal, and a journal written by an older build
records them wrong (the engine's loose files counted 0, `ownedFileCount` 8 where
28 files exist). A stale count that gated a restore would refuse a real backup.

What restore trusts instead is the **set of files the moves actually carry**,
derived by enumerating the backup: a directory move accounts for every file under
it, recursively, and a file move for exactly one -- which is how the engine's 21
moves add up to 28 files.

That enumerated set is then compared with what is on disk *before the first move*.
Any file in the backup that no move accounts for refuses the whole restore:

    refusing to restore GOMP36PH: the backup ... holds 1 file(s) the journal's
    moves do not account for: 'GOMP36PH_111.Geometry.cid'. Nothing was moved.

An earlier build did the opposite -- it moved such files back and printed
`restored unlisted ...`, on the theory that a stranded file is a lost file. That
was the wrong trade. A file nobody recorded could be another member's texture or a
leftover from an abandoned run, and moving it into the deployment on a guess is
worse than leaving it inert in the backup where it is visible. Refusing before any
move also means both roots are untouched, rather than half-restored.

The identity check is equally strict about the whole tree: `_seed_ownership`
requires **every** file in the backup to be named for this member, not merely the
first one it finds. One file of this member plus one of `GOMP36PHCab` is a mixed
backup and is refused, naming both. A symlink or junction anywhere in the backup
is refused too -- a restore must never write through one, so the tree is refused
rather than resolved.

## Replaying what a re-import resets

An import resets everything the importer copies from the template: bone roles,
the train stats, `m_AddReversedEndCarriage`, and the `m_Carriages` list. The
engine replays those from `ports/GOMP36PH.state.json`. The coaches have no such
file and cannot borrow the engine's -- bone names are per-asset
(`GOMP36PHCoach_BogieFront`, not `GOMP36PH_BogieFront`), so an engine-driven
replay matches zero bones and either raises or silently sets nothing.

So a coach's replay source is a read-only snapshot of its live deployment.
`tools/logo_replay.py` turns one such snapshot into the exact `/prefab/set`
payloads, and diffs a fresh snapshot against the recorded one:

```bash
python tools/logo_replay.py plan --archive <snapshot-dir> --name GOMP36PHCoach
python tools/logo_replay.py diff --recorded <before-dir> --fresh <after-dir> --name GOMP36PHCoach
```

Two defects are encoded, both measured on the 2026-12-14 archive:

- **LOD1 bone roles are all `None`.** Every member's `<name>_LOD1 Mesh` carries
  `m_Type: None` for its bogies and walkways while the main mesh types the same
  bone names. The plan repairs each bone **by exact name** from the member's own
  main mesh -- never by index (an import may reorder), never across members. Each
  repair is announced in `notes`; a bone it cannot source is left alone and
  announced as `left alone`.
- **`m_Carriages` must never be replayed as empty.** It is the consist, it is a
  buffer rather than a settable field, and a default of `None` or `[]` silently
  turns a hauled train into a single engine with no later check reporting it. The
  plan never emits it and flags its presence as "must survive the re-import".

`diff` treats a prefab missing on either side as drift, not a skip: the reason the
comparator exists is to prove the deployment came back, and "one side has no such
prefab" is the loudest way for that to be false.

## What to check before calling a member deployed

Offline, in this order. Each is a different set of facts; a folder can be perfect
and the game can still be running a stale prefab.

```bash
python tools/preflight.py   ProjectFiles/GOMP36PHCoach   # the folder
python tools/prefabcheck.py GOMP36PHCoach                # what the game last loaded
python tools/iterate.py     ProjectFiles/GOMP36PHCoach   # preflight + prefabcheck + emblem + render diff
```

`iterate.py` gains a **stage 1c, the emblem gate**, and it exists because of a
measured false pass. Flipping only the logo rectangle `(228,698)-(1010,861)` of
`GOMP36PH_BaseColor.png` -- which mirrors both glyphs, the exact defect this lane
is about -- still exited 0 through `--baseline ref --require-deployed`, because
two glyphs are 0.68 % of a flank render and the whole-frame mean moved 0.418
against a 0.5 threshold. The diff is a whole-frame average and cannot see a defect
that is 0.68 % of the frame.

The emblem stage does not average. It renders only the logo faces, cuts the mask
to the emblem, and asks which glyph is on which side -- 0.1 s, no Blender, no
game. On the repaired atlas it reads `+0.466 unflipped`; on the island-only flip,
`-0.687 reflected` with the two arms disagreeing. It is reported always and fatal
on `reflected` or `disagree`.

## Why the coaches were mirrored and the engine was not

Attribution, measured read-only, and the reason the engine's UV repair must not be
undone because a coach looks wrong:

| evidence | engine | coach |
|---|---|---|
| source FBX logo face handedness (current) | `+1.0` | `+1.0` |
| source FBX logo face handedness (pre-repair `aecebc3`) | `-1.0` | `-1.0` |
| deployed BaseColor mtime | 09:32:19, **after** the repair commit `372164a` (07:07:21) | 19:54:58 the day **before** |

The UV repair `372164a` changed exactly 12 corners per member, all `u` only
(`max |dv| = 0`), on both engine and coach. The engine was re-imported afterwards;
the coaches were not. So the coach deployment still carries the *pre-repair* UVs,
and feeding those FBX revisions to the same emblem classifier reproduces the
observation exactly:

    stale UVs (pre-repair FBX)   right/left: reflected, structural -0.696
    repaired UVs (current FBX)   right/left: unflipped,  structural +0.442

Both arms agree in the stale case (`disagree: False`), which is what distinguishes
"the UVs are mirrored" from "only the atlas is mirrored" (the latter is the
`disagree: True` case the gate fails on). The source is correct on all four
members; the coaches are a stale deployment, fixed by re-importing them.

## The deployed artifacts ARE readable -- use the other experiment

Every deployed `Geometry` has `flags=0x3` (meshopt + zstd) and every deployed
BaseColor is `fmt 108` (BC7-sRGB, 1024², 11 mips), and `tools/cs2fmt.py` parses
neither. **That is a limit of this tool, not of the repo.** An earlier revision
of this document said a deployed-atlas comparison was impossible offline. It is
not, and the parent lane corrected it.

[`experiments/deployed-visual/`](../experiments/deployed-visual/FAMILY.md) decodes both
-- zstd + meshoptimizer for `.Geometry`, BC7-sRGB for `.Texture` (mip0 at byte
18, 1,048,576 bytes) -- and renders a flank from the DEPLOYED inputs with no game
in 0.4194 s. In the **pre-repair snapshot**, `gomp36ph_coach` puts the **O disc on the
LEFT** on both flanks, while `ProjectFiles/GOMP36PHCoach` at `e593b86` puts it on
the **right**. That is the mirrored close-up, reproduced from the deployed bytes.

So the attribution above does not rest on mtimes alone: the deployed coach's
*geometry+atlas before re-import* was measurably mirrored. [Cold-load evidence](LOGO-ACCEPTANCE.md#6-cold-load-evidence)
shows the correction. What stays out of reach of the CPU renderer is anything about the running engine
(CID resolution at load, `/prefab/save` behaviour, what the camera sees).
