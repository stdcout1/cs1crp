"""Offline CPU flank view of a pinned GO train member's ImportedData, not CS2 shader output.

Single bind-pose mesh/surface, near-opaque BC7-sRGB mip 0, fixed orthographic camera.
No source asset, CS2 process, mod, network, Blender process or GPU is involved.
"""
from __future__ import annotations

import argparse
import ctypes as C
import hashlib
import json
import re
import struct
import sys
from pathlib import Path
from time import perf_counter

import numpy as np
import zstandard as zstd
from PIL import Image, __version__ as pillow_version

HERE = Path(__file__).resolve().parent
COACH = 'GOMP36PHCoach'
VEHICLE = 'e7f302ba4329039870e9562ab77926c7'  # original coach probe
CAR_CLASS = 'Game.Prefabs.MultipleUnitTrainCarPrefab, Game'
# Vehicle sidecar CIDs and classes read from the four deployed .Prefabs. Never
# choose a vehicle by folder name, geometry dimensions, or first match.
GO_FAMILY = {
    'GOMP36PH': ('c9362d5d1def20bdca3330bfac855c32', 'Game.Prefabs.MultipleUnitTrainFrontPrefab, Game'),
    COACH: (VEHICLE, CAR_CLASS),
    'GOMP36PHCab': ('d0ec09583c4de25c16a6b826b3e5c5f4', CAR_CLASS),
    'GOMP36PHBikeCoach': ('512057a09b336e95dff8e0acd0a3b482', CAR_CLASS),
}
DEFAULT_LIB = Path('C:/Program Files/Blender Foundation/Blender 5.3/blender.shared/meshoptimizer.dll')
SIZE = (1200, 288)
VIEWS = {'right': 1, 'left': -1}  # deployed coordinates: eye at +/-X, +Y up
# GeometryAsset.MeshInfoHeader and SubMeshInfo (not the FBX layout)
HEADER = struct.Struct('<QI14iIiiii')
SUB = struct.Struct('<iiii6f')
HEADER_AT = 10   # ushort version, int meshCount, uint fileFlags
SUB_AT = HEADER_AT + HEADER.size
STREAM_AT = SUB_AT + SUB.size   # only a single submesh is supported
COACH_KEYWORDS = b'\xff\x01\0\0\0\x12_TANGENTSPACE_OCTO'
REFUSALS = (ValueError, OSError, KeyError, IndexError, TypeError, struct.error, zstd.ZstdError)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def prefab(data):
    """Colossal JSON-ish: accept external strings and positional numeric structs."""
    text = data.decode('utf-8')
    text = re.sub(r'\$fstrref\s*:\s*(?=")', '', text)
    num = r'-?\d+(?:\.\d+)?(?:[Ee][-+]?\d+)?'
    positional = r'\{\s*"\$type"\s*:\s*(?:"[^"{}]*"|\d+)\s*,\s*(' + num + r'(?:\s*,\s*' + num + r')+)\s*\}'
    return json.loads(re.sub(positional, r'[\1]', text))


def array(field):
    values = field['$rcontent']
    require(isinstance(values, list) and len(values) == field['$rlength'], 'inconsistent prefab array')
    return values


def one(values, label):
    require(len(values) == 1, f'expected exactly one {label}, got {len(values)}')
    return values[0]


def cid(ref):
    require(isinstance(ref, str) and re.fullmatch(r'CID:[0-9a-f]{32}', ref), f'not a CID: {ref!r}')
    return ref[4:]


class Seed:
    """Narrow scope: resolve unique .cid sidecars inside one explicit seed tree."""
    def __init__(self, root):
        self.root = root.resolve(strict=True)
        require(self.root.is_dir(), 'seed root must be a directory')
        self.index = {}
        self.inputs = {}
        for path in self.root.rglob('*.cid'):
            content = path.read_bytes()
            require(re.fullmatch(b'[0-9a-f]{32}', content), f'invalid sidecar {path}')
            self.index.setdefault(content.decode('ascii'), []).append(path.with_suffix(''))

    def get(self, role, identity, suffix):
        path = one(self.index.get(identity, []), f'{role} CID {identity} in seed')
        require(path.suffix == suffix, f'{role} CID resolved to {path.suffix}, expected {suffix}')
        require(path.resolve(strict=True).is_relative_to(self.root), 'CID target is outside seed')
        data = path.read_bytes()
        require(data, f'{role} {path.name} is empty')
        self.inputs[role] = {'path': path.relative_to(self.root).as_posix(), 'cid': identity,
                             'cid_sha256': sha(identity.encode()), 'bytes': len(data), 'sha256': sha(data)}
        return data


