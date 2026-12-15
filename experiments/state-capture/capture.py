"""Queue one file to an *already running* opted-in mod, or independently verify its four PNGs.

No game/bridge imports, subprocess, sockets, boots, retries of requests or writes from verify().
"""
import argparse
import hashlib
import io
import json
import math
import os
import re
import stat
import sys
import time
import uuid
from pathlib import Path

from PIL import Image

import silhouette

PIN = 'c51c00000000000000000000000000a1'
IDS = ('parked-yaw-minus90', 'parked-yaw-plus90')
SIZE = 512
DEFAULT, DETAIL = 'default-512', 'detail-2048'
# The verifier (not an intent/receipt) defines the native detail grid and its profile.
PRESETS = {DEFAULT: (SIZE, silhouette.PROFILE), DETAIL: (2048, 'stock-spike-2048-pitch12-fov10-ev14-singleLod')}
LOD = 'stock single-LOD branch; numerical drawn mesh LOD not measured'


def require(test, why):
    if not test:
        raise ValueError(why)


def local(path):
    st = path.lstat()
    require(not path.is_symlink() and not getattr(st, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT,
            f'redirected path: {path}')


def queue(root, prefab, index, version, pid, preset=DEFAULT):
    require(preset in PRESETS, 'unknown capture preset')
    require(isinstance(prefab, str) and prefab.strip() and len(prefab) <= 128, 'invalid prefab name')
    require(all(type(v) is int and 0 < v < 2**31 for v in (index, version, pid)), 'invalid PID/index/version')
    local(root.parent)
    for p in (root, root / 'runs'):
        p.mkdir(exist_ok=True)
        local(p)
    run = uuid.uuid4().hex
    dest = root / 'runs' / run
    dest.mkdir()  # exclusive; never remove/recycle an old run's results
    request = dict(runId=run, pid=pid, prefab=prefab, entityIndex=index, entityVersion=version, preset=preset,
                   issuedUtcMs=time.time_ns() // 1_000_000)
    raw = (json.dumps(request, ensure_ascii=True) + '\n').encode('utf8')
    (dest / 'intent.json').write_bytes(raw)
    tmp = root / ('.publish-' + run)
    try:
        with tmp.open('xb') as f:
            f.write(raw)
        os.link(tmp, root / 'request.json')  # publish complete bytes atomically; never replace pending request
    finally:
        tmp.unlink(missing_ok=True)
    return dest


def png(path, view, key, start, end, size):
    local(path)
    st = path.stat()
    stamp = st.st_mtime_ns // 1_000_000
    require(start - 1 <= stamp <= end + 1, f'stale {path.name}: mtime {stamp} outside capture {start}..{end}')
    require(0 < st.st_size == view[key + 'Bytes'] <= 4 * size**2 + 16384 * (size // SIZE), f'wrong {key} length')
    b = path.read_bytes()
    require(hashlib.sha256(b).hexdigest() == view[key + 'Sha256'], f'wrong {key} sha256')
    with Image.open(io.BytesIO(b)) as im:
        require(im.format == 'PNG' and im.mode == 'RGBA' and im.size == (size, size) and im.n_frames == 1,
                f'{path.name}: expected one {size} square RGBA PNG')
        im.load()
        return im.copy()


def angle(a, b):
    return abs((a - b + 180) % 360 - 180)


def check_receipt(r):
    """Both sides must attest the same fixed rig; a profile string alone is not evidence."""
    require(r['status'] == 'captured' and r['errors'] == [], 'capture failed: ' + str(r['errors']))
    require(r['schema'] in (1, 2) and r['saveGuid'] == PIN, 'wrong receipt schema/world')
    if r['schema'] == 1:
        require('profile' not in r and 'preset' not in r, 'legacy receipt cannot select a profile')
        preset = DEFAULT  # archived v1 receipts predate selectable profiles; always 512
    else:
        preset = r['preset']
        require(preset in PRESETS and r['profile'] == PRESETS[preset][1], 'unknown/mismatched capture profile')
    size, _ = PRESETS[preset]
    require(r['prefab'] and all(type(r[k]) is int and 0 < r[k] < 2**31 for k in ('entityIndex', 'entityVersion', 'pid')),
            'invalid receipt subject')
    start, end = r['startedUtcMs'], r['finishedUtcMs']
    require(0 <= start - r['issuedUtcMs'] <= 60000 and 0 <= end - start <= 45000, 'stale receipt')
    require(r['expectedStateIds'] == list(IDS) and [v['id'] for v in r['views']] == list(IDS), 'missing/extra/duplicate state')
    yaw_obs = []
    last_frame, last_pose, last_subject_yaw = -1, None, None
    for sid, yaw, v in zip(IDS, (-90, 90), r['views']):
        image, mask = sid + '.png', sid + '-mask.png'
        require(v['image'] == image and v['mask'] == mask, 'duplicate/unexpected output path')
        require((v['width'], v['height']) == (size, size), 'wrong receipt dimensions for preset')
        if preset == DETAIL:
            require(v['hdrpGridWith'] == v['hdrpGridWithout'] == [size, size], 'non-native HDRP grid')
        require(last_frame < v['frameWith'] < v['frameWithout'], 'stale/out-of-order render frames')
        last_frame = v['frameWithout']
        require(v['disableLodModels'] is True and v['lod'] == LOD, 'wrong/overclaimed LOD')
        require(abs(v['timeOfDay'] - 14.5) < .01 and abs(v['dayOfYear'] - .5) < .001 and
                abs(v['fixedExposure'] - 14) < .01 and v['cloudiness'] == v['fog'] == v['precipitation'] == 0, 'wrong light')
        pose = v['entityPosition']; subject_yaw = v['subjectYaw']
        require(len(pose) == 3 and all(math.isfinite(x) for x in pose) and math.isfinite(subject_yaw), 'invalid subject pose')
        require(last_pose is None or (last_pose == pose and last_subject_yaw == subject_yaw), 'moved subject')
        last_pose, last_subject_yaw = pose, subject_yaw
        target = subject_yaw + 180 + yaw
        require(v['yawOffset'] == yaw and angle(v['cameraYaw'], target) < 1 and angle(v['cameraPitch'], 12) < 1 and
                abs(v['fov'] - 10) < 1 and math.isfinite(v['distance']) and v['distance'] > 0, 'wrong actual view')
        yaw_obs.append(v['cameraYaw'])
        rad = math.radians(target + 180 + 45); q = math.sqrt(.5)
        sun = v['sunDirection']
        require(len(sun) == 3 and math.dist(sun, (math.sin(rad)*q, q, math.cos(rad)*q)) < .01, 'wrong sun direction')
    require(angle(yaw_obs[0], yaw_obs[1] + 180) < 2, 'not opposite views')
    return preset


def verify(folder, *, reference_root=silhouette.REFS):
    """Verify one immutable run, not the newest directory or existence of a screenshot."""
    t0 = time.perf_counter()
    require(re.fullmatch('[0-9a-f]{32}', folder.name), 'expected a specific run-id directory')
    local(folder)
    for name in ('intent.json', 'claimed.json', 'receipt.json'):
        local(folder / name)
        require((folder / name).stat().st_size < 65536, f'oversize {name}')
    raw = (folder / 'intent.json').read_bytes(); intent = json.loads(raw)
    require((folder / 'claimed.json').read_bytes() == raw, 'claim differs from requested subject/run')
    r = json.loads((folder / 'receipt.json').read_bytes())
    require(r['runId'] == folder.name and all(r[k] == intent[k] for k in
            ('runId', 'pid', 'issuedUtcMs', 'prefab', 'entityIndex', 'entityVersion')), 'wrong receipt identity')
    preset = check_receipt(r)
    require(intent.get('preset', DEFAULT) == preset, 'receipt differs from requested preset')
    size, profile = PRESETS[preset]
    start, end = r['startedUtcMs'], r['finishedUtcMs']
    expected = {'intent.json', 'claimed.json', 'receipt.json'}
    counts, masks, image_digests, mask_digests = [], [], set(), set()
    for v in r['views']:
        expected.update((v['image'], v['mask']))
        im, m = (png(folder / v[k], v, k, start, end, size) for k in ('image', 'mask'))
        alpha = im.getchannel('A'); ma = m.getchannel('A')
        require(alpha.tobytes() == ma.tobytes(), 'colour/mask alpha differs')
        require({c for n, c in m.getcolors(3) or []} == {(0, 0, 0, 0), (255, 255, 255, 255)}, 'empty/solid/nonbinary mask')
        n = ma.histogram()[255]
        require(128 * (size // SIZE)**2 <= n <= size**2 * .8 and v['maskPixels'] == n, 'empty/tiny/whole-screen/misreported mask')
        left, top, right, bottom = ma.getbbox()
        require(0 < left < right < size and 0 < top < bottom < size, 'clipped mask (touches edge)')
        # At most one colour per foreground pixel plus transparent black; avoid a 2048²-colour table.
        colors = im.getcolors(n + 1)
        require(colors is not None, 'unexpected colours in transparent background')
        fg_colors = sum(c[3] == 255 for _, c in colors)
        require(all(c == (0, 0, 0, 0) or c[3] == 255 for _, c in colors) and
                16 <= fg_colors == v['foregroundColors'], 'blank/misreported colour foreground')
        counts.append(n); masks.append(ma)
        image_digests.add(hashlib.sha256(im.tobytes()).digest()); mask_digests.add(hashlib.sha256(ma.tobytes()).digest())
    require(len(image_digests) == len(mask_digests) == len(IDS), 'duplicate image/mask pixels (ambiguous views)')
    require({p.name for p in folder.iterdir()} == expected, 'unexpected/stale artifact in run')

    if preset == DETAIL:
        # No reviewed oracle for this grid. Never resize, consult a 512 mask or accept a candidate verdict.
        raise silhouette.ReviewRequired('Native detail capture has no reviewed reference; inspect both colour views and masks',
                                        profile=profile, width=size, height=size, maskPixels=counts, captureMs=end-start)
    facts = silhouette.coach_check(masks) if r['prefab'] == silhouette.COACH else {}
    ref, src = silhouette.reviewed_source(reference_root, r)
    require(check_receipt(src) == preset, 'reference profile differs from capture')
    scores = {v['id']: silhouette.match(m, silhouette.reference_mask(reference_root, v, m.size), v['id'])
              for v, m in zip(src['views'], masks)}
    visibility = dict(sourceRunId=src['runId'], receiptSha256=ref['receiptSha256'], profile=ref['profile'], views=scores, **facts)
    return dict(status='verified-silhouette', capture='verified-pixels', appearance='not-judged', visibility=visibility,
                runId=r['runId'], prefab=r['prefab'], entity=[r['entityIndex'], r['entityVersion']], profile=profile,
                expectedStateIds=list(IDS), maskPixels=counts, captureMs=end-start, verifyMs=round(1000*(time.perf_counter()-t0), 1))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='cmd', required=True)
    q = sub.add_parser('queue', help='publish once AFTER placement in the opted-in session')
    q.add_argument('--prefab', required=True); q.add_argument('--entity', required=True, metavar='INDEX:VERSION')
    q.add_argument('--pid', type=int, required=True, help='exact current Cities2.exe PID')
    q.add_argument('--preset', choices=PRESETS, default=DEFAULT, help='default-512 silhouette gate or detail-2048 for human review')
    q.add_argument('--root', type=Path, help='fixture/test override; default CSII_USERDATAPATH/Mods/Cs1crpStateCapture')
    v = sub.add_parser('verify', help='read-only; verify one run, not the latest')
    v.add_argument('folder', type=Path); v.add_argument('--wait', type=float, default=0, metavar='SECONDS')
    args = parser.parse_args(argv)
    try:
        if args.cmd == 'queue':
            i, ver = map(int, args.entity.split(':'))
            root = args.root or Path(os.environ['CSII_USERDATAPATH']) / 'Mods' / 'Cs1crpStateCapture'
            print(queue(root, args.prefab, i, ver, args.pid, args.preset))
        else:
            require(0 <= args.wait <= 120, 'wait must be 0..120 s')
            deadline = time.monotonic() + args.wait
            while not (args.folder / 'receipt.json').exists() and time.monotonic() < deadline:
                time.sleep(.1)
            print(json.dumps(verify(args.folder), sort_keys=True))
    except (silhouette.ReviewRequired, silhouette.IsolationFailure) as ex:
        review = isinstance(ex, silhouette.ReviewRequired)
        print(json.dumps(dict(runId=args.folder.name, capture='verified-pixels', appearance='not-judged',
                             status='review-required' if review else 'failed-isolation', errors=[str(ex)],
                             **(ex.facts if review else {}))))
        return 2 if review else 1
    except (OSError, ValueError, TypeError, KeyError, IndexError, OverflowError) as ex:
        print(f'FAIL: {ex}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
