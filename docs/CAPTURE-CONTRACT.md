# The capture contract — what `tools/live_shot.py` promises, and what it does not

`tools/live_shot.py` produces one attributed screenshot of a ported prefab in the
test city: place, frame, shoot, verify, clean up. This file is its contract, so a
caller (a lane, a CI job, a human in a hurry) can use it without reading 1300 lines,
and so that a change which breaks the contract is visible as a change to this file.

The one sentence version, because it is the distinction every other section extends:

> **A PNG came out** and **the PNG shows the object this run placed** are different
> claims. The tool used to report only the first. Everything below is about the
> second.

---

## 1. The five failures that produced this contract

Each of these happened, in this repo, and each is now pinned by a test.

| what went wrong | the mechanism | where it is pinned |
|---|---|---|
| 83 copies of `GOMP36PH` in one city | `/object/remove {prefab}` removes **every** instance; an abandoned run left its object and the next run's cleanup-by-prefab was the only cleanup there was | `TestAccumulation`, `test_cleanup_removes_the_exact_entity_and_nothing_else` |
| a copy left behind, reported clean | one `/object/place` can create **two** instances while naming one entity; only the named one was removed | `test_one_place_call_that_spawns_two_instances_leaves_neither_behind` |
| the wrong object framed, wrong heading | `/camera {focusPrefab}` takes `FirstOrDefault` over every entity with that prefab — so it framed a parked copy, and the heading came from *that* copy | `test_the_heading_crosscheck_catches_a_world_that_stores_another_yaw`, `test_the_place_route_is_called_once_with_an_absolute_pivot` |
| a subject "verified" behind a modal | presence-in-frame checks are satisfied by *any* change to the frame, including a UI panel or a lighting change | `TestGlobalChangesAreNeverAttributedToTheSubject`, `test_the_real_contaminated_frame_is_flagged` |
| a screenshot of somebody else's session | `--boot` returned `"already-in-city"` and skipped the city check when a city was **already loaded** | `test_boot_does_not_skip_the_city_gate`, `TestAnUnnameableCityRefuses` |

---

## 2. Identity: the tool names one instance and only ever touches that one

`/object/place` returns `{entity, version, position, yaw}`. That is the only handle
this tool uses for framing, for verification and for cleanup.

- **Never `focusPrefab` for framing.** Framing is an absolute
  `{pivot, zoom, angle}` computed from the placed entity's own read-back position
  and yaw. A `focusPrefab` call is permitted *only* as a read-only heading
  crosscheck, and may carry no other keys.
- **Heading is the placed instance's**, never another instance's. The crosscheck
  compares the camera route's `objectYaw` to the yaw we asked for; a disagreement
  is a `Transport` failure ("off by N degrees"), not a warning.
- **Cleanup is by `{entity, version}` on every exit path**, including the
  exception path, and for *every* instance the place call created (see
  `state["created"]`, which is filled by diffing `/object/list` before and after —
  not by trusting `spawned`).
- **`--no-place` requires `--entity`.** There is no "frame whatever `focusPrefab`
  finds" mode, because that is the wrong-instance bug with a friendly name.

`rep["identity_plan"]` records the requested position/yaw, the nearest other
instance in metres, and the heading crosscheck, so a reader can tell whether the
shot was aimed at the requested spot by a *different* instance's numbers.

---

## 3. The subject gate: causal, not chromatic

The question is *"did the pixels change **because** the object appeared?"* — so the
tool asks it by removing the cause and re-shooting:

1. shoot the subject at the fitted camera;
2. remove the entity it placed (exact id);
3. re-shoot **the same camera** (verified — `_same_camera`, or it is a `Transport`
   failure);
4. `subject_delta(subject, control)`.

That difference is the subject, or it is nothing. No colour count is involved, and
the earlier colour heuristics are documented as rejected in `static_overlay`'s
docstring with the numbers that killed them.

The gates on the delta (`live_shot.SUBJECT_*`), in the order they fire:

| bound | value | what it rejects |
|---|---|---|
| presence floor | 0.2% of frame | nothing rendered; subject under terrain/water; out of frame |
| volume ceiling | 35% of frame | a scene change (lighting, weather, time of day, camera moved) |
| extent ceiling | bbox > 50% of area | a change spread over the whole frame even at low volume |
| fill floor | 25% of bbox | scattered difference = render noise or dithering |
| outside-bbox | 20% outside | a second, unattributable change |
| centre band | must change | the diff is real but belongs to something at the edge |

