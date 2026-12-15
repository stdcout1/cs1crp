"""
Dump a decoded CS1 `.crp` package to an on-disk asset tree.

Output layout (one folder per package):

    <outDir>/<PackageName>/
        manifest.json                 everything numeric/textual, in full
        meshes/<name>.obj             Wavefront OBJ + MTL, one per Unity mesh
        textures/<name>.png           every _BaseColor/_XYS/_ACI/preview as PNG
        materials/<name>.json         shader + every tagged property
        raw/<assetname>.bin           the exact payload bytes, for auditing

Why OBJ and not FBX
-------------------
CS2's FBX ingestion is what `cs2_asset_conform` and the Asset Importer expect, and
Blender reads OBJ natively with no plugin. The OBJ is the intermediate: it is what
carries the geometry out of the .crp in a form that can be *verified* (text, diffable,
re-readable) before any binary FBX conversion. `to_fbx.py`/Blender takes it from here.

Coordinate note
---------------
CS1/Unity meshes are Y-up, -Z-forward, in metres; CS2 is also Y-up in metres, so the
vertices are written through unchanged. The one thing that must be recorded is the
mesh's local transform on its GameObject, because CS1 bakes very little into the
vertex stream and a dump that ignores the transform silently collapses the LOD chain
onto itself.
"""

from __future__ import annotations

import io
import json
import os
import re
import struct
from dataclasses import dataclass
from typing import Any, Optional

import crp
import decode
import body
import dataserializer
from typeindex import TypeIndex


_SAFE = re.compile(r"[^A-Za-z0-9_.-]+")


def safe_name(name: str, limit: int = 80) -> str:
    """A file-system-safe stem that still identifies the asset."""
    stem = _SAFE.sub("_", name).strip("._-") or "asset"
    # asset names embed the 32-hex checksum; keep it, it is what ties the file to the index
    return stem[:limit]


class StemAllocator:
    """Hands out unique file stems, disambiguating by asset checksum.

    CS1 packages routinely hold several assets with the SAME name or no name at
    all: a train pack has two identically-named `MP36PH` meshes (one per car body)
    and three unnamed textures. Writing both to one path silently loses geometry
    and textures while the manifest still counts them, so every stem is claimed
    through here and a second claimant gets a checksum suffix instead.
    """

    def __init__(self, limit: int = 72) -> None:
        self._used: set[str] = set()
        self._limit = limit

    def claim(self, name: str, checksum: str = "") -> str:
        base = safe_name(name, self._limit)
        stem = base
        if stem in self._used:
            suffix = (checksum or "x")[:8]
            stem = f"{base}_{suffix}"
            n = 2
            while stem in self._used:
                stem = f"{base}_{suffix}_{n}"
                n += 1
        self._used.add(stem)
        return stem


def _to_jsonable(value: Any) -> Any:
    if isinstance(value, bytes):
        return {"__bytes__": len(value), "hex": value[:16].hex() + ("…" if len(value) > 16 else "")}
    if isinstance(value, dict):
        return {str(k): _to_jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_to_jsonable(v) for v in value]
    if hasattr(value, "__dict__") and not isinstance(value, type):
        return _to_jsonable(vars(value))
    return value


# ---------------------------------------------------------------------------
# textures
# ---------------------------------------------------------------------------


def write_texture(payload: body.TexturePayload, out_dir: str, stem: str) -> dict[str, Any]:
    """Write one decoded texture as PNG and describe what it was."""
    from PIL import Image  # local import: only the dumper needs Pillow

    info: dict[str, Any] = {
        "stem": stem,
        "forceLinear": payload.force_linear,
        "anisoLevel": payload.aniso_level,
        "encodedFormat": payload.magic,
        "encodedBytes": len(payload.data),
    }
    raw = payload.data
    if payload.is_dds:
        header = raw[4:128]
        height, width = struct.unpack("<II", header[8:16])
        mip_count = struct.unpack("<I", header[24:28])[0]
        fourcc = header[80:84]
        info.update({"width": width, "height": height, "mipCount": mip_count,
                     "fourcc": fourcc.decode("ascii", "replace")})
        image = Image.open(io.BytesIO(raw))
        # Unity uploads DDS bytes as-is with row 0 at the BOTTOM (OpenGL
        # convention), and CS1's UVs assume that. A DDS reader puts row 0 at the
        # top, so without this flip every texture is upside down against its
        # UVs: the MP36PH's livery came out on the wrong faces (white stripe on
        # the roof, GO logo smeared down the side). PNG previews are not maps
        # and are already top-down.
        image = image.transpose(Image.FLIP_TOP_BOTTOM)
        info["flippedVertically"] = True
    else:
        image = Image.open(io.BytesIO(raw))
        info.update({"width": image.width, "height": image.height})

    image = image.convert("RGBA")
    path = os.path.join(out_dir, stem + ".png")
    image.save(path)
    info["png"] = os.path.basename(path)
    info["pngSize"] = [image.width, image.height]
    return info


