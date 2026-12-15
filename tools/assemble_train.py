"""
Assemble the real MP36 / Bombardier `.cok` from the dumped CS1 asset.

Reads the decoded CS1 package, the conformed meshes and the synthesised CS2
textures, and writes a `.cok` whose prefab graph matches the shipping
`MetroRusichx5` reference exactly in structure:

    MultipleUnitTrainFrontPrefab          (the whole consist)
      m_Meshes -> RenderPrefab (head LOD0) -> LodProperties -> LOD1
      m_Carriages -> MultipleUnitTrainCarPrefab (coach) -> RenderPrefab chain

Car counts come from CS1's own data, not from the pack name: the CS1
`VehicleInfo.m_trailers` list on the head names one trailer per coupled vehicle,
so `1 + len(m_trailers)` is the consist length.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import build_cs2_train as B
import cok
import cs2fmt
import crp
import decode
import tocs2
from typeindex import TypeIndex

REPO = Path(__file__).resolve().parent.parent
CS1_DIR = Path(r"C:\Users\dev01\Downloads\New folder\steamapps\workshop\content\255710\1757945945")
CS2_SRC = REPO / "out" / "cs2src"
OUT_PATH = REPO / "out" / "MP36PH_Bombardier.cok"
ROOT_PATH = "ProjectFiles"


def read_cs1_vehicle(name: str = "GO MP36 Classic 8-Car.crp") -> dict:
    """Pull the head `VehicleInfo` and the material/mesh checksum map out of CS1."""
    index = TypeIndex.load(REPO / "cs1types.json")
    package = crp.CrpPackage.from_file(CS1_DIR / name)
    decoded = decode.decode_all(package, index)
    if decoded["failures"]:
        raise SystemExit(f"CS1 decode failed: {decoded['failures']}")

    head = None
    for asset in decoded["decoded"].values():
        if not isinstance(asset, B_bound := __import__("body").DecodedAsset):
            continue
        body = asset.body
        if getattr(body, "kind", None) != "GameObject":
            continue
        comp = body.find_component("VehicleInfo")
        if comp and isinstance(comp.data, dict) and comp.data.get("m_trailers"):
            head = comp.data
            break
    if head is None:
        raise SystemExit("no VehicleInfo with m_trailers found")

    # CS1 trailer entries are (prefabName, probability, invertProbability); the
    # name minus its trailing digit groups them into unique carriage types.
    trailers = [t["values"][0] for t in head["m_trailers"]]
    return {"info": head, "trailers": trailers, "package": package}


def main() -> int:
    data = read_cs1_vehicle()
    info = data["info"]
    trailers = data["trailers"]
    # 1 = EnergyTypes.Fuel: the MP36PH-3C is a diesel and CS1's VehicleInfo
    # carries no energy field, so the caller supplies it. See
    # docs/MP36PH-PHYSICS.md.
    spec = B.cs1_vehicle_to_spec("MP36PH_Bombardier", info, energy_type=1)
    print(f"CS1 head: maxSpeed {info['m_maxSpeed']} m/s -> {spec.max_speed} km/h, "
          f"accel {spec.acceleration}, braking {spec.braking}")
    print(f"CS1 trailers ({len(trailers)}): {trailers}")

    # Ids are per (stem, extension) because `.Geometry` and `.Surface` of the same
    # stem are DIFFERENT assets. Keying only by stem silently gives them one cid,
    # so the two files collide in the package and the loader resolves one of them
    # to the other.
    ids: dict[tuple[str, str], str] = {}
    assets = {}

    def put(stem: str, ext: str, payload) -> None:
        ext = ext if ext.startswith(".") else "." + ext
        ids[(stem, ext)] = cok.asset_cid(ROOT_PATH, stem, ext)
        assets[stem + ext] = payload

    def cid(stem: str, ext: str) -> str:
        return ids[(stem, ext if ext.startswith(".") else "." + ext)]

    # ---- geometry: loco (MP36PH) and coach (Bombardier), each LOD0 + LOD1 ----
    parts = {
        # CS1 shipped no real loco LOD, and Loco_LOD1.obj is a byte-identical
        # duplicate of LOD0, so it is declared absent (None) rather than faked:
        # a same-triangle "LOD" only doubles the package size.
        "MP36PH_Bombardier_Loco":      ("Loco_LOD0.obj", None),
        "MP36PH_Bombardier_Coach":     ("Coach_LOD0.obj", "Coach_LOD1.obj"),
    }
    for stem, (lod0_name, lod1_name) in parts.items():
        lod0 = B.read_obj(CS2_SRC / lod0_name)
        lod1 = B.read_obj(CS2_SRC / lod1_name) if lod1_name else None
        for suffix, mesh in (("", lod0), ("_LOD1", lod1)):
            if mesh is None:
                continue
            name = stem + suffix
            geo = B.build_geometry(mesh)
            put(name, ".Geometry", geo)
            print(f"  {name}: {len(mesh.vertices)}v {len(mesh.triangles)}tris {len(geo)} bytes")

    # ---- surfaces: one per texture set, sharing nothing for now ------------
    texture_dirs = {
        "MP36PH_Bombardier_Loco":  REPO / "out" / "cs2_tex",
        "MP36PH_Bombardier_Coach": REPO / "out" / "cs2_tex_coach",
    }
    for stem, tex_dir in texture_dirs.items():
        if not tex_dir.is_dir():
            print(f"  ! no synthesised textures for {stem} ({tex_dir})")
            continue
        slot_ids = {}
        for slot, suffix in (("_BaseColorMap", "BaseColor"), ("_NormalMap", "Normal"),
                             ("_MaskMap", "MaskMap")):
            src = tex_dir / f"{suffix}.png"
            if not src.is_file():
                rej = list(tex_dir.glob(f"*_{suffix}.png"))
                src = rej[0] if rej else None
            if src is None:
                continue
            name = f"{stem}_{suffix}"
            put(name, ".Texture", src.read_bytes())
            slot_ids[slot] = cid(name, ".Texture")
        surface = B.build_surface(0, {"_Glossiness": 0.55}, slot_ids)
        put(stem, ".Surface", surface)
        print(f"  {stem}.Surface: {len(surface)} B, slots={sorted(slot_ids)}")

    # ---- prefabs ----------------------------------------------------------
    # RenderPrefab text is built by hand because the dialect (positional members,
    # $fstrref, $rlength) cannot be produced by json.dumps. Only the fields a
    # vehicle actually needs are emitted; everything else takes its C# default.
    def render_prefab(name: str, geo: str, surface: str, lod_cids: list,
                      mesh: B.MeshSource) -> str:
        low, high = B._bounds(mesh.vertices)
        lod_block = ""
        if lod_cids:
            lod_block = (
                ',\n"components": {\n"$id": 1,\n'
                '"$type": "1|System.Collections.Generic.List`1[[Game.Prefabs.ComponentBase, Game]], mscorlib",\n'
                '"$rlength": 1,\n"$rcontent": [\n{\n"$id": 2,\n'
                '"$type": "2|Game.Prefabs.LodProperties, Game",\n"name": "LodProperties",\n'
                '"active": true,\n"m_Bias": 0,\n"m_ShadowBias": 0,\n'
                '"m_LodMeshes": {\n"$id": 3,\n'
                '"$type": "3|Game.Prefabs.RenderPrefab[], Game",\n'
                '"$rlength": %d,\n"$rcontent": [%s]\n}\n}\n]\n}'
                % (len(lod_cids), ", ".join('$fstrref:"CID:%s"' % c for c in lod_cids))
            )
        return (
            '{\n"$id": 0,\n"$type": "0|Game.Prefabs.RenderPrefab, Game",\n'
            '"name": "%s",\n"active": true,\n"version": 1,\n"m_prefabFormat": 0%s,\n'
            '"m_GeometryAsset": $fstrref:"CID:%s",\n'
            '"m_SurfaceAssets": {\n"$id": 4,\n'
            '"$type": "4|Colossal.IO.AssetDatabase.AssetReference`1[[Colossal.IO.AssetDatabase.SurfaceAsset, '
            'Colossal.IO.AssetDatabase, Version=0.0.0.0, Culture=neutral, PublicKeyToken=null]][], '
            'Colossal.IO.AssetDatabase",\n"$rlength": 1,\n'
            '"$rcontent": [$fstrref:"CID:%s"]\n},\n'
            '"m_Bounds": {\n"$type": "5|Colossal.Mathematics.Bounds3, Colossal.Mathematics",\n'
            '"min": {"$type": "6|Unity.Mathematics.float3, Unity.Mathematics", '
            '"x": %s, "y": %s, "z": %s},\n'
            '"max": {"$type": 6, "x": %s, "y": %s, "z": %s}\n},\n'
            '"m_SurfaceArea": 0,\n"m_IndexCount": %d,\n"m_VertexCount": %d,\n'
            '"m_MeshCount": 1,\n"m_IsImpostor": false,\n"m_ManualVTRequired": false\n}'
            % (name, lod_block, geo, surface,
               B._n(low[0]), B._n(low[1]), B._n(low[2]),
               B._n(high[0]), B._n(high[1]), B._n(high[2]),
               len(mesh.triangles) * 3, len(mesh.vertices))
        )

    # LOD1 first (it references nothing), then LOD0 pointing at it.
    for stem, (lod0_name, lod1_name) in parts.items():
        lod0 = B.read_obj(CS2_SRC / lod0_name)
        lod1 = B.read_obj(CS2_SRC / lod1_name) if lod1_name else None
        lod1_cid = None
        if lod1 is not None:
            name = stem + "_LOD1_Mesh"
            lod1_cid = cok.asset_cid(ROOT_PATH, name, ".Prefab")
            put(name, ".Prefab", render_prefab(
                stem + " LOD1 Mesh", cid(stem + "_LOD1", ".Geometry"),
                cid(stem, ".Surface"), [], lod1))
        name = stem + "_Mesh"
        put(name, ".Prefab", render_prefab(
            stem + " Mesh", cid(stem, ".Geometry"), cid(stem, ".Surface"),
            [lod1_cid] if lod1_cid else [], lod0))

    # carriage prefab (coach) and the train prefab (head).
    # The templates are bound to names first: `'a' 'b' % args` parses as
    # `'a' ('b' % args)`, so a literal followed directly by `%` is a syntax error.
    carriage_name = "MP36PH_Bombardier_Carriage"
    coach_mesh_cid = cid("MP36PH_Bombardier_Coach_Mesh", ".Prefab")
    carriage_tpl = (
        '{\n"$id": 0,\n"$type": "0|Game.Prefabs.MultipleUnitTrainCarPrefab, Game",\n'
        '"name": "%s",\n"active": true,\n"version": 1,\n"m_prefabFormat": 0,\n'
        '"m_Meshes": {\n"$id": 1,\n"$type": "1|Game.Prefabs.ObjectMeshInfo[], Game",\n'
        '"$rlength": 1,\n"$rcontent": [{\n"$id": 2,\n'
        '"$type": "2|Game.Prefabs.ObjectMeshInfo, Game",\n'
        '"m_Mesh": $fstrref:"CID:%s",\n'
        '"m_Position": {"$type": "3|Unity.Mathematics.float3, Unity.Mathematics", "x": 0, "y": 0, "z": 0},\n'
        '"m_Rotation": {"$type": "4|Unity.Mathematics.quaternion, Unity.Mathematics", 0, 0, 0, 1},\n'
        '"m_RequireState": 0,\n"m_IsPlaceholder": false\n}]\n},\n'
        '"m_Circular": false,\n"m_TrackType": %d,\n"m_EnergyType": %d,\n'
        '"m_MaxSpeed": %s,\n"m_Acceleration": %s,\n"m_Braking": %s,\n'
        '"m_Turning": {"$type": "5|Unity.Mathematics.float2, Unity.Mathematics", "x": %s, "y": %s},\n'
        '"m_BogieOffset": {"$type": 5, "x": 0, "y": 0},\n'
        '"m_AttachOffset": {"$type": 5, "x": %s, "y": %s}\n}'
    )
    put(carriage_name, ".Prefab", carriage_tpl % (
        carriage_name, coach_mesh_cid,
        spec.track_type, spec.energy_type,
        B._n(spec.max_speed), B._n(spec.acceleration), B._n(spec.braking),
        B._n(spec.turning[0]), B._n(spec.turning[1]),
        B._n(spec.attach_offset[0]), B._n(spec.attach_offset[1])))

    # m_Carriages: the coach repeated. `m_AddReversedEndCarriage` appends the
    # reversed end carriage, so len(trailers) entries yield
    # 1 (head) + len(trailers) + 1 (reversed end) vehicles in the consist.
    carriage_entries = ",\n".join(
        '{\n"$id": %d,\n"$type": "8|Game.Prefabs.MultipleUnitTrainCarriageInfo, Game",\n'
        '"m_Carriage": $fstrref:"CID:%s",\n"m_Direction": %d,\n'
        '"m_MinCount": 1,\n"m_MaxCount": 1\n}' % (10 + i, cid(carriage_name, ".Prefab"), i % 2)
        for i in range(len(trailers)))

    train_name = "MP36PH_Bombardier"
    loco_mesh_cid = cid("MP36PH_Bombardier_Loco_Mesh", ".Prefab")
    train_tpl = (
        '{\n"$id": 0,\n"$type": "0|Game.Prefabs.MultipleUnitTrainFrontPrefab, Game",\n'
        '"name": "%s",\n"active": true,\n"version": 1,\n"m_prefabFormat": 0,\n'
        '"components": {\n"$id": 1,\n'
        '"$type": "1|System.Collections.Generic.List`1[[Game.Prefabs.ComponentBase, Game]], mscorlib",\n'
        '"$rlength": 1,\n"$rcontent": [\n{\n"$id": 2,\n'
        '"$type": "2|Game.Prefabs.PublicTransport, Game",\n"name": "PublicTransport",\n'
        '"active": true,\n"m_TransportType": 8,\n"m_PassengerCapacity": %d,\n'
        '"m_Purposes": 1,\n"m_MaintenanceRange": 850\n}\n]\n},\n'
        '"m_Meshes": {\n"$id": 3,\n"$type": "3|Game.Prefabs.ObjectMeshInfo[], Game",\n'
        '"$rlength": 1,\n"$rcontent": [{\n"$id": 4,\n'
        '"$type": "4|Game.Prefabs.ObjectMeshInfo, Game",\n'
        '"m_Mesh": $fstrref:"CID:%s",\n'
        '"m_Position": {"$type": "5|Unity.Mathematics.float3, Unity.Mathematics", "x": 0, "y": 0, "z": 0},\n'
        '"m_Rotation": {"$type": "6|Unity.Mathematics.quaternion, Unity.Mathematics", 0, 0, 0, 1},\n'
        '"m_RequireState": 0,\n"m_IsPlaceholder": false\n}]\n},\n'
        '"m_Circular": false,\n"m_TrackType": %d,\n"m_EnergyType": %d,\n'
        '"m_MaxSpeed": %s,\n"m_Acceleration": %s,\n"m_Braking": %s,\n'
        '"m_Turning": {"$type": "7|Unity.Mathematics.float2, Unity.Mathematics", "x": %s, "y": %s},\n'
        '"m_BogieOffset": {"$type": 7, "x": 0, "y": 0},\n'
        '"m_AttachOffset": {"$type": 7, "x": %s, "y": %s},\n'
        '"m_MinMultipleUnitCount": 1,\n"m_MaxMultipleUnitCount": 1,\n'
        '"m_AddReversedEndCarriage": true,\n'
        '"m_Carriages": {\n"$id": 9,\n'
        '"$type": "9|Game.Prefabs.MultipleUnitTrainCarriageInfo[], Game",\n'
        '"$rlength": %d,\n"$rcontent": [\n%s\n]\n}\n}'
    )
    put(train_name, ".Prefab", train_tpl % (
        train_name, spec.passenger_capacity, loco_mesh_cid,
        spec.track_type, spec.energy_type,
        B._n(spec.max_speed), B._n(spec.acceleration), B._n(spec.braking),
        B._n(spec.turning[0]), B._n(spec.turning[1]),
        B._n(spec.attach_offset[0]), B._n(spec.attach_offset[1]),
        len(trailers), carriage_entries))

    # ---- write ------------------------------------------------------------
    package = cok.CokPackage()
    for key, payload in assets.items():
        stem, _, ext = key.rpartition(".")
        package.add_asset(stem, "." + ext, payload, cid(stem, "." + ext))
    package.add_package_deps()
    package.write(OUT_PATH)
    print(f"\nwrote {OUT_PATH} ({OUT_PATH.stat().st_size} bytes, {len(package.entries)} entries)")
    problems = package.verify()
    print("verify:", "clean" if not problems else problems)
    return 0 if not problems else 1


if __name__ == "__main__":
    raise SystemExit(main())