def surface_slots(data):
    """v1 non-VT/default surface with empty scalar/int/vector/color tables."""
    prefix = struct.pack('<HiB', 1, 0, 0) + (b'\xff' + bytes(4)) * 4 + b'\xff'
    require(data.startswith(prefix), 'not a supported plain default surface')
    count, = struct.unpack_from('<i', data, len(prefix)); off = len(prefix) + 4
    require(1 <= count <= 16, f'unsupported texture table size {count}')
    slots = {}
    for _ in range(count):
        n = data[off]; off += 1  # short .NET UTF8 string only
        require(0 < n < 128 and off + n + 17 <= len(data), 'bad texture slot record')
        name = data[off:off+n].decode('ascii'); off += n
        require(data[off] == 255 and name not in slots, f'null or duplicate surface slot: {name}')
        raw = data[off+1:off+17]; off += 17
        # Verified against the emitted .cid sidecars, not the filename suffixes.
        slots[name] = ''.join(f'{b & 15:x}{b >> 4:x}' for b in raw)
    require('_BaseColorMap' in slots, 'surface has no _BaseColorMap')
    require(data[off:] == COACH_KEYWORDS, 'unsupported or truncated surface keywords')
    return slots


def meshopt(path):
    lib = C.CDLL(str(path.resolve(strict=True)))
    for fun in (lib.meshopt_decodeIndexBuffer, lib.meshopt_decodeVertexBuffer):
        fun.argtypes = [C.c_void_p, C.c_size_t, C.c_size_t, C.c_void_p, C.c_size_t]
        fun.restype = C.c_int
    return lib


def decode_geometry(data, lib, render):
    require(len(data) >= STREAM_AT and struct.unpack_from('<HiI', data) == (1, 1, 3),
            'only single-mesh Geometry v1 meshopt+zstd with no shapes is supported')
    formats, dims, *fields = HEADER.unpack_from(data, HEADER_AT)
    sizes = fields[:14]; index_size, flags, vc, ic, subs = fields[14:]
    require(0 < vc <= 100_000 and 0 < ic <= 300_000 and ic % 3 == 0, 'bad mesh counts')
    require([vc, ic, subs] == [render['m_VertexCount'], render['m_IndexCount'], 1],
            f'geometry/render prefab count mismatch: {vc} vertices, {ic} indices, {subs} submeshes')
    require(flags in (0, 1) and SUB.unpack_from(data, SUB_AT)[:4] == (0, ic, 0, vc),
            'not a single complete triangle submesh')
    require(index_size > 0 and min(sizes) >= 0 and STREAM_AT + index_size + sum(sizes) == len(data),
            'bad Geometry block sizes')

    def decode(blob, n, stride, fun, dtype):
        length = zstd.frame_content_size(blob)
        require(0 < length <= 16 << 20, 'invalid compressed frame length')
        buf = zstd.ZstdDecompressor().decompress(blob, allow_extra_data=False)
        dest = C.create_string_buffer(n * stride)
        rc = fun(dest, n, stride, buf, len(buf))
        require(rc == 0, f'meshoptimizer decode returned {rc}')
        return np.frombuffer(dest.raw, dtype=dtype)

    wide = bool(flags & 1)
    idx = decode(data[STREAM_AT:STREAM_AT+index_size], ic, 4 if wide else 2, lib.meshopt_decodeIndexBuffer,
                 '<u4' if wide else '<u2').reshape(-1, 3)
    require(idx.max() < vc, 'index out of vertex range')

    def attr(k, fmt, dim, dtype):
        require((formats >> (4*k)) & 15 == fmt and (dims >> (2*k)) & 3 == dim-1 and sizes[k],
                f'unsupported or missing attribute {k}')
        at = STREAM_AT + index_size + sum(sizes[:k])
        return decode(data[at:at+sizes[k]], vc, np.dtype(dtype).itemsize * dim,
                      lib.meshopt_decodeVertexBuffer, dtype).reshape(vc, dim).astype('f8')

    pos, uv = attr(0, 0, 3, '<f4'), attr(4, 1, 2, '<f2')
    require(np.isfinite(uv).all() and np.isfinite(pos).all(), 'non-finite positions/UVs')
    bounds = render['m_Bounds']
    declared = [[bounds[end][k] for k in 'xyz'] for end in ('min', 'max')]
    require(np.allclose([pos.min(0), pos.max(0)], declared, atol=.001, rtol=0),
            'decoded mesh does not match render prefab bounds in metres')
    return pos, uv, idx


