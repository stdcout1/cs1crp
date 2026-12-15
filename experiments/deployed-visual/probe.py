"""Reproduce the coach experiment and falsifications. No game executable or network.

Only mutation is to privately copied blobs inside a fresh temp directory. The
optional authored FBX/PNG comparison is *not* an input to deployed.py or its gate.
"""
import argparse
import ctypes as C
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from time import perf_counter

import numpy as np
import zstandard as zstd
from PIL import Image, ImageDraw

import deployed as d


def emblem(uv, triangles):
    """The coach LOD0 emblem island identified in tools/uvaudit.py; NOT all UVs."""
    coords = uv[triangles]
    faces = ((coords.min(1) >= (.1805, .0913)).all(1) &
             (coords.max(1) <= (.6618, .1836)).all(1) & (np.ptp(coords[:,:,0], axis=1) > .3))
    hits = triangles[faces]
    verts = np.unique(hits)
    d.require(faces.sum() == 4 and not np.isin(triangles[~faces], verts).any(), 'not four isolated emblem faces')
    return verts


def mirror_uv0(data, lib, uv, indices):
    """Return a new .Geometry byte string, rewriting only the slot-4 stream/size."""
    fields = list(d.HEADER.unpack_from(data, d.HEADER_AT))
    sizes, index_bytes, vc = fields[2:16], fields[16], fields[18]
    at = d.STREAM_AT + index_bytes + sum(sizes[:4])
    verts = emblem(uv, indices)
    u = uv[verts,0]
    raw = uv.astype('<f2'); raw[verts,0] = u.min() + u.max() - u
    bound = lib.meshopt_encodeVertexBufferBound
    bound.argtypes = [C.c_size_t, C.c_size_t]; bound.restype = C.c_size_t
    encode = lib.meshopt_encodeVertexBuffer
    encode.argtypes = [C.c_void_p, C.c_size_t, C.c_void_p, C.c_size_t, C.c_size_t]; encode.restype = C.c_size_t
    buf = C.create_string_buffer(bound(vc, 4)); n = encode(buf, len(buf), raw.tobytes(), vc, 4)
    d.require(n > 0, 'meshopt failed to encode control UVs')
    stream = zstd.ZstdCompressor(level=3).compress(buf.raw[:n]); fields[2+4] = len(stream)
    new = bytearray(data[:at] + stream + data[at+sizes[4]:]); d.HEADER.pack_into(new, d.HEADER_AT, *fields)
    return bytes(new), raw, len(verts)


def invoke(root, out, lib, lod=0, against=None, expected=0, error=None):
    # The only subprocess used by this experiment is our own Python rasterizer.
    cmd = [sys.executable, '-B', str(d.HERE/'deployed.py'), '--root', str(root), '--out', str(out),
           '--meshopt', str(lib), '--lod', str(lod)]
    if against:
        cmd.extend(['--against', str(against)])
    start = perf_counter()
    p = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=30,
                       env={**os.environ, 'CSII_INSTALLATIONPATH': 'X:/unavailable',
                            'CS2_BRIDGE_BASE': 'http://127.0.0.1:9'})
    wall = round(perf_counter() - start, 4)
    d.require(p.returncode == expected and (not error or error in p.stderr),
              f'expected rc={expected} {error or ""}, got {p.returncode}: {p.stderr} {p.stdout}')
    result = {'status': p.returncode, 'wall_seconds': wall}
    if p.stderr.strip():
        result['stderr'] = p.stderr.strip()
    if error:
        d.require(not out.exists(), 'refused state left an image directory')
    return result


def changes(a, b):
    diff = (np.asarray(Image.open(a)) != np.asarray(Image.open(b))).any(2)
    y,x = np.where(diff)
    d.require(len(x) > 0, 'mirror control left pixels identical')
    return {'changed_pixels': int(len(x)), 'inclusive_bbox': [int(x.min()),int(y.min()),int(x.max()),int(y.max())]}