**Calibrated, not guessed** — `tests/test_subject_gate_calibration.py` measures
the window on real 4K in-game frames:

```
subject px      frac of frame   verdict
160x56            0.108%        reject   (floor)
204x84            0.207%        accept
2200x900         23.9%          accept
2800x1100        37.1%          reject   (volume ceiling)
real re-framings 62-94%         reject   (8 different real pairs)
```

and checks the bounds against the tool's **own** framing math
(`zoom = max(size)*1.6`, 60° FOV): a side view puts the vehicle at ~9.5% of the
frame, a front view at ~3.6%. So the floor is the binding constraint, with ~18x
headroom, and the ceiling has ~3.7x. That test fails if someone raises the floor,
which is the direction that would start silently rejecting real subjects.

Two real pairs are refused by *different* bounds, which is why both exist: a
re-framing usually moves most pixels, but `timing-warm-2` vs `timing-warm-3` moves
only 6% of pixels spread over 72% of the frame's area — the extent bound is the
only thing between that and a "verified subject".

---

## 4. The city gate: no override

`require_test_city()` refuses unless the loaded save is provably
`SaveGameMetadata:c51c00000000000000000000000000a1`. It takes **no arguments** —
`tests/test_testcity_guard.py::test_there_is_no_override_keyword` introspects the
signature, so adding a `strict=False` or `override=` back is a test failure rather
than a code review question.

It refuses on:

- a loaded city whose asset string does not parse to exactly
  `(SaveGameMetadata:<pinned GUID>)` (`False`). The identity is the *parsed field*
  (`testcity.asset_identity`), never `TEST_CITY_GUID in asset` — that substring is
  true for any save name or path that happens to contain the 32 characters, which
  is how a save stored under the pinned GUID's own name counted as the test city;
- a city that cannot be named at all (`None` — "probably fine" is not available,
  because the cost of guessing is a mutated save, not a bad picture);
- any phase other than `in-city` (`stopped`, `booting`, `loading`, `main-menu`,
  `in-editor`);
- a city whose newest load in this session is not `mode=Game` / `purpose=LoadGame`.
  A map autoloaded as a new game is also `in-city`, and it never read the save (the
  in-game deserializer rewrites `LoadGame`→`NewGame` *after* the marker, which is
  why the *marker* is what is checked);
- a session where another lane owns the game lock — two lanes in one world make
  every report ambiguous.

It returns the parsed `asset_kind`/`asset_guid` it accepted, and `shot()` copies
those plus the checked load into `rep["city"]`, so a report can be audited without
re-parsing the asset string.

### The world is compared before and after

`shot()` records `fingerprint()` — asset GUID/kind, phase, purpose, foreign lane —
**before** placement, and re-reads it before the subject gate's removal and again
in the exit-path cleanup. Any difference means the run no longer knows which world
holds the entity id it was handed, so it removes nothing: `cleanup.skipped` is
`true`, `cleanup.drift` names the fields that moved, and a `CLEANUP SKIPPED` warning
says the object may still be standing. An unreadable fingerprint counts as drift,
for the same reason an unnameable city is a refusal: one stray object is a
nuisance, and deleting a stranger's entity is their city.

and it runs **whether or not `--boot` was passed and whether or not the city was
already loaded**. `--boot` short-circuits only the *launch*; the gate is after it.

---

## 5. Exit codes and verdicts

| exit | verdict | meaning | what a caller does |
|---|---|---|---|
| 0 | `pass` | the placed entity was rendered where it was placed, **every gate ran**, nothing left behind | review the picture |
| 0 | `framed-only` | `--no-place`: a real frame of an object this run did not create or verify | treat as illustrative only |
| 5 | `framed-occluded` | the subject is proven present, but the overlay gate was **skipped** (`--allow-occluded` or `DETECT_OVERLAY = False`) | read the picture; a modal cannot be ruled out |
| 1 | `failed` | transport / protocol / environment: no screenshot, stale screenshot, reply disagrees with the world, wrong bridge | retry, check the bridge and the game phase |
| 2 | `visual-fail` | the run produced pixels and they are wrong: subject gate, overlay, baseline diff | look at `artifacts`; the frame is the evidence |
| 3 | `refused` | the tool declined to touch the world: wrong/unknown city, ambiguous identity, plural spawn | fix the world or the invocation; nothing was mutated |
| 4 | `failed` | transport-level refusal raised as `Transport` (bridge unreachable, etc.) | retry |

`2` vs `3` is the distinction that keeps being blurred: a visual failure is *our*
screenshot being wrong, a refusal is *the tool* declining to act. Collapsing them
hides which.