def decode_base(data):
    header = struct.Struct('<4H6Bi')
    ver, w, h, depth, mips, fmt, dim, filt, wrap, aniso, compressed = header.unpack_from(data)
    require((ver, depth, fmt, dim, wrap, compressed) == (5, 1, 108, 2, 1, -1),
            'expected Texture v5, raw 2D clamp BC7-sRGB (108) mipchain')
    require(0 < w <= 4096 and 0 < h <= 4096 and 1 <= mips <= max(w,h).bit_length(),
            'invalid texture dimensions or mip count')
    lengths = [16 * ((max(1, w >> i)+3)//4) * ((max(1, h >> i)+3)//4) for i in range(mips)]
    require(header.size + sum(lengths) == len(data), 'BC7 mipchain length mismatch')
    raw = data[header.size:header.size+lengths[0]]
    rgba = np.asarray(Image.frombytes('RGBA', (w, h), raw, 'bcn', (7, 'BC7')))
    alpha_min = int(rgba[:,:,3].min())
    require(alpha_min >= 254, 'base colour alpha below 254: RGB-only probe not supported')
    return rgba[:,:,:3], {'width': w, 'height': h, 'mips': mips, 'format': fmt, 'alpha_min': alpha_min,
                           'mip0_offset': header.size, 'mip0_bytes': len(raw), 'sha256_rgb': sha(rgba[:,:,:3].tobytes())}


def load(root, lod, lib, asset=COACH):
    vehicle, vehicle_class = GO_FAMILY[asset]
    seed = Seed(root)
    obj = prefab(seed.get('vehicle', vehicle, '.Prefab'))
    require(obj['name'] == asset and obj['active'] and obj['$type'].split('|')[-1] == vehicle_class,
            'wrong vehicle identity or inactive prefab')
    mesh = one(array(obj['m_Meshes']), 'vehicle mesh')
    require(not mesh['m_IsPlaceholder'] and mesh['m_RequireState'] == 0 and
            [mesh['m_Position'][k] for k in 'xyz'] == [0]*3 and
            [mesh['m_Rotation']['value'][k] for k in 'xyzw'] == [0,0,0,1], 'unsupported object mesh pose/state')

    def render_prefab(ref, level):
        value = prefab(seed.get(f'render_lod{level}', cid(ref), '.Prefab'))
        name = asset + (f'_LOD{level}' if level else '') + ' Mesh'
        require(value['name'] == name and value['$type'].split('|')[-1] == 'Game.Prefabs.RenderPrefab, Game'
                and value['active'] and not value['m_IsImpostor'] and value['m_MeshCount'] == 1,
                f'wrong render prefab for LOD{level}: {value.get("name")}')
        return value

    render = render_prefab(mesh['m_Mesh'], 0)
    lists = [c for c in array(render['components']) if 'm_LodMeshes' in c]
    refs = []
    if lists:
        props = one(lists, 'LOD list')
        require(props['active'] and props['$type'].split('|')[-1] == 'Game.Prefabs.LodProperties, Game',
                'unsupported or inactive LOD list')
        refs = array(props['m_LodMeshes'])
    chain = [cid(ref) for ref in [mesh['m_Mesh'], *refs]]
    require(len(set(chain)) == len(chain), 'duplicate render CID in LOD chain')
    require(0 <= lod <= len(refs), f'LOD{lod} not declared: {len(refs)} secondary LOD(s)')
    if lod:
        render = render_prefab(refs[lod-1], lod)
    geometry = seed.get('geometry', cid(render['m_GeometryAsset']), '.Geometry')
    surf = seed.get('surface', cid(one(array(render['m_SurfaceAssets']), 'surface')), '.Surface')
    slots = surface_slots(surf)
    tex, header = decode_base(seed.get('base_color', slots['_BaseColorMap'], '.Texture'))
    pos, uv, idx = decode_geometry(geometry, lib, render)
    return pos, uv, idx, tex, {'inputs': seed.inputs, 'surface_slots': slots, 'base_color': header,
                               'vertices': len(pos), 'triangles': len(idx), 'uv_slot': 4,
                               'declared_render_cids': chain}


def flank(pos, uv, idx, tex, eye_x, size=SIZE):
    """Unity coordinates, +Z forward. At +X, screen-right is +Z. Pixel centers,
    two-sided nearest depth, no lighting or alpha blend, nearest clamped mip 0.
    The native texture's row 0 is sampled at v=0 (not a top-origin PNG).
    """
    w, h = size
    xy = np.column_stack([eye_x * pos[:,2], -pos[:,1]])
    span = np.ptp(xy, axis=0)
    require((span > 0).all(), 'empty flank bounds')
    xy = (xy - xy.min(0) - span / 2) * min(w*.95/span[0], h*.95/span[1]) + [w/2, h/2]
    rgb = np.full((h,w,3), 58, np.uint8)
    zbuf = np.full((h,w), -np.inf)
    th, tw = tex.shape[:2]
    for tri in idx:
        a,b,c = xy[tri]
        ba, ca = b-a, c-a
        det = ba[0]*ca[1] - ba[1]*ca[0]
        if abs(det) < 1e-9:
            continue
        lo = np.maximum(np.floor(np.minimum(np.minimum(a,b),c)).astype(int), 0)
        hi = np.minimum(np.ceil(np.maximum(np.maximum(a,b),c)).astype(int)+1, [w,h])
        box = np.s_[lo[1]:hi[1], lo[0]:hi[0]]
        y,x = np.ogrid[box]
        dx,dy = x+.5-a[0], y+.5-a[1]
        t = (dx*ca[1] - dy*ca[0]) / det
        s = (dy*ba[0] - dx*ba[1]) / det
        z0,z1,z2 = eye_x * pos[tri,0]
        z = z0 + t*(z1-z0) + s*(z2-z0)
        pick = (t >= -1e-9) & (s >= -1e-9) & (s+t <= 1+1e-9) & (z > zbuf[box])
        if not pick.any():
            continue
        p,q,r = uv[tri]
        st = p + t[pick,None]*(q-p) + s[pick,None]*(r-p)
        px = np.clip((st * [tw,th]).astype(int), 0, [tw-1,th-1])
        rgb[box][pick] = tex[px[:,1],px[:,0]]
        zbuf[box][pick] = z[pick]
    coverage = int(np.isfinite(zbuf).sum())
    require(coverage > 0 and np.ptp(rgb[np.isfinite(zbuf)], axis=0).any(), 'empty or uniform flank')
    return Image.fromarray(rgb), coverage


def new_output(out, root):
    out = out.resolve()
    require(out.is_relative_to(HERE) and not out.is_relative_to(root.resolve()),
            'output must be in this experiment worktree, outside the input seed')
    out.mkdir(parents=True, exist_ok=False)
    return out


def run(root, lod, library, out, reference=None, asset=COACH):
    start = perf_counter()
    pos, uv, idx, tex, receipt = load(root, lod, meshopt(library), asset)
    loaded = perf_counter()
    state = {'stage': 'deployed-basecolor-cpu-v1', 'asset': asset, 'vehicle': GO_FAMILY[asset][0],
             'lod': lod, 'pose': 'static-bind', 'size': list(SIZE)}
    expected = None
    if reference:
        expected = json.loads(reference.read_text())
        require(expected['state'] == state, 'reference state/asset/LOD mismatch')
    out = new_output(out, root)
    receipt.update(state=state, root=str(root.resolve()), meshoptimizer=str(library.resolve()),
                   meshoptimizer_sha256=sha(library.read_bytes()), load_seconds=round(loaded-start, 4), views={},
                   versions={'python': sys.version.split()[0], 'numpy': np.__version__,
                             'pillow': pillow_version, 'zstandard': zstd.__version__})
    for view, side in VIEWS.items():
        t = perf_counter()
        img, n = flank(pos, uv, idx, tex, side)
        path = out/f'{view}.png'
        img.save(path)
        digest = sha(img.tobytes())
        receipt['views'][view] = {'png': path.name, 'sha256_rgb': digest, 'sha256_png': sha(path.read_bytes()),
                                  'covered_pixels': n, 'seconds': round(perf_counter()-t, 4)}
    receipt['seconds'] = round(perf_counter()-start, 4)
    if expected:
        receipt['matches_reference'] = {k: v['sha256_rgb'] == expected['views'][k]['sha256_rgb']
                                        for k,v in receipt['views'].items()}
        receipt['changed_inputs'] = [k for k,v in receipt['inputs'].items()
                                     if v != expected['inputs'].get(k)]
    (out/'receipt.json').write_text(json.dumps(receipt, indent=2)+'\n', encoding='utf-8')
    return receipt


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--root', type=Path, required=True, help='explicit seed tree containing the bound files (read only)')
    ap.add_argument('--asset', choices=GO_FAMILY, default=COACH, help='pinned vehicle identity (default: %(default)s)')
    ap.add_argument('--lod', type=int, default=0)
    ap.add_argument('--meshopt', type=Path, default=DEFAULT_LIB)
    ap.add_argument('--out', type=Path, required=True, help='fresh output folder inside experiments/deployed-visual/')
    ap.add_argument('--against', type=Path, help='compare raw RGB to a same-state receipt; change exits 2')
    args = ap.parse_args()
    try:
        receipt = run(args.root, args.lod, args.meshopt, args.out, args.against, args.asset)
        print(json.dumps({k:receipt[k] for k in ('state','views','seconds','matches_reference') if k in receipt}))
        return 0 if all(receipt.get('matches_reference', {}).values()) else 2
    except REFUSALS as exc:
        print(f'refused: {exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