def source_comparison(source, out, pos, uv, idx, tex):
    # Explicitly source-only; this function is not imported by deployed.py.
    sys.path.insert(0, str(d.HERE.parents[1]/'tools'))
    from preview import _load
    name = d.COACH
    q,v,_ = _load(str(source), name); q = q.reshape(-1,3)*.01; v = v.reshape(-1,2)
    tri = np.arange(len(q)).reshape(-1,3)
    atlas = np.asarray(Image.open(source/(name+'_BaseColor.png')).convert('RGB'))
    d.require(tex.shape == atlas.shape, 'cannot calibrate dissimilar texture sizes')
    report = {'kind': 'authored FBX+PNG only; identical CPU camera/sampler',
              'source': {ext: d.sha((source/(name+ext)).read_bytes()) for ext in ('.fbx','_BaseColor.png')},
              'atlas_MAE_rgb_levels': {'native_row_order': float(np.abs(atlas.astype(int)-tex).mean()),
                                       'reverse_native_rows': float(np.abs(atlas.astype(int)-tex[::-1]).mean())},
              'matched_deployed_xyzuv_at_3_decimals': {}, 'emblem_z_u_medians': {}}
    for x,z in ((1,1),(-1,1),(1,-1),(-1,-1)):
        ref = set(map(tuple, np.round(np.column_stack([q*[x,1,z],v]),3)))
        pairs = np.round(np.column_stack([pos,uv]),3)
        report['matched_deployed_xyzuv_at_3_decimals'][f'X*{x},Z*{z}'] = sum(tuple(row) in ref for row in pairs)
    q *= [-1,1,1]  # FBX cm->m above; handedness correspondence, NOT mirroring finished pixels
    for frame,p,st,i in [('deployed',pos,uv,idx),('authored_in_deployed_frame',q,v,tri)]:
        verts = emblem(st, i)
        for eye in d.VIEWS.values():
            side = verts[p[verts,0]*eye > 0]
            report['emblem_z_u_medians'][f'{frame} eye at {eye:+d}X'] = [
                round(float(np.median(st[side[p[side,2]*z > 0],0])),6) for z in (-1, 1)]
    refdir = out/'authored-control'; refdir.mkdir()
    panel = Image.new('RGB', (740,342), '#f6f5f2'); pen = ImageDraw.Draw(panel)
    for col,(view,eye) in enumerate(d.VIEWS.items()):
        image, _ = d.flank(q,v,tri,atlas[::-1],eye); image.save(refdir/f'{view}.png')
        x = 370*col; pen.text((x+15,7),f'eye at {eye:+d}X in deployed frame',fill='black')
        for row,(folder,label) in enumerate([('lod0','Deployed LOD0: bound Geometry / Texture'),
                                             ('authored-control','Authored (control only): FBX / PNG'),
                                             ('mirror','Disposable copy: isolated emblem U values flipped')]):
            y = 30+row*102
            with Image.open(out/folder/f'{view}.png') as im:
                panel.paste(im.crop((516,115,684,160)).resize((268,72),Image.Resampling.NEAREST), (x+15,y))
            pen.text((x+15,y+74),label,fill='black')
    panel.save(out/'compare.png')
    return report