`5` exists because a **skipped gate is not a passed gate.** `--allow-occluded` buys
a frame when a milestone panel is up; it does not buy the verdict, because that is
the flag's whole purpose — the thing the overlay check exists to detect is exactly
the thing you cannot see once you skip the check. So the run says
`framed-occluded`, exits **5**, sets `steps.overlay.ok = false` with a `reason`, and
adds a warning. `out_updated` stays `false`, so a frame with an unrun gate never
overwrites the name a checked run owns. `claims.camera_is_the_requested_view` is
`false` and `claims.overlay_skipped_reason` names why. Putting `DETECT_OVERLAY =
False` is the same admission and lands on the same verdict.

---

## 6. The report

`--report` (default `<out>.json`, `''` disables) writes `schema: "live_shot/2"`.
The keys a caller should read:

```jsonc
{
  "verdict": "pass", "exit_code": 0, "ok": true,
  "opens":  { "bridge": "http://127.0.0.1:PORT" },   // WHICH bridge this talked to
  "city":   { "asset": "...SaveGameMetadata:c51c...a1...", "is_test_city": true,
              "phase": "in-city" },
  "identity":      { "entity": 63070, "version": 1, "yaw": 0.0, "readback": {...} },
  "identity_plan": { "requested": {x,z,yaw}, "nearest_other_m": null,
                     "heading_crosscheck": { "objectYaw": 0.0, "off_deg": 0.0 } },
  "world":  { "instances_before": 0, "instances_after_place": 1,
              "created": [ { "entity": 63070, "version": 1 } ] },
  "steps":  { "gate": {...}, "place": {...}, "created": {...}, "readback": {...},
              "heading": {...}, "shoot:right": {...}, "overlay": {...},
              "cleanup": {...}, "subject": {...} },
  "claims": { "captured": true, "subject_proven_present": true,
              "overlay_checked": true,              // false => verdict framed-occluded
              "overlay_skipped_reason": null,       // "--allow-occluded" when skipped
              "heading_verified": "crosschecked",   // | "requested-only"
              "cleaned_up": true, "visual_acceptance": false,
              "note": "A pass means ... it does not mean the livery ... is right" },
  "artifacts": [ { "role": "subject", "path": "...", "angle": [-90, 10], "zoom": 22.4 },
                 { "role": "probe",   "path": "..." },
                 { "role": "control", "path": "..." } ],
  "warnings": [], "review_required": true, "review_note": "..."
}
```

Two fields exist specifically so a report cannot be read as more than it says:

- **`claims.captured` vs `claims.subject_proven_present`** — they must be able to
  disagree. `captured` only means a PNG came out. On `--no-place`,
  `subject_proven_present` is `false` and the verdict is `framed-only`.
- **`claims.overlay_checked`** — `true` only if the overlay probe actually ran and
  found nothing. `false` is why the verdict is `framed-occluded` and the exit is
  `5`, and `overlay_skipped_reason` names the flag or switch responsible.
- **`claims.visual_acceptance`** is **always `false`** from this tool. A static
  shot cannot certify a livery, a silhouette or an articulation; that needs a human
  looking at `artifacts`. `review_required` stays `true` for the same reason.

`opens.bridge` exists because two bridges listening at once is a normal failure
here; a report that does not say which one it spoke to cannot be reconciled with
the other lane's.

---

## 7. Stale frames

`/screenshot` writes the PNG at end of frame, so the tool deletes the target and
polls for it, and **checks mtime against the request**. A file that predates the
request is refused (`"the screenshot's mtime predates the request: refusing a stale
frame"`) rather than accepted as this run's — a real, correctly-sized, decodable
PNG at the path is exactly what the previous run left, and it is indistinguishable
from a fresh one by inspection. `--out` is only ever written by a run that produced
and verified a frame: `out_updated` says whether it was.

---

## 8. What this tool cannot tell you

Stated because the honest failure of a verified capture tool is over-claiming:

- **Not whether the model is right.** Livery, silhouette, articulation, texture
  mapping — the gate proves *the object you placed is the object in the frame*, not
  that the object looks correct.
- **Not behaviour.** The test city has no traffic, no population and one 60 m ring;
  a static shot says nothing about how a consist takes a curve.
- **Not routing.** One ring, no junctions.
- **Not a video.** One frame per view.

The division of labour that follows from this is in `docs/FAST-LOOP.md`: render
offline to find a defect, launch to prove the fix, and treat a capture `pass` as
permission to *look* rather than as an acceptance.
