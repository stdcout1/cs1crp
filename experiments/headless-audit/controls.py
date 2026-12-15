"""One offline GO fixture. Only child process: the StockProbe DLL built in this directory.

No project test collection, boot, Game.dll execution, sockets, or writes to the two input trees.
Usage from experiments/headless-audit (build first):
    python -I -S controls.py "$CSII_MANAGEDPATH" "$CSII_USERDATAPATH/ImportedData"
"""
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import statistics
import struct
import subprocess
import sys
import tempfile
import time
import uuid

HERE = Path(__file__).resolve().parent
SOURCE = HERE.parents[1] / 'ProjectFiles' / 'GOMP36PH'
APP = HERE / 'bin' / 'Release' / 'net9.0' / 'StockProbe.dll'
SLOTS = ['GOMP36PH', 'GOMP36PH_LOD1', 'GOMP36PH_LOD2']
BONES = ['GOMP36PH_' + s for s in ('RootBone', 'BogieFront', 'BogieRear', 'WalkwayRear')]


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def reference(imported, slot):
    """Read only the engine-saved header linked by this render prefab's m_GeometryAsset CID.

    tools/cs2fmt.py:68-83,189-214: v1 header and packed mesh/submesh records. No compressed
    payload decoding here. File-name hash != CID; a sibling with a matching prefix is NOT evidence.
    """
    prefabs = list((imported / SLOTS[0]).glob(f'{slot} Mesh_*.Prefab'))
    require(len(prefabs) == 1, f'{slot}: need exactly one render prefab, got {len(prefabs)}')
    raw_prefab = prefabs[0].read_bytes()
    cids = re.findall(rb'"m_GeometryAsset"\s*:\s*\$fstrref:"CID:([0-9a-f]{32})"', raw_prefab)
    require(len(cids) == 1, f'{slot}: need exactly one m_GeometryAsset CID')
    sidecars = [p for p in imported.glob(f'{slot}_*.Geometry.cid') if p.read_bytes().strip() == cids[0]]
    require(len(sidecars) == 1, f'{slot}: expected one matching geometry sidecar')
    path = sidecars[0].with_suffix('')
    blob = path.read_bytes()
    require(struct.unpack_from('<HiI', blob) == (1, 1, 3), f'{slot}: not this v1, one mesh, meshopt+zstd fixture')
    _, _, *tail = struct.unpack_from('<QI14iIiiii', blob, 10)
    sizes = tail[:14]
    index_bytes, _, vertices, indices, submeshes = tail[14:]
    require(submeshes == 1 and index_bytes > 0 and min(sizes) >= 0 and len(blob) == 138 + index_bytes + sum(sizes),
            f'{slot}: wrong layout/length')
    start, count, first, nverts, *bounds = struct.unpack_from('<iiii6f', blob, 98)
    require((start, count, first, nverts) == (0, indices, 0, vertices), f'{slot}: unexpected submesh range')
    require(all(map(math.isfinite, bounds)) and min(bounds[3:]) > 0, f'{slot}: invalid saved bounds')
    return {'renderPrefab': prefabs[0].name, 'prefabSHA256': sha(raw_prefab), 'geometryCID': cids[0].decode(),
            'geometry': path.name, 'geometrySHA256': sha(blob), 'vertexCount': vertices, 'indexCount': indices,
            'min': [c-e for c,e in zip(bounds[:3], bounds[3:])], 'max': [c+e for c,e in zip(bounds[:3], bounds[3:])]}


def verify(data, request, source, refs):
    require(data['requestId'] == request and data['tier'] == 'retail-native-fbx-decode-only', 'stale request/tier')
    require([r['file'] for r in data['rows']] == [s + '.fbx' for s in SLOTS], 'incomplete/duplicate LOD rows')
    errors = []
    for slot, row, ref in zip(SLOTS, data['rows'], refs, strict=True):
        require(sha((source / row['file']).read_bytes()) == row['sourceSHA256'], f'{slot}: stale source digest')
        require(len(row['meshes']) == 1, f'{slot}: expected one native mesh')
        m, = row['meshes']
        require((m['vertexCount'], m['indexCount']) == (ref['vertexCount'], ref['indexCount']),
                f"{slot}: native {m['vertexCount']}/{m['indexCount']} != header {ref['vertexCount']}/{ref['indexCount']}")
        require(m['name'] == slot and m['bones'] == BONES and m['subMeshCount'] == 1, f'{slot}: wrong mesh/rig')
        diffs = [abs(a-b) for key in ('min', 'max') for a,b in zip(m[key], ref[key], strict=True)]
        require(len(diffs) == 6 and all(map(math.isfinite, diffs)), f'{slot}: invalid coordinates')
        error = max(diffs)
        require(error <= 1e-5, f'{slot}: referenced-vertex bounds differ by {error} m')
        errors.append(error)
    return errors