def probe(root, out, lib, source):
    out = d.new_output(out, root)
    receipt = lambda dest: json.loads((dest/'receipt.json').read_text())
    clocks = {}; stats = {'runs': clocks}
    zero = out/'lod0'; one = out/'lod1'; base = zero/'receipt.json'
    clocks['lod0'] = invoke(root, zero, lib); clocks['lod1'] = invoke(root, one, lib, lod=1)
    r0,r1 = receipt(zero), receipt(one)
    libhandle = d.meshopt(lib)
    with tempfile.TemporaryDirectory(prefix='negative-', dir=out) as tmp:
        temp = Path(tmp); clean = temp/'copy'
        seed = d.Seed(root)
        seed.get('negative_control_map',r0['surface_slots']['_MaskMap'],'.Texture')
        stats['wrong_map_input'] = seed.inputs['negative_control_map']
        for item in [*r0['inputs'].values(), *r1['inputs'].values(), stats['wrong_map_input']]:
            rel = Path(item['path']); (clean/rel).parent.mkdir(parents=True, exist_ok=True)
            for member in (rel, Path(str(rel)+'.cid')):
                shutil.copyfile(root/member, clean/member)
        clocks['repeat_copy'] = invoke(clean,temp/'repeat',lib,against=base)
        d.require(all(receipt(temp/'repeat')['matches_reference'].values()), 'same bytes did not reproduce')
        clocks['wrong_lod_comparison'] = invoke(clean,temp/'wrong-level',lib,lod=1,against=base,
                                                 expected=1,error='reference state/asset/LOD mismatch')
        clocks['undeclared_lod'] = invoke(clean,temp/'missing-lod',lib,lod=2,expected=1,error='LOD2 not declared')
        pos, uv, idx, tex, _ = d.load(clean,0,libhandle)
        geo = clean/r0['inputs']['geometry']['path']
        # For each refusal, put the original back in our own disposable directory.
        vehicle = clean/r0['inputs']['vehicle']['path']; saved = vehicle.read_bytes()
        vehicle.write_bytes(saved.replace(b'"name": "GOMP36PHCoach"', b'"name": "OtherCar"'))
        clocks['wrong_vehicle'] = invoke(clean,temp/'wrong-car',lib,expected=1,error='wrong vehicle identity')
        vehicle.write_bytes(saved)
        surface = clean/r0['inputs']['surface']['path']; saved = surface.read_bytes()
        a = saved.index(b'_BaseColorMap\xff')+len(b'_BaseColorMap\xff'); b = saved.index(b'_MaskMap\xff')+len(b'_MaskMap\xff')
        surface.write_bytes(saved[:a] + saved[b:b+16] + saved[a+16:])
        clocks['bound_wrong_map'] = invoke(clean,temp/'mask',lib,expected=1,error='raw 2D clamp BC7-sRGB')
        surface.write_bytes(saved)
        saved = geo.read_bytes(); geo.write_bytes(b'')
        clocks['empty_geometry'] = invoke(clean,temp/'empty',lib,expected=1,error='is empty')
        geo.write_bytes((clean/r1['inputs']['geometry']['path']).read_bytes())
        clocks['lod1_as_lod0'] = invoke(clean,temp/'wrong-geo',lib,expected=1,error='geometry/render prefab count mismatch')
        modified, target_uv, count = mirror_uv0(saved, libhandle, uv, idx)
        geo.write_bytes(modified)
        p,u,i,tx,_ = d.load(clean,0,libhandle)
        d.require(np.array_equal(p,pos) and np.array_equal(u,target_uv) and np.array_equal(i,idx) and
                  np.array_equal(tx,tex), 'mirror read-back changed non-target data')
        mirror = out/'mirror'
        clocks['uv_mirror'] = invoke(clean,mirror,lib,against=base,expected=2)
        control = receipt(mirror)
        d.require(control['changed_inputs'] == ['geometry'] and not any(control['matches_reference'].values()),
                  'mirror changed a wrong input or failed to change both images')
        deltas = {k: changes(zero/f'{k}.png',mirror/f'{k}.png') for k in d.VIEWS}
        for item in deltas.values():
            x0,y0,x1,y1 = item['inclusive_bbox']
            d.require(516 <= x0 <= x1 < 684 and 115 <= y0 <= y1 < 160, 'mirror delta escaped emblem swatch')
        stats.update(mirrored_uv0_vertices=count, mirror_vs_deployed=deltas)
        if source:
            stats['authored_comparison'] = source_comparison(source, out, pos, uv, idx, tex)
    stats['all_root_inputs_byte_identical_after'] = all(
        d.sha((root/item['path']).read_bytes()) == item['sha256'] and
        d.sha((root/(item['path']+'.cid')).read_bytes()) == item['cid_sha256']
        for item in [*r0['inputs'].values(), *r1['inputs'].values(), stats['wrong_map_input']])
    d.require(stats['all_root_inputs_byte_identical_after'], 'source changed during experiment')
    (out/'probe.json').write_text(json.dumps(stats, indent=2)+'\n', encoding='utf-8')
    return stats


if __name__ == '__main__':
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--root', type=Path, required=True)
    ap.add_argument('--out', type=Path, required=True)
    ap.add_argument('--meshopt', type=Path, default=d.DEFAULT_LIB)
    ap.add_argument('--authored-control', type=Path, help='optional source FBX+PNG calibration, never a fallback')
    args = ap.parse_args()
    print(json.dumps(probe(args.root, args.out, args.meshopt, args.authored_control), indent=2))