# ---------------------------------------------------------------------------
# meshes
# ---------------------------------------------------------------------------


def write_mesh(payload: body.MeshPayload, out_dir: str, stem: str,
               material_for_submesh: Optional[list[str]] = None) -> dict[str, Any]:
    """Write one Unity mesh as OBJ (+ .mtl referencing the dumped textures)."""
    verts = payload.vertices
    lines = [f"# {stem}",
             f"# {len(verts)} vertices, {payload.triangle_count} triangles, "
             f"{len(payload.triangles)} submeshes"]
    for v in verts:
        lines.append("v %.6f %.6f %.6f" % v)
    for uv in payload.uv:
        lines.append("vt %.6f %.6f" % uv)
    for n in payload.normals:
        lines.append("vn %.6f %.6f %.6f" % n)

    # OBJ indices are 1-based over the WHOLE file, and each face corner refers to a
    # (v, vt, vn) triple. Unity meshes share one index per attribute stream, so the
    # three indices are the same number plus one.
    start = 1
    for submesh_index, tris in enumerate(payload.triangles):
        lines.append(f"g submesh{submesh_index}")
        lines.append(f"usemtl submesh{submesh_index}")
        for i in range(0, len(tris) - 2, 3):
            a, b, c = tris[i] + start, tris[i + 1] + start, tris[i + 2] + start
            lines.append(f"f {a}/{a}/{a} {b}/{b}/{b} {c}/{c}/{c}")

    path = os.path.join(out_dir, stem + ".obj")
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("\n".join(lines) + "\n")

    materials = material_for_submesh or []
    mtl_name = stem + ".mtl"
    mtl = [f"# materials for {stem}"]
    for i in range(len(payload.triangles)):
        mtl.append(f"newmtl submesh{i}")
        if i < len(materials) and materials[i]:
            mtl.append(f"# dumped from CS1 material {materials[i]}")
        mtl.append("Kd 1.000 1.000 1.000")
        mtl.append("d 1.0")
        mtl.append("illum 2")
    with open(os.path.join(out_dir, mtl_name), "w", encoding="utf-8", newline="\n") as fh:
        fh.write("\n".join(mtl) + "\n")

    low, high = payload.bounds()
    return {
        "stem": stem,
        "obj": os.path.basename(path),
        "mtl": mtl_name,
        "vertices": len(verts),
        "triangles": payload.triangle_count,
        "submeshes": len(payload.triangles),
        "uvs": len(payload.uv),
        "normals": len(payload.normals),
        "tangents": len(payload.tangents),
        "colors": len(payload.colors),
        "boundsMin": list(low),
        "boundsMax": list(high),
        "materials": materials,
    }


# ---------------------------------------------------------------------------
# the whole package
# ---------------------------------------------------------------------------


