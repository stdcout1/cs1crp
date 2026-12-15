#!/usr/bin/env python3
"""Render a CS2 asset folder offline, at the game's material conventions.

Why this exists
---------------
Every "does this look right?" question used to cost a game launch, a save load, a
spawn and a screenshot: a measured 111.7 s cold boot to in-city plus the spawn and
camera round-trips. A Blender render of the same asset folder answers the same
question in seconds, and it answers it about the *files that get imported* rather
than about a prefab that may or may not have been rebuilt.

What it is not
--------------
It is not the game. It cannot see the importer, the prefab, the LOD selection the
renderer picks, or the vehicle sitting on track. It answers "is the texture on the
right faces, the right way up, and in the right place" -- which is where the real
defects have been (the mirrored GO logo, the upside-down DDS livery, the smear
from an unflipped XYS map).

    python tools/render.py ProjectFiles/GOMP36PH                    # default views
    python tools/render.py ProjectFiles/GOMP36PH --views right,left
    python tools/render.py ProjectFiles/GOMCID4505 --lod 1 --views right,left,nose,tail
    python tools/render.py ProjectFiles/GOMP36PH --res 1920x1080 --samples 32
    python tools/render.py ProjectFiles/GOMP36PH --out scratch/mine --engine CYCLES

Exit code is 0 when every requested view rendered, non-zero otherwise, so it can
be the first half of `tools/iterate.py`.
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
SCRIPT = os.path.join(HERE, "blender", "cs2_render.py")

# Blender is not on PATH here (it is a plain installed app, not a shim), so find
# the newest install. `BLENDER` overrides; `cs2_asset_generate` uses the same
# convention, so a machine with both tools configured only needs one setting.
SEARCH = [
    r"C:\Program Files\Blender Foundation\Blender *\blender.exe",
    r"C:\Program Files (x86)\Steam\steamapps\common\Blender\blender.exe",
]


def find_blender() -> str:
    override = os.environ.get("BLENDER")
    if override:
        if not os.path.exists(override):
            raise SystemExit(f"BLENDER={override} does not exist")
        return override
    hits = []
    for pat in SEARCH:
        hits.extend(glob.glob(pat))
    if not hits:
        raise SystemExit("Blender not found. Set BLENDER to blender.exe, or install "
                         "it where tools/render.py can see it (searched: "
                         + "; ".join(SEARCH) + ")")

    def version_key(p):
        digits = "".join(c if c.isdigit() else "." for c in p)
        parts = [int(x) for x in digits.split(".") if x]
        return parts[:3]

    return sorted(hits, key=version_key)[-1]


def render(asset_dir: str, out_dir: str = None, views: str = None,
           res: str = "1920x1080", samples: int = 16, engine: str = "EEVEE",
           tag: str = None, blender: str = None, timeout: int = 600, lod: int = 0) -> dict:
    """Run one render. Returns {"views": [...], "stdout": str, "seconds": float}."""
    asset_dir = os.path.abspath(asset_dir)
    if lod not in (0, 1, 2):
        raise ValueError("LOD must be 0, 1 or 2")
    stem = os.path.basename(asset_dir) + (f"_LOD{lod}" if lod else "")
    if lod and not os.path.isfile(os.path.join(asset_dir, stem + ".fbx")):
        raise RuntimeError(f"missing {stem}.fbx; won't substitute the main mesh")
    name = tag or stem
    out_dir = os.path.abspath(out_dir or os.path.join(REPO, "out", "render", name))
    os.makedirs(out_dir, exist_ok=True)
    blender = blender or find_blender()
    cmd = [blender, "-b", "--python", SCRIPT, "--", asset_dir, out_dir,
           "--res", res, "--samples", str(samples), "--engine", engine, "--tag", name]
    if lod:
        cmd += ["--lod", str(lod)]
    if views is None:
        views = "right,left,front-quarter-left,top"
    expected = views.split(",")
    if not all(expected) or len(set(expected)) != len(expected):
        raise RuntimeError("expected a nonempty list of distinct views")
    cmd += ["--views", views]
    paths = [os.path.join(out_dir, f"{name}_{view}.png") for view in expected]
    before = [os.stat(p).st_mtime_ns if os.path.isfile(p) else None for p in paths]
    t0 = time.time()
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    seconds = time.time() - t0
    if proc.returncode != 0:
        tail = "\n".join((proc.stdout + proc.stderr).strip().splitlines()[-25:])
        raise RuntimeError(f"blender failed ({proc.returncode}) after {seconds:.1f}s:\n{tail}")
    out = []
    for line in proc.stdout.splitlines():
        if line.startswith("VIEW "):
            out.append(json.loads(line[5:]))
    if not out:
        raise RuntimeError("blender produced no views:\n" + proc.stdout[-2000:])
    # Blender can exit successfully after a Python exception midway through
    # the loop. A partial manifest would silently shrink the baseline diff.
    actual = [v.get("name") for v in out]
    if actual != expected:
        raise RuntimeError(f"incomplete render: expected {expected}, got {actual}")
    for v, p, previous in zip(out, paths, before):
        if v.get("mesh") != stem + ".fbx":
            raise RuntimeError(f"unexpected mesh reported for LOD{lod}")
        if v.get("file") != p or not os.path.isfile(p) or not os.path.getsize(p):
            raise RuntimeError(f"missing or unexpected image: {p}")
        if os.stat(p).st_mtime_ns == previous:
            raise RuntimeError(f"stale image: {p}")
    manifest = {"asset": asset_dir, "name": name, "lod": lod, "res": res, "samples": samples,
                "engine": engine, "seconds": round(seconds, 3), "views": out,
                "blender": blender}
    with open(os.path.join(out_dir, "manifest.json"), "w", encoding="utf-8") as fh:
        json.dump(manifest, fh, indent=2)
    return manifest


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("assetDir", help="the CS2 asset folder the importer reads")
    ap.add_argument("--out", default=None, help="output directory (default out/render/<name>)")
    ap.add_argument("--views", default=None,
                    help="comma list: right,left,nose,tail,front-quarter-right,"
                         "front-quarter-left,rear-quarter-right,rear-quarter-left,top")
    ap.add_argument("--res", default="1920x1080")
    ap.add_argument("--samples", type=int, default=16)
    ap.add_argument("--engine", default="EEVEE", choices=["EEVEE", "CYCLES"])
    ap.add_argument("--tag", default=None)
    ap.add_argument("--lod", type=int, choices=(0, 1, 2), default=0,
                    help="inspect this authored mesh with its own or shared texture slots")
    ap.add_argument("--json", action="store_true", help="print the manifest as JSON only")
    a = ap.parse_args(argv)
    try:
        man = render(a.assetDir, a.out, a.views, a.res, a.samples, a.engine, a.tag, lod=a.lod)
    except (RuntimeError, SystemExit) as exc:
        print(f"render: FAIL {exc}", file=sys.stderr)
        return 1
    if a.json:
        print(json.dumps(man, indent=2))
    else:
        print(f"render: ok  {man['seconds']:.2f}s  {len(man['views'])} views  "
              f"{man['res']}  {man['engine']}/{man['samples']}spp")
        for v in man["views"]:
            print(f"  {v['name']:20s} {os.path.relpath(v['file'], REPO)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