def invoke(managed, source, *, empty_control=False):
    # Allowlist the only process/assembly and environment used; deliberately do not inherit CSII_INSTALLATIONPATH,
    # CSII_USERDATAPATH, bridge URLs, CLR profiler/startup hooks or project-specific test boot hooks.
    env = {k: os.environ[k] for k in ('SystemRoot', 'PATH', 'TEMP', 'TMP', 'ProgramFiles', 'DOTNET_ROOT') if k in os.environ}
    request = str(uuid.uuid4())
    start = time.perf_counter()
    r = subprocess.run(['dotnet', str(APP), str(managed), str(source), request], env=env, capture_output=True,
                       text=True, timeout=15, cwd=HERE)
    wall = round((time.perf_counter() - start) * 1000, 3)
    if empty_control:
        require(r.returncode == 1 and not r.stdout.strip() and 'InvalidDataException: Empty model' in r.stderr,
                'empty source did not fail at the intended check')
        return {'result': 'rejected', 'exit': r.returncode, 'stderrFirstLine': r.stderr.splitlines()[0], 'wallMs': wall}
    require(r.returncode == 0, f'probe exited {r.returncode}: {r.stderr}')
    return json.loads(r.stdout), request, wall


def rejects(fn, message):
    try:
        fn()
    except ValueError as e:
        require(str(e).startswith(message), f'wrong reason for rejection: {e}')
        return str(e)
    raise ValueError(f'false positive: expected {message}')


def main(managed, imported):
    refs = [reference(imported, s) for s in SLOTS]
    times = []
    for _ in range(5):  # separate processes; no attempt to flush OS file cache
        data, request, ms = invoke(managed, SOURCE)
        errors = verify(data, request, SOURCE, refs)
        times.append(ms)
    empty_rows = {**data, 'rows': []}
    duplicate = {**data, 'rows': [data['rows'][0], *data['rows'][:2]]}
    controls = {'emptyResult': rejects(lambda: verify(empty_rows, request, SOURCE, refs), 'incomplete/duplicate'),
                'duplicateResult': rejects(lambda: verify(duplicate, request, SOURCE, refs), 'incomplete/duplicate'),
                'staleReceipt': rejects(lambda: verify(data, str(uuid.uuid4()), SOURCE, refs), 'stale request/tier')}
    with tempfile.TemporaryDirectory(dir=HERE) as tmp:
        copy = Path(tmp)
        for slot in SLOTS:
            shutil.copyfile(SOURCE / (slot + '.fbx'), copy / (slot + '.fbx'))
        # A real, valid FBX under the wrong LOD name; a successful decode != the expected state.
        shutil.copyfile(copy / 'GOMP36PH_LOD2.fbx', copy / 'GOMP36PH.fbx')
        bad, token, _ = invoke(managed, copy)
        controls['lod2AsLod0'] = rejects(lambda: verify(bad, token, copy, refs), 'GOMP36PH: native 580/900 != header 2378/5310')
        (copy / 'GOMP36PH.fbx').write_bytes(b'')
        controls['emptyFBX'] = invoke(managed, copy, empty_control=True)
        # A readable, same-length header with unchanged mesh/tri counts but LOD0 bounds 10 cm high.
        ref = refs[0]
        (copy / SLOTS[0]).mkdir()
        shutil.copyfile(imported / SLOTS[0] / ref['renderPrefab'], copy / SLOTS[0] / ref['renderPrefab'])
        shutil.copyfile(imported / (ref['geometry'] + '.cid'), copy / (ref['geometry'] + '.cid'))
        blob = bytearray((imported / ref['geometry']).read_bytes())
        center_y = 98 + struct.calcsize('<iiiif')
        struct.pack_into('<f', blob, center_y, struct.unpack_from('<f', blob, center_y)[0] + 0.1)
        (copy / ref['geometry']).write_bytes(blob)
        shifted = [reference(copy, SLOTS[0]), *refs[1:]]
        controls['sameCountsShiftedBounds'] = rejects(lambda: verify(data, request, SOURCE, shifted),
                                                      'GOMP36PH: referenced-vertex bounds differ')
    print(json.dumps({'fixture': 'GOMP36PH, compared to previously saved render-prefab geometry headers only',
                      'measuredAtEpoch': time.time(), 'freshProcessMs': times, 'medianFreshProcessMs': statistics.median(times),
                      'maxBoundErrorMetresByLod': errors, 'controls': controls, 'independentHeaders': refs,
                      'lastProbe': data}, indent=2, allow_nan=False))


if __name__ == '__main__':
    if len(sys.argv) != 3:
        raise SystemExit(__doc__)
    main(*[Path(a).resolve(strict=True) for a in sys.argv[1:]])