def dump_package(path: str, out_root: str, index: TypeIndex,
                 with_raw: bool = False) -> str:
    """Dump one .crp. Returns the output folder."""
    package = crp.CrpPackage.from_file(path)
    decoded = decode.decode_all(package, index)
    if decoded["failures"]:
        raise crp.CrpError(
            f"{path}: {len(decoded['failures'])} asset(s) did not decode; "
            f"refusing to dump a partial package: {decoded['failures']}")

    name = safe_name(package.main_asset or os.path.splitext(os.path.basename(path))[0])
    out_dir = os.path.join(out_root, name)
    for sub in ("meshes", "textures", "materials", "raw"):
        os.makedirs(os.path.join(out_dir, sub), exist_ok=True)

    mesh_dir = os.path.join(out_dir, "meshes")
    tex_dir = os.path.join(out_dir, "textures")
    mat_dir = os.path.join(out_dir, "materials")
    raw_dir = os.path.join(out_dir, "raw")

    meshes: dict[str, Any] = {}
    textures: dict[str, Any] = {}
    materials: dict[str, Any] = {}
    objects: dict[str, Any] = {}
    locales: dict[str, Any] = {}
    others: dict[str, Any] = {}

    raw_stems = StemAllocator()
    mesh_stems = StemAllocator()
    tex_stems = StemAllocator()
    mat_stems = StemAllocator()

    for entry in package:
        payload = package.payload(entry)
        if with_raw:
            with open(os.path.join(raw_dir, raw_stems.claim(entry.name, entry.checksum) + ".bin"),
                      "wb") as fh:
                fh.write(payload)

        if entry.type in decode.LOCALE_ASSET_TYPES:
            locales[entry.name] = _to_jsonable(decoded["decoded"][entry.name])
            continue

        asset = decoded["decoded"][entry.name]
        display_name = asset.header_name or entry.name

        if isinstance(asset.body, body.MeshPayload):
            meshes[entry.name] = write_mesh(asset.body, mesh_dir,
                                            mesh_stems.claim(display_name, entry.checksum))
        elif isinstance(asset.body, body.TexturePayload):
            textures[entry.name] = write_texture(asset.body, tex_dir,
                                                 tex_stems.claim(display_name, entry.checksum))
        elif isinstance(asset.body, body.MaterialPayload):
            stem = mat_stems.claim(display_name, entry.checksum)
            data = {
                "shader": asset.body.shader,
                "properties": _to_jsonable(asset.body.properties),
                "textures": asset.body.texture_refs(),
                "floats": asset.body.floats(),
                "colors": _to_jsonable(asset.body.colors()),
                "vectors": {p["name"]: _to_jsonable(p["value"])
                            for p in asset.body.properties if p["kind"] == "vector"},
            }
            materials[entry.name] = data
            materials[entry.name]["stem"] = stem
            with open(os.path.join(mat_dir, stem + ".json"), "w", encoding="utf-8") as fh:
                json.dump(data, fh, indent=2)
        elif isinstance(asset.body, body.ObjectPayload) and asset.body.kind == "GameObject":
            objects[entry.name] = _to_jsonable(asset.body.data)
        else:
            others[entry.name] = {
                "type": asset.header_type,
                "kind": getattr(asset.body, "kind", None),
                "data": _to_jsonable(getattr(asset.body, "data", asset.body)),
            }

    manifest = {
        "source": os.path.abspath(path),
        "package": {
            "name": package.name,
            "mainAsset": package.main_asset,
            "version": package.version,
            "packageVersion": package.package_version,
            "authorEncrypted": package.author_encrypted,
            "assetCount": len(package),
            "dataStart": package.data_start,
        },
        "assets": [
            {"name": a.name, "type": a.type_name, "checksum": a.checksum,
             "offset": a.offset, "size": a.size}
            for a in package
        ],
        "meshes": meshes,
        "textures": textures,
        "materials": materials,
        "gameObjects": objects,
        "locales": locales,
        "otherAssets": others,
    }
    with open(os.path.join(out_dir, "manifest.json"), "w", encoding="utf-8") as fh:
        json.dump(manifest, fh, indent=2)
    return out_dir


# ---------------------------------------------------------------------------
# command line
# ---------------------------------------------------------------------------
#
# This module was a library with no `main()` for the whole life of the project,
# which meant `python tools/dump.py <crp> --out <dir>` exited 0 having written
# nothing at all -- the worst possible failure, because it looks like success.
# The CLI is appended at the end of the file rather than next to `dump_package`
# so that the line numbers cited by docs/dump/07-dds-flip.md and pinned by
# tests/test_dump_doc_c.py:386-400 stay where they are.


def main(argv=None) -> int:
    """Dump one or more .crp packages.

        python tools/dump.py <package.crp> [<package.crp> ...] [--out DIR]
                             [--index cs1types.json] [--raw] [--json]

    Exit 0 only when every named package dumped; 2 on a refused/partial package.
    """
    import argparse

    here = os.path.dirname(os.path.abspath(__file__))
    ap = argparse.ArgumentParser(prog="dump.py", description=__doc__.split("\n")[1].strip())
    ap.add_argument("packages", nargs="+", help="one or more .crp files")
    ap.add_argument("--out", default="out", help="output root (default: out)")
    ap.add_argument("--index", default=os.path.join(os.path.dirname(here), "cs1types.json"),
                    help="type index (default: <repo>/cs1types.json)")
    ap.add_argument("--raw", action="store_true", help="also keep exact payload bytes")
    ap.add_argument("--json", action="store_true", help="machine-readable result")
    args = ap.parse_args(argv)

    if not os.path.exists(args.index):
        print(f"error: no type index at {args.index}\n"
              f"       build it once: dotnet run --project tools/typeindex -- "
              f"<Cities_Data/Managed> {args.index}", file=__import__("sys").stderr)
        return 2
    index = TypeIndex.load(args.index)

    results, failed = [], 0
    for path in args.packages:
        try:
            out_dir = dump_package(path, args.out, index, with_raw=args.raw)
        except Exception as e:                                   # refuse, don't half-write
            failed += 1
            results.append({"input": path, "ok": False, "error": f"{type(e).__name__}: {e}"})
            if not args.json:
                print(f"FAIL  {os.path.basename(path)}  {type(e).__name__}: {e}")
            continue
        count = len(os.listdir(os.path.join(out_dir, "meshes")))
        results.append({"input": path, "ok": True, "out": out_dir, "meshes": count})
        if not args.json:
            print(f"OK    {os.path.basename(path)} -> {out_dir}  ({count} meshes)")

    if args.json:
        print(json.dumps({"ok": failed == 0, "packages": results}, indent=2))
    return 0 if failed == 0 else 2


if __name__ == "__main__":
    raise SystemExit(main())
