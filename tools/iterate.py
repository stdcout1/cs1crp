#!/usr/bin/env python3
"""One command for one port iteration: preflight, render, diff, report.

    python tools/iterate.py ProjectFiles/GOMP36PH
    python tools/iterate.py ProjectFiles/GOMP36PH --views right,left --res 1920x1080
    python tools/iterate.py ProjectFiles/GOMP36PH --baseline out/render/GOMP36PH
    python tools/iterate.py ProjectFiles/GOMP36PH --baseline ref     # committed reference
    python tools/iterate.py ProjectFiles/GOMP36PH --no-render
    python tools/iterate.py --all
    python tools/iterate.py --hook                                  # the pre-commit gate
    python tools/iterate.py --all --record-ref                      # re-record the references

What it does, in cost order, stopping at the first thing that is definitely wrong:

  1. PREFLIGHT  (~0.4 s, no Blender, no game)  -- name, LODs, rig, textures, UV
     handedness. This is the tier that catches the defects that used to need a
     launch, including the mirrored-flank livery.
  2. RENDER     (~4 s, Blender)                -- the views you asked for, or the
     two flanks by default, into `out/render/<name>/`.
  3. DIFF       (~0.1 s)                       -- against `--baseline`, or against
     the previous run when `--baseline prev`. Writes a difference image plus a
     per-view mean-absolute-difference number, so "did my change do anything" is
     a value, not an impression.

Exit code: 0 when preflight passes and every view rendered; 1 on any preflight
ERROR or render failure; 2 on a diff above `--max-diff`. So it can be a hook.

Three things that were added so the loop works on a fresh clone and cannot be
forgotten:

  --baseline ref   diffs against `tests/render-baselines/<name>/`, a render that
                   IS committed (640x360, right+left, 8spp). The record decides
                   the resolution, so the comparison is never a size mismatch
                   the user did not ask for. `--record-ref` writes a new one.
  --hook           the pre-commit gate. Runs the `--no-render` path over only the
                   asset folders the staged change touched; silent when nothing
                   asset-shaped changed. `git config core.hooksPath .githooks`
                   turns it on; `CS1CRP_SKIP_ITERATE=1` bypasses it for one
                   commit. The decision itself is `hook_decision()`, which is
                   what the tests drive -- not the shell script.
  --require-deployed  as before: fail on the DEPLOYED prefab, not only the folder.

`--baseline` is not a flag you have to remember: it defaults to `auto`, which
compares against the committed reference whenever one exists (`--baseline ref`
is the same thing but fails instead of passing when one does not). That is what
makes "did this change the picture" answerable from a bare
`python tools/iterate.py ProjectFiles/<name>` on a fresh clone.

Why this shape: a port cycle is *edit a file, look at it*. The look used to be a
112 s boot, a save load, a spawn and a screenshot. This is 4.5 s and it renders
the files the importer reads, so a defect is caught before it can be imported --
and a mirrored-flank livery, the defect that actually happened, is diagnosed by
the 0.4 s check without rendering at all.
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, HERE)

# The heavy imports are guarded, and only for one reason: `--hook` runs on every
# commit in every worktree sharing this git dir, and a checkout whose tools/ is
# half-populated (no venv, a sibling module missing, a partial copy) must not
# turn `git commit` into a stack trace. A gate that cannot run says so and gets
# out of the way; every other mode re-raises immediately, so no real invocation
# silently loses numpy or the sibling tools.
_IMPORT_ERROR = None
try:
    import numpy as np

    from preflight import check as preflight_check    # noqa: E402
    import prefabcheck                               # noqa: E402
    import render as render_mod                      # noqa: E402
except Exception as _exc:                            # noqa: BLE001
    _IMPORT_ERROR = _exc

#: Owned by the emblem stage; imported lazily so a checkout without the logo
#: tools still runs every other stage (same reason as the guard above).
EMBLEM_ASSETS = ("GOMP36PH", "GO_MP36PH", "GOMP36PHCoach", "GOMP36PHCab",
                 "GOMP36PHBikeCoach")

OUT = os.path.join(REPO, "out")

# The committed reference renders. One record, one resolution: a diff against a
# different resolution is a size mismatch and iterate fails on it rather than
# reporting mean 0.0 (see tests/test_offline_loop.py), so `--baseline ref`
# renders at exactly these settings instead of the CLI defaults.
REF_DIR = os.path.join(REPO, "tests", "render-baselines")
REF_MANIFEST = os.path.join(REF_DIR, "manifest.json")
REF_VIEWS = "right,left"
REF_RES = "640x360"
REF_SAMPLES = 8
REF_ENGINE = "EEVEE"


# --------------------------------------------------------------------------
# committed reference renders (--baseline ref / --record-ref)
# --------------------------------------------------------------------------
def load_ref_manifest(path: str = REF_MANIFEST) -> dict:
    """The committed reference manifest, or an empty one if it is not there."""
    if not os.path.exists(path):
        return {"assets": {}}
    with open(path, encoding="utf-8") as fh:
        man = json.load(fh)
    man.setdefault("assets", {})
    return man


def ref_entry(name: str, manifest_path: str = REF_MANIFEST):
    """The manifest entry for one asset, or None. Pure lookup -- no rendering."""
    return load_ref_manifest(manifest_path)["assets"].get(name)


def ref_baseline_dir(name: str, manifest_path: str = REF_MANIFEST,
                     repo: str = REPO) -> str:
    """The committed reference render directory for one asset.

    `dir` in the manifest is repo-relative; `repo` exists so a test can point at
    a temporary manifest without touching the real tree.
    """
    entry = ref_entry(name, manifest_path)
    rel = (entry or {}).get("dir") or f"tests/render-baselines/{name}"
    return os.path.join(repo, rel)


def _sha256(path: str) -> str:
    import hashlib
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _optimize_png(src: str, dst: str) -> None:
    """Write `src` to `dst` as a lossless, maximally-compressed PNG (same pixels)."""
    from PIL import Image
    with Image.open(src) as im:
        (im if im.mode == "RGB" else im.convert("RGB")).save(
            dst, "PNG", optimize=True, compress_level=9)


def record_reference(asset_dir: str, manifest_path: str = REF_MANIFEST,
                     views: str = REF_VIEWS, res: str = REF_RES,
                     samples: int = REF_SAMPLES) -> dict:
    """Render one asset at the reference settings and commit the PNGs to the tree.

    Renders into a scratch directory first and copies only the PNGs across, so a
    failed render cannot leave a half-updated baseline behind, and the render's
    own `manifest.json` (which carries absolute paths and a Blender version
    string) never lands in the tracked tree.
    """
    name = os.path.basename(os.path.normpath(asset_dir))
    tmp = os.path.join(OUT, "ref-tmp", name)
    if os.path.isdir(tmp):
        shutil.rmtree(tmp)
    man = render_mod.render(asset_dir, tmp, views, res, samples, REF_ENGINE, tag=name)
    # The reference root follows the manifest, so a test can record into a
    # temporary tree instead of the real one.
    ref_root = os.path.dirname(os.path.abspath(manifest_path))
    dest = os.path.join(ref_root, name)
    os.makedirs(dest, exist_ok=True)
    for stale in glob.glob(os.path.join(dest, "*.png")):
        os.remove(stale)
    files = {}
    for v in man["views"]:
        fn = os.path.basename(v["file"])
        dst = os.path.join(dest, fn)
        # Lossless re-encode (same pixels, smaller file: ~24% off at this size).
        # Both sides of the diff are then PNG writes of the same pixels, so an
        # unchanged asset still compares as 0.0 rather than as encoder noise.
        _optimize_png(v["file"], dst)
        files[fn] = {"bytes": os.path.getsize(dst), "sha256": _sha256(dst)}
    shutil.rmtree(tmp)
    rel = os.path.relpath(dest, REPO).replace("\\", "/")
    if rel.startswith(".."):                     # a manifest outside the repo
        rel = dest.replace("\\", "/")
    doc = load_ref_manifest(manifest_path)
    doc["assets"][name] = {
        "dir": rel, "views": [v["name"] for v in man["views"]],
        "res": res, "samples": samples, "engine": REF_ENGINE, "files": files}
    os.makedirs(os.path.dirname(manifest_path) or ".", exist_ok=True)
    with open(manifest_path, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(doc, fh, indent=2, sort_keys=True)
        fh.write("\n")
    return {"name": name, "dir": rel, "files": files, "seconds": man["seconds"]}


def verify_reference(name: str, manifest_path: str = REF_MANIFEST,
                     repo: str = REPO) -> list:
    """Problems with one committed reference AS IT IS NOW. Empty means intact.

    The manifest carries a size and a sha256 per file precisely so that a
    reference can be checked without rendering anything: if the PNG on disk is
    not the PNG the record describes, the record is stale and any diff against it
    is meaningless -- either because the reference was edited by hand, or because
    a re-record was interrupted half way. Both must be said out loud before a
    render is spent, because the failure mode otherwise is a confident
    "worst_mean 0.000" against a picture that no longer describes anything.

    Full hashes, not mtimes: mtime is reset by a checkout, so it would call every
    fresh clone stale.
    """
    entry = ref_entry(name, manifest_path)
    if entry is None:
        return [f"no committed reference for {name}"]
    d = ref_baseline_dir(name, manifest_path, repo)
    if not os.path.isdir(d):
        return [f"the record points at {entry.get('dir') or d}, which does not exist"]
    problems = []
    declared = entry.get("files") or {}
    for fn in sorted(os.listdir(d)):
        if fn.endswith(".png") and fn not in declared:
            problems.append(f"{fn} is in the reference directory but not in the record")
    for fn, meta in sorted(declared.items()):
        p = os.path.join(d, fn)
        if not os.path.isfile(p):
            problems.append(f"{fn}: recorded but missing from the reference directory")
            continue
        # Both checks, not either: a same-size edit (a recoloured pixel, a
        # re-encode) passes a size check, and the size check is the one a reader
        # assumes is sufficient.
        size = os.path.getsize(p)
        if size != meta.get("bytes"):
            problems.append(f"{fn}: {size} bytes on disk, {meta.get('bytes')} in the record")
        if meta.get("sha256") and _sha256(p) != meta["sha256"]:
            problems.append(f"{fn}: content does not match the recorded sha256")
    return problems


def resolve_ref_settings(name: str, views=None, res=None, samples=None,
                         manifest_path: str = REF_MANIFEST, repo: str = REPO) -> dict:
    """What `--baseline ref` implies for one asset: directory, views, res, samples.

    The committed reference fixes res/views/samples, so a reference diff renders
    at exactly those settings. That is the whole point: a diff against a
    different resolution is a size mismatch, and iterate correctly fails on it
    rather than reporting mean 0.0 -- but it must never be a mismatch the caller
    did not ask for. Explicit arguments still win, so `--record-ref`-style
    re-rendering at another size stays possible.

    Returns None when the asset has no committed reference.
    """
    entry = ref_entry(name, manifest_path)
    if entry is None:
        return None
    return {
        "name": name,
        "dir": ref_baseline_dir(name, manifest_path, repo),
        "views": views or ",".join(entry.get("views") or REF_VIEWS.split(",")),
        "res": res or entry.get("res") or REF_RES,
        "samples": samples or entry.get("samples") or REF_SAMPLES,
    }


# --------------------------------------------------------------------------
# the pre-commit gate (--hook) -- the decision is a function so it is testable
# --------------------------------------------------------------------------
_NO_BYPASS = ("", "0", "false", "no", "off")


def hook_decision(staged_paths, env=None, repo: str = REPO) -> dict:
    """Decide whether the pre-commit gate must run, and on which asset folders.

    The rules are deliberately narrow, because a hook that fires on a docs commit
    is a hook people turn off:

      * `CS1CRP_SKIP_ITERATE` set to anything but 0/false/no/off bypasses it;
      * only `ProjectFiles/<name>/...` and `ports/<name>.*` changes count;
      * a `ProjectFiles/<name>/...` path maps to `ProjectFiles/<name>` whenever
        that folder still exists on disk -- including when the staged change
        DELETED `<name>.fbx`, which preflight must be allowed to report as a
        missing main FBX. A path whose folder is gone entirely (the asset was
        retired) is skipped, because there is nothing left to check;
      * a `ports/<name>.rig.json` (or .state/.verify) maps to the same-named
        asset folder, because the rig JSON is what produces the FBX; it is
        skipped when no such folder exists."

    Returns {"run", "bypass", "assets", "reason", "skipped"}. `assets` is a
    sorted list of names; the caller resolves them under `ProjectFiles/`.
    """
    env = os.environ if env is None else env
    bypass = str(env.get("CS1CRP_SKIP_ITERATE", "")).strip().lower()
    if bypass not in _NO_BYPASS:
        return {"run": False, "bypass": True, "assets": [], "skipped": [],
                "reason": "CS1CRP_SKIP_ITERATE is set"}

    assets, skipped = set(), []
    for raw in staged_paths:
        p = str(raw).replace("\\", "/").strip()
        while p.startswith("./"):
            p = p[2:]
        parts = p.split("/")
        name = None
        if len(parts) >= 3 and parts[0] == "ProjectFiles":
            name = parts[1]
        elif len(parts) >= 2 and parts[0] == "ports":
            name = parts[1].split(".")[0]
        if name is None:
            continue                      # docs, tools, tests: not asset-shaped
        folder = os.path.join(repo, "ProjectFiles", name)
        if os.path.isdir(folder):
            assets.add(name)
        else:
            # A retired asset folder, or a path that only looks like one. Naming
            # it is cheaper than explaining why a commit went unchecked.
            skipped.append(p)

    if not assets:
        reason = "no asset folder changed"
        if skipped:
            reason += f" (nothing to preflight for {', '.join(sorted(skipped))})"
        return {"run": False, "bypass": False, "assets": [], "skipped": skipped,
                "reason": reason}
    return {"run": True, "bypass": False, "assets": sorted(assets),
            "skipped": skipped,
            "reason": f"{len(assets)} asset folder(s) changed"}


def git_staged_paths(repo: str = REPO) -> list:
    """Paths staged for commit, relative to the repo root (empty on any error).

    Deletions are included on purpose: staging the removal of an asset's `.fbx`
    is exactly the change the gate must judge, rather than reading as "no asset
    changed" because the file is no longer there.
    """
    import subprocess
    try:
        proc = subprocess.run(["git", "diff", "--cached", "--name-only"],
                              cwd=repo, capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return []
    if proc.returncode != 0:
        return []
    return [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()]


def run_hook(repo: str = REPO, env=None, staged=None) -> int:
    """The pre-commit gate. Quiet on success; names the failing asset on failure.

    A gate that cannot run is not a failed commit. Anything unexpected -- the
    tool half-imported, a preflight that raises on a malformed folder, git
    refusing `diff --cached` -- is printed as a one-line skip and exits 0, because
    the alternative is a stack trace in the middle of someone's commit and
    `git commit --no-verify` as the only way out. The message names what was NOT
    checked, so a silent pass is not on offer either.
    """
    env = os.environ if env is None else env
    staged = git_staged_paths(repo) if staged is None else staged
    d = hook_decision(staged, env, repo=repo)
    if d["bypass"]:
        print("iterate hook: skipped (CS1CRP_SKIP_ITERATE is set)", file=sys.stderr)
        return 0
    if not d["run"]:
        return 0
    if _IMPORT_ERROR is not None:
        print(f"pre-commit: the iterate gate cannot run here ({_IMPORT_ERROR}) "
              f"-- skipping it; {', '.join(d['assets'])} was NOT checked",
              file=sys.stderr)
        return 0
    bad = []
    for name in d["assets"]:
        try:
            r = iterate(os.path.join(repo, "ProjectFiles", name), do_render=False, tag=name)
        except Exception as exc:                     # noqa: BLE001
            print(f"pre-commit: could not preflight {name} ({exc}) -- skipping it",
                  file=sys.stderr)
            continue
        if not r["ok"]:
            bad.append(r)
    if not bad:
        return 0
    print("pre-commit: the staged asset change does not preflight.", file=sys.stderr)
    for r in bad:
        rel = os.path.relpath(r["asset"], repo).replace("\\", "/")
        print(f"pre-commit: FAIL {r['name']}  ({rel})", file=sys.stderr)
        for f in r["preflight"]["findings"]:
            if f["level"] != "INFO":
                print(f"  {f['level']:5s} {f['code']:22s} {f['message']}", file=sys.stderr)
        for stage, s in r["stages"].items():
            if not s["ok"]:
                print(f"  stage {stage} FAILED: {s.get('error', s)}", file=sys.stderr)
    print("pre-commit: fix the folder, or bypass once with CS1CRP_SKIP_ITERATE=1",
          file=sys.stderr)
    return 1


def _diff(a_path: str, b_path: str):
    """Mean absolute difference between two PNGs, plus a saved difference image."""
    from PIL import Image
    a = Image.open(a_path).convert("RGB")
    b = Image.open(b_path).convert("RGB")
    if a.size != b.size:
        return {"error": f"size mismatch {a.size} vs {b.size}"}, None
    na = np.asarray(a, dtype=np.int16)
    nb = np.asarray(b, dtype=np.int16)
    d = np.abs(na - nb)
    # A per-pixel difference image, amplified 4x so a subtle shift is visible.
    vis = np.clip(d * 4, 0, 255).astype(np.uint8)
    pct = float((d.max(axis=2) > 8).mean() * 100.0)
    return {"mean": round(float(d.mean()), 3), "max": int(d.max()),
            "changed_pct": round(pct, 2)}, vis


def iterate(asset_dir: str, views=None, res=None, samples=None, engine="EEVEE",
            baseline=None, do_render=True, tag=None, throttle=0.5,
            require_deployed=False, ref_manifest=None):
    name = tag or os.path.basename(os.path.normpath(asset_dir))
    report = {"asset": os.path.abspath(asset_dir), "name": name, "ok": True,
              "stages": {}, "diff": {}, "diffs": []}

    # `--baseline` defaults to `auto`: compare against the committed reference
    # when there is one. A remembered flag is a flag half the runs forget, and the
    # whole point of committing the references was that a bare `iterate <folder>`
    # on a fresh clone could answer "did this change the picture".
    #
    # `auto` and `ref` differ only in what an ABSENT reference means: `ref` fails
    # (you asked for a comparison and cannot have one), `auto` says so and carries
    # on with the preflight/render verdict (a folder being authored has no
    # reference yet, and must not be told it is broken).
    #
    # Both must compare like with like. The committed reference fixes res, views
    # and samples, so take them from the record rather than from the CLI defaults:
    # otherwise the first run on a clean checkout fails on a size mismatch the
    # user never asked for. Explicit --views/--res still win, which is what you
    # want when you are deliberately re-recording.
    mode = "auto" if baseline is None else baseline
    report["baseline_mode"] = mode
    if mode in ("auto", "ref"):
        ref = resolve_ref_settings(name, views, res, samples,
                                   manifest_path=ref_manifest or REF_MANIFEST)
        if ref is None:
            detail = (f"no committed reference render for {name!r} in "
                      f"{os.path.relpath(REF_MANIFEST, REPO).replace(chr(92), '/')} "
                      f"-- record one with --record-ref {name}")
            if mode == "ref":
                report["ok"] = False
                report["stages"]["diff"] = {"ok": False, "error": detail}
                return report
            report["baseline_note"] = detail + " (--baseline auto: reported, not failed)"
            baseline = None
        else:
            # A stale reference is a failure in BOTH modes: `auto` exists so the
            # comparison is trustworthy by default, and diffing against a picture
            # that no longer matches its own record is the opposite of that.
            stale = verify_reference(name, manifest_path=ref_manifest or REF_MANIFEST)
            if stale:
                report["ok"] = False
                report["stages"]["diff"] = {
                    "ok": False,
                    "error": (f"the committed reference for {name!r} is stale -- "
                              + "; ".join(stale)
                              + f". Re-record it with --record-ref {name}")}
                return report
            views, res, samples = ref["views"], ref["res"], ref["samples"]
            baseline = ref["dir"]
            report["baseline_ref"] = os.path.relpath(baseline, REPO).replace("\\", "/")
    elif mode == "none":
        baseline = None
    res = res or "1920x1080"
    samples = samples or 16

    # --- stage 1: preflight (cheap, and the only stage that runs without Blender)
    rep = preflight_check(asset_dir)
    report["preflight"] = rep.as_dict()
    report["stages"]["preflight"] = {"ok": rep.ok, "errors": len(rep.errors),
                                     "warnings": len(rep.warnings)}
    if not rep.ok:
        report["ok"] = False
        return report                        # do not spend a render on a broken folder

    # --- stage 1b: the DEPLOYED prefab, if this asset has been imported.
    # preflight only ever reads the folder; a folder can be perfect and the game
    # can still be running a rig with every bone untyped or a LOD2 the importer
    # never took. That is milliseconds of regex, so it runs on every iteration.
    # Skipped (not failed) when the asset has not been imported yet -- "never
    # imported" is a legal state for a folder being authored.
    # It is REPORTED by default and FATAL only with --require-deployed, because
    # this tool's job is to judge a folder you may not have imported yet: an
    # asset under active authoring is routinely behind what the game last loaded,
    # and failing the render for that would train the reader to skip the stage.
    # A release gate passes --require-deployed and gets a non-zero exit.
    try:
        pf_rep = prefabcheck.check(name, asset_dir=asset_dir)
        report["prefabcheck"] = pf_rep.as_dict()
        report["stages"]["prefabcheck"] = {
            "ok": pf_rep.ok, "errors": len(pf_rep.errors),
            "warnings": len(pf_rep.warnings), "fatal": bool(require_deployed)}
        if require_deployed and not pf_rep.ok:
            report["ok"] = False
            return report
    except Exception as exc:                 # noqa: BLE001
        if require_deployed:
            report["ok"] = False
            report["stages"]["prefabcheck"] = {"ok": False, "error": str(exc)}
            return report
        report["stages"]["prefabcheck"] = {"ok": None, "skipped": str(exc)}

    # --- stage 1c: the emblem, for the members that carry one.
    #
    # This exists because of a MEASURED false pass. Flipping only the logo
    # rectangle (228,698)-(1010,861) of GOMP36PH's 1024x1024 BaseColor -- which
    # mirrors both glyphs and is the exact defect this lane is about -- still
    # exited 0 through `--baseline ref --require-deployed`: two glyphs are 0.68 %
    # of a flank render, so the whole-frame mean moved 0.418 against a 0.5
    # threshold. The diff is a whole-frame average and cannot see a defect that
    # is 0.68 % of the frame.
    #
    # The emblem stage does not average. It renders ONLY the logo faces, cuts the
    # mask to the emblem, and asks which glyph is on which side -- so it is right
    # about the thing the average is blind to, in 0.1 s and with no Blender. On
    # the same asset it reads +0.466 unflipped for the repaired atlas and -0.687
    # reflected for the island-only flip.
    #
    # Reject structural reflections or disagreement. The release gate must
    # also fail if either flank could not be judged.
    if name in EMBLEM_ASSETS:
        try:
            import logo_mirror
            verdicts = {v: logo_mirror.classify_asset(asset_dir, name, v)
                        for v in ("right", "left")}
            report["emblem"] = {v: {"verdict": r["verdict"],
                                    "template": r.get("template_verdict"),
                                    "structural": r["structural"]["verdict"],
                                    "score": r["structural"].get("score"),
                                    "disagree": bool(r.get("disagree")),
                                    "ink": r.get("ink")}
                               for v, r in verdicts.items()}
            bad = [v for v, r in verdicts.items()
                   if r["structural"]["verdict"] == "reflected"]
            disagree = [v for v, r in verdicts.items() if r.get("disagree")]
            uncertain = [v for v, r in verdicts.items()
                         if r["structural"]["verdict"] == "uncertain"]
            failed = bool(bad or disagree or (require_deployed and uncertain))
            report["stages"]["emblem"] = {
                "ok": not failed, "reflected": bad, "uncertain": uncertain,
                "disagree": disagree,
                "worst_score": min((r["structural"].get("score") or 0.0)
                                   for r in verdicts.values())}
            if failed:
                report["ok"] = False
                return report
        except Exception as exc:                 # noqa: BLE001
            if require_deployed:
                report["ok"] = False
                report["stages"]["emblem"] = {"ok": False, "error": str(exc)}
                return report
            report["stages"]["emblem"] = {"ok": None, "skipped": str(exc)}

    if not do_render:
        return report

    # --- stage 2: render
    try:
        man = render_mod.render(asset_dir, os.path.join(OUT, "render", name), views,
                                res, samples, engine, tag=name)
    except (RuntimeError, SystemExit) as exc:
        report["ok"] = False
        report["stages"]["render"] = {"ok": False, "error": str(exc)}
        return report
    report["render"] = man
    report["stages"]["render"] = {"ok": True, "seconds": man["seconds"],
                                  "views": [v["name"] for v in man["views"]]}

    # --- stage 3: diff
    base = None
    if baseline == "prev":
        # `out/render/<name>.prev` is the copy the previous run left behind.
        prev = os.path.join(OUT, "render", f"{name}.prev")
        base = prev if os.path.isdir(prev) else None
        report["baseline"] = "prev" if base else None
    elif baseline:
        base = os.path.abspath(baseline)
        report["baseline"] = base
    if base and not os.path.isdir(base):
        report["ok"] = False
        report["stages"]["diff"] = {"ok": False, "error": f"no baseline directory at {base}"}
        return report
    if base:
        worst = 0.0
        # A diff that COULD NOT RUN is a failure, not a pass. `_diff` reports a
        # size mismatch as {"error": ...} with no mean, and a missing baseline
        # view simply is not there; both used to fall through to mean 0.0, i.e.
        # "identical" -- the exit code claimed the two images matched when they
        # had never been compared. That is the one thing this command must never
        # say, because the exit code IS the verdict.
        problems = []
        for v in man["views"]:
            cand = os.path.join(base, os.path.basename(v["file"]))
            if not os.path.exists(cand):
                problems.append(f"{v['name']}: no baseline image at {cand}")
                continue
            stats, vis = _diff(cand, v["file"])
            if vis is not None:
                p = os.path.join(os.path.dirname(v["file"]), "diff_" + os.path.basename(v["file"]))
                from PIL import Image
                Image.fromarray(vis).save(p)
                stats["diff_image"] = p
            stats["view"] = v["name"]
            report["diffs"].append(stats)
            if "error" in stats:
                problems.append(f"{v['name']}: {stats['error']}")
                continue
            worst = max(worst, stats["mean"])
        report["diff"]["worst_mean"] = round(worst, 3)
        if problems:
            # Pass --res/--views that match the baseline, or re-record it.
            report["ok"] = False
            report["stages"]["diff"] = {"ok": False, "worst_mean": round(worst, 3),
                                        "error": "; ".join(problems)}
        elif worst > throttle:
            report["ok"] = False
            report["stages"]["diff"] = {"ok": False, "worst_mean": round(worst, 3),
                                        "throttle": throttle}
        else:
            report["stages"]["diff"] = {"ok": True, "worst_mean": round(worst, 3)}

    # Leave the run behind as the next `--baseline prev`.
    prev = os.path.join(OUT, "render", f"{name}.prev")
    cur = os.path.join(OUT, "render", name)
    if os.path.isdir(prev):
        shutil.rmtree(prev)
    shutil.copytree(cur, prev)
    return report


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("assetDirs", nargs="*")
    ap.add_argument("--all", action="store_true", help="every ProjectFiles/* folder")
    ap.add_argument("--views", default=None)
    ap.add_argument("--res", default=None,
                    help="default 1920x1080; with --baseline auto/ref, the reference's own")
    ap.add_argument("--samples", type=int, default=None,
                    help="default 16; with --baseline auto/ref, the reference's own")
    ap.add_argument("--engine", default="EEVEE", choices=["EEVEE", "CYCLES"])
    ap.add_argument("--baseline", default="auto",
                    help="default 'auto' -- compare against the committed reference "
                         "in tests/render-baselines/ when one exists; also 'ref' "
                         "(same, but FAIL when there is none), 'prev' for the "
                         "previous run, 'none' to skip the comparison, or a directory")
    ap.add_argument("--no-render", action="store_true")
    ap.add_argument("--max-diff", type=float, default=0.5,
                    help="fail when a view's mean absolute difference exceeds this")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--require-deployed", action="store_true",
                    help="fail on a defect in the prefab the game actually loaded, "
                         "not only in the folder (release gate)")
    ap.add_argument("--hook", action="store_true",
                    help="the pre-commit gate: preflight only the asset folders this "
                         "commit touches, silent on success")
    ap.add_argument("--record-ref", action="store_true",
                    help="render the committed reference images for the named assets "
                         "and write tests/render-baselines/manifest.json")
    a = ap.parse_args(argv)

    if a.hook:
        return run_hook()
    if _IMPORT_ERROR is not None:
        # The guard above exists for the gate only. A real invocation has to fail
        # loudly WITH THE ORIGINAL ERROR: without this it would die later with a
        # `NameError: name 'preflight_check' is not defined` from whichever line
        # touched an unbound name first, which names the symptom and hides the
        # cause (numpy missing, say). Making the re-raise explicit is also what
        # keeps `--hook`'s tolerance from leaking into every other mode.
        raise _IMPORT_ERROR

    targets = list(a.assetDirs)
    if a.all:
        targets += sorted(d for d in glob.glob(os.path.join(REPO, "ProjectFiles", "*"))
                          if os.path.isdir(d) and os.path.exists(
                              os.path.join(d, os.path.basename(d) + ".fbx")))
    if not targets:
        ap.error("name an asset folder, or pass --all")

    if a.record_ref:
        # Recording is a deliberate, per-asset act: one asset failing preflight
        # must not stop the others, but it must not be recorded either.
        # A reference is a snapshot, not a release gate: recording one for an
        # asset that currently fails preflight is allowed (some folders, like the
        # retired GO_MP36PH, fail by design) but it is said out loud, because a
        # baseline recorded from a broken folder pins the defect as "expected".
        rc = 0
        for t in targets:
            name = os.path.basename(os.path.normpath(t))
            pre = preflight_check(t)
            if not pre.ok:
                print(f"record-ref: WARNING {name} fails preflight "
                      f"({len(pre.errors)}E); recording it anyway -- the reference "
                      f"will describe a broken folder", file=sys.stderr)
            rec = record_reference(t)
            print(f"record-ref: {name} -> {rec['dir']}  "
                  f"{sum(f['bytes'] for f in rec['files'].values()):,} B  "
                  f"{len(rec['files'])} views @{REF_RES}  {rec['seconds']:.2f}s")
        return rc

    rc = 0
    reports = []
    for t in targets:
        r = iterate(t, a.views, a.res, a.samples, a.engine, a.baseline,
                    not a.no_render, throttle=a.max_diff,
                    require_deployed=a.require_deployed)
        reports.append(r)
        if not r["ok"]:
            rc = 2 if r.get("diff", {}).get("worst_mean", 0) > a.max_diff else 1
        if a.json:
            continue
        # A report can stop before preflight (a stale reference is decided from
        # the manifest alone, which is why it costs no render). Printing
        # `r["preflight"]` unconditionally made that path a KeyError in the middle
        # of the CLI -- raised by a stale baseline, i.e. exactly the case the
        # message was written for.
        pf = r.get("preflight")
        print(f"{'PASS' if r['ok'] else 'FAIL'}  {r['name']}  ", end="")
        if pf is None:
            print("preflight skipped", end="")
        else:
            print(f"preflight {pf['errors']}E/{pf['warnings']}W", end="")
        if "render" in r:
            print(f"  render {r['render']['seconds']:.2f}s "
                  f"{len(r['render']['views'])} views {r['render']['res']}", end="")
        if r.get("diff", {}).get("worst_mean") is not None:
            who = r.get("baseline_ref") or os.path.basename(str(r.get("baseline", "")))
            print(f"  diff {r['diff']['worst_mean']:.3f} vs {who}", end="")
        print()
        if r.get("baseline_note"):
            # `--baseline auto` on an asset with no committed reference: say so per
            # asset rather than once at the top, because `--all` is where the
            # difference matters.
            print(f"  NOTE  {r['baseline_note']}")
        for f in (pf or {}).get("findings", []):
            if f["level"] == "INFO":
                continue
            print(f"  {f['level']:5s} {f['code']:22s} {f['message']}")
        pc = r.get("prefabcheck")
        if pc:
            for f in pc["findings"]:
                if f["level"] == "INFO":
                    continue
                print(f"  {f['level']:5s} {f['code']:22s} {f['message']}")
        if not r["ok"]:
            for stage, s in r["stages"].items():
                if not s["ok"]:
                    print(f"  stage {stage} FAILED: {s.get('error', s)}")
    if a.json:
        print(json.dumps(reports if len(reports) > 1 else reports[0], indent=2))
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
