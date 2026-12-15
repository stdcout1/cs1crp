"""File-only controls. Neither tests nor fixture generator import testcity, game launchers, or bridge clients."""
import hashlib
import http.client
import io
import json
import math
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
import uuid
from contextlib import ExitStack, contextmanager, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from PIL import Image

import capture
import silhouette


def write_pair(folder, view, im, mask):
    for key, pic in [('image', im), ('mask', mask)]:
        p = folder / view[key]
        pic.save(p)
        view[key + 'Bytes'] = p.stat().st_size
        view[key + 'Sha256'] = hashlib.sha256(p.read_bytes()).hexdigest()
    view['maskPixels'] = mask.getchannel('A').histogram()[255]
    view['foregroundColors'] = sum(c[3] == 255 for n, c in im.getcolors(min(65536, im.width * im.height)))


def fixture(root, defect=None, *, preset=capture.DEFAULT, png_size=None, prefab='SYNTHETIC verifier control -- NOT a rendered vehicle'):
    """Synthetic PNG/control receipt; absolutely not a game output. Fresh exclusive run every time."""
    size, profile = capture.PRESETS[preset]
    f = capture.queue(root, prefab, 7, 3, 1, preset)
    (root / 'request.json').rename(f / 'claimed.json')
    r = json.loads((f / 'intent.json').read_text())
    issue = r['issuedUtcMs']
    r.update(schema=2, profile=profile, startedUtcMs=issue, finishedUtcMs=issue+1000, saveGuid=capture.PIN, expectedStateIds=list(capture.IDS),
             views=[], errors=[], status='captured')
    for i, sid in enumerate(capture.IDS):
        angle = 90 + i * 180; rad = math.radians(angle + 225); q = math.sqrt(.5)
        v = dict(id=sid, image=sid+'.png', mask=sid+'-mask.png', width=size, height=size,
                 hdrpGridWith=[size, size], hdrpGridWithout=[size, size],
                 yawOffset=2*90*i-90, subjectYaw=0, cameraYaw=angle, cameraPitch=12, fov=10, distance=100,
                 disableLodModels=True, lod=capture.LOD, timeOfDay=14.5, dayOfYear=.5, fixedExposure=14,
                 sunDirection=[q*math.sin(rad), q, q*math.cos(rad)], cloudiness=0, fog=0, precipitation=0,
                 entityPosition=[1, 2, 3], frameWith=100+30*i, frameWithout=106+30*i)
        im = Image.new('RGBA', (png_size or size,) * 2); mask = im.copy()
        offset = 0 if defect == 'duplicate-pixels' else i
        scale = im.width // capture.SIZE
        for x in range((35+offset*10)*scale):
            for y in range(25*scale):
                xy = x+180*scale, y+190*scale
                im.putpixel(xy, ((50+4*x)%256, (3*y)%256, 25, 255)); mask.putpixel(xy, (255, 255, 255, 255))
        if defect == 'hidden-patch':
            im.paste((0, 0, 0, 0), (189, 195, 209, 205)); mask.paste((0, 0, 0, 0), (189, 195, 209, 205))
        if defect == 'pinholes':  # Every missing pixel touches retained foreground, but the body is perforated.
            for x in range(183, 213, 2):
                for y in range(193, 213, 2):
                    im.putpixel((x, y), (0, 0, 0, 0)); mask.putpixel((x, y), (0, 0, 0, 0))
        if defect == 'repaint':  # A different livery with exactly the same silhouette.
            red, green, blue, alpha = im.split()
            im = Image.merge('RGBA', (blue, red, green, alpha))
        if defect == 'empty-mask':
            im = Image.new('RGBA', im.size); mask = im.copy()
        if defect == 'whole-frame':
            im = Image.new('RGBA', im.size, 'white'); mask = im.copy()
        if defect == 'alpha-mismatch':
            im.putpixel((0, 0), (50, 20, 10, 255))
        if defect == 'edge':
            im.putpixel((0, 0), (50, 20, 10, 255)); mask.putpixel((0, 0), (255, 255, 255, 255))
        write_pair(f, v, im, mask); r['views'].append(v)
        for k in ('image', 'mask'):
            stamp = issue + (i+1)*100
            if defect == 'stale-png': stamp -= 86400000
            os.utime(f / v[k], ns=(stamp*1000000, stamp*1000000))
    if defect == 'wrong-world': r['saveGuid'] = '0'*32
    if defect == 'wrong-entity': r['entityVersion'] += 1
    if defect == 'wrong-run': r['runId'] = '0'*32
    if defect == 'missing-state': r['views'].pop()
    if defect == 'duplicate-path': r['views'][1]['mask'] = r['views'][0]['mask']
    if defect == 'wrong-yaw': r['views'][1]['cameraYaw'] = 90
    if defect == 'wrong-light': r['views'][0]['fixedExposure'] -= 2
    if defect == 'wrong-lod': r['views'][0]['disableLodModels'] = False
    if defect == 'stale-receipt': r['startedUtcMs'] = r['issuedUtcMs'] + 90000
    if defect == 'missing-file': (f / r['views'][1]['image']).unlink()
    if defect == 'bad-sha': r['views'][0]['imageSha256'] = '0' * 64
    if defect == 'failed-entity': r.update(status='failed', errors=['stale entity/version'], views=[])
    (f / 'receipt.json').write_text(json.dumps(r), encoding='utf8')
    return f


def synthetic_reference(root, defect=None):
    # Independent generated source; deliberately not the run that verify() receives. Not a real approval.
    src = fixture(root, defect); refs = root / 'synthetic-reviewed'
    refs.mkdir(); r = json.loads((src/'receipt.json').read_bytes())
    receipt_sha = hashlib.sha256((src/'receipt.json').read_bytes()).hexdigest()
    shutil.copy2(src/'receipt.json', refs/(receipt_sha+'.json'))
    for v in r['views']: shutil.copy2(src/v['mask'], refs/(v['maskSha256']+'.png'))
    (refs/'index.json').write_text(json.dumps({r['prefab']: dict(profile=silhouette.PROFILE, sourceRunId=src.name,
            receiptSha256=receipt_sha, reviewEvidence='Synthetic file-only oracle; never use for a game asset.')}), encoding='utf8')
    return refs, src


@contextmanager
def offline(temp):
    """No installed game, real user data, HTTP or process is needed, even to generate fixtures."""
    with ExitStack() as guards:
        guards.enter_context(patch.dict(os.environ, CSII_INSTALLATIONPATH=str(temp / 'no-install'),
                                       CSII_USERDATAPATH=str(temp), CS2_BRIDGE_BASE='http://127.0.0.1:9',
                                       CS2_BRIDGE_URL='http://127.0.0.1:9'))
        for obj, member in ((subprocess, 'Popen'), (http.client.HTTPConnection, 'request'), (socket.socket, 'connect')):
            guards.enter_context(patch.object(obj, member, side_effect=AssertionError('process/HTTP/network forbidden')))
        yield


class Controls(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(); self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / 'fixture'
        guards = ExitStack(); self.addCleanup(guards.close)
        guards.enter_context(offline(Path(temp.name)))

    def test_two_views_independent_decode(self):
        refs, src = synthetic_reference(self.root)
        candidate = fixture(self.root, 'repaint')
        colour = capture.IDS[0] + '.png'
        self.assertNotEqual((src / colour).read_bytes(), (candidate / colour).read_bytes())
        r = capture.verify(candidate, reference_root=refs)
        self.assertEqual(r['maskPixels'], [875, 1125]); self.assertEqual(r['entity'], [7, 3])
        self.assertEqual(r['status'], 'verified-silhouette'); self.assertEqual(r['appearance'], 'not-judged')
        self.assertEqual(r['visibility']['sourceRunId'], src.name)

    def test_reference_cannot_self_bless_or_ignore_occlusion(self):
        refs, src = synthetic_reference(self.root)
        with self.assertRaises(silhouette.ReviewRequired): capture.verify(src, reference_root=refs)
        # Relabelling all three JSON files in a copied source directory is still the original observation.
        clone = src.with_name(uuid.uuid4().hex); shutil.copytree(src, clone)
        for p in clone.glob('*.json'):
            p.write_bytes(p.read_bytes().replace(src.name.encode(), clone.name.encode()))
        with self.assertRaisesRegex(silhouette.ReviewRequired, 'same source capture'):
            capture.verify(clone, reference_root=refs)
        with self.assertRaises(silhouette.ReviewRequired): capture.verify(fixture(self.root))  # no approved synthetic reference
        for defect in ('hidden-patch', 'pinholes'):
            with self.subTest(defect=defect), self.assertRaisesRegex(silhouette.IsolationFailure, 'recall='):
                capture.verify(fixture(self.root, defect), reference_root=refs)
        next(refs.glob('*.png')).write_bytes(b'wrong')
        with self.assertRaisesRegex(ValueError, 'stale reference bytes'): capture.verify(fixture(self.root), reference_root=refs)

    def test_profile_label_cannot_override_source_receipt(self):
        refs, _ = synthetic_reference(self.root, 'wrong-light')
        with self.assertRaisesRegex(ValueError, 'wrong light'):
            capture.verify(fixture(self.root), reference_root=refs)

    def test_unknown_is_not_a_cli_pass(self):
        path = fixture(self.root)
        with redirect_stdout(io.StringIO()) as stdout:
            self.assertEqual(capture.main(['verify', str(path)]), 2)
        out = json.loads(stdout.getvalue())
        self.assertEqual(out['status'], 'review-required'); self.assertEqual(out['appearance'], 'not-judged')
        self.assertEqual(out['runId'], path.name); self.assertEqual(out['capture'], 'verified-pixels')

    def test_queue_cli_default_and_detail_intents(self):
        for flags, preset in (([], capture.DEFAULT), (['--preset', 'detail-2048'], capture.DETAIL)):
            root = self.root.with_name(preset)
            with redirect_stdout(io.StringIO()) as stdout:
                self.assertEqual(capture.main(['queue', '--root', str(root), '--prefab', 'SYNTHETIC',
                                              '--entity', '7:3', '--pid', '1', *flags]), 0)
            intent = (Path(stdout.getvalue().strip()) / 'intent.json').read_bytes()
            self.assertEqual(intent, (root / 'request.json').read_bytes()); self.assertEqual(json.loads(intent)['preset'], preset)

    def test_detail_is_review_only_even_for_the_reviewed_coach_name(self):
        f = fixture(self.root, preset=capture.DETAIL, prefab=silhouette.COACH)
        rp = f / 'receipt.json'; r = json.loads(rp.read_bytes())
        r.update(appearance='approved', referenceRoot=str(silhouette.REFS))  # untrusted hints cannot bless it
        rp.write_text(json.dumps(r), encoding='utf8')
        with redirect_stdout(io.StringIO()) as stdout:
            self.assertEqual(capture.main(['verify', str(f)]), 2)
        info = json.loads(stdout.getvalue())
        self.assertEqual((info['status'], info['appearance']), ('review-required', 'not-judged'))
        self.assertEqual((info['width'], info['height']), (2048, 2048))
        self.assertEqual(info['profile'], capture.PRESETS[capture.DETAIL][1]); self.assertEqual(info['maskPixels'], [14000, 18000])
        for field in ('hdrpGridWith', 'hdrpGridWithout'):
            with self.subTest(field=field):
                r['views'][1][field] = [512, 512]; rp.write_text(json.dumps(r), encoding='utf8')
                with redirect_stderr(io.StringIO()) as stderr:
                    self.assertEqual(capture.main(['verify', str(f)]), 1)
                self.assertIn('non-native HDRP grid', stderr.getvalue()); r['views'][1][field] = [2048, 2048]

    def test_grid_mislabel_is_failure_not_review_or_silhouette(self):
        # Hash-correct 512 PNGs pretending to be native detail, with plausible 2048 readbacks.
        bad = fixture(self.root, preset=capture.DETAIL, png_size=512)
        with self.assertRaisesRegex(ValueError, 'expected one 2048 square RGBA PNG'): capture.verify(bad)
        rp = bad / 'receipt.json'; r = json.loads(rp.read_bytes())
        r['views'][1]['height'] = 512; rp.write_text(json.dumps(r), encoding='utf8')
        with self.assertRaisesRegex(ValueError, 'dimensions for preset'): capture.verify(bad)
        r['profile'] = silhouette.PROFILE; rp.write_text(json.dumps(r), encoding='utf8')
        with self.assertRaisesRegex(ValueError, 'mismatched capture profile'): capture.verify(bad)

    def test_old_512_receipt_cannot_fulfil_detail_intent(self):
        f = fixture(self.root)
        rp = f / 'receipt.json'; r = json.loads(rp.read_bytes()); r['schema'] = 1
        r.pop('preset'); r.pop('profile'); rp.write_text(json.dumps(r), encoding='utf8')
        for name in ('intent.json', 'claimed.json'):
            p = f / name; request = json.loads(p.read_bytes()); request['preset'] = capture.DETAIL
            p.write_text(json.dumps(request), encoding='utf8')
        with self.assertRaisesRegex(ValueError, 'differs from requested preset'): capture.verify(f)
        r['profile'] = capture.PRESETS[capture.DETAIL][1]; rp.write_text(json.dumps(r), encoding='utf8')
        with self.assertRaisesRegex(ValueError, 'legacy receipt cannot select a profile'): capture.verify(f)
        with self.assertRaisesRegex(ValueError, 'unknown capture preset'):
            capture.queue(self.root, 'A', 1, 1, 1, '4096')
        self.assertFalse((self.root / 'request.json').exists())

    def test_reviewed_coach_and_live_tree_negative(self):
        d = Path(__file__).with_name('fixtures') / 'tree-occluded'
        tree = json.loads((d / 'provenance.json').read_bytes())
        ref = json.loads((silhouette.REFS / 'index.json').read_bytes())[tree['prefab']]
        src = json.loads(silhouette.pinned(silhouette.REFS, ref['receiptSha256'], '.json'))
        capture.check_receipt(src)  # exact state/LOD/light/grid; not just two files labelled 'coach'
        self.assertEqual(src['runId'], '89e8a4f99f3b4c87b6c9bf64c4f60088')
        self.assertEqual([src['entityIndex'], src['entityVersion']], [65710, 71])
        with self.assertRaisesRegex(silhouette.ReviewRequired, 'own silhouette'):
            silhouette.reviewed_source(silhouette.REFS, src)

        bad_masks, good_masks = [], []
        for v in src['views']:
            sid = v['id']; p = d / (sid + '-mask.png')
            self.assertEqual(hashlib.sha256(p.read_bytes()).hexdigest(), tree['masks'][sid])
            with Image.open(p) as m: bad = m.getchannel('A')
            good = silhouette.reference_mask(silhouette.REFS, v, (capture.SIZE,) * 2)
            self.assertEqual(v['entityPosition'], [158, 600, 204])
            self.assertEqual(silhouette.count(good), 7500)
            self.assertEqual(good.getbbox(), (154, 236, 358, 276))
            self.assertFalse((silhouette.REFS / (v['imageSha256'] + '.png')).exists(), 'never pin coach RGB as a reference')
            with self.assertRaisesRegex(silhouette.IsolationFailure, 'differs from reviewed silhouette'):
                silhouette.match(bad, good, sid)
            bad_masks.append(bad); good_masks.append(good)
        # Metrics for the reviewed source, NOT a run verifying against itself.
        self.assertEqual(silhouette.coach_check(good_masks)['detached'], [0, 0])
        self.assertGreater(silhouette.detached(bad_masks[0]), .17); self.assertGreater(silhouette.detached(bad_masks[1]), .08)
        with self.assertRaisesRegex(silhouette.IsolationFailure, 'mirrored IoU=0.5555'):
            silhouette.coach_check(bad_masks)

    def test_negative_controls(self):
        for defect, msg in {'wrong-world':'schema/world', 'wrong-entity':'identity', 'wrong-run':'identity',
                            'missing-state':'duplicate state', 'duplicate-path':'output path', 'bad-sha':'sha256',
                            'missing-file':r'(No such file|cannot find)', 'duplicate-pixels':'duplicate image/mask pixels',
                            'stale-png':'stale', 'empty-mask':'empty/solid', 'whole-frame':'empty/solid',
                            'edge':'clipped', 'alpha-mismatch':'alpha differs', 'wrong-yaw':'actual view',
                            'wrong-light':'light', 'wrong-lod':'LOD', 'stale-receipt':'stale', 'failed-entity':'stale entity/version'}.items():
            with self.subTest(defect=defect):
                with self.assertRaisesRegex((ValueError, OSError), msg): capture.verify(fixture(self.root, defect))

    def test_no_clobber(self):
        a = capture.queue(self.root, 'A', 1, 2, 9)
        with self.assertRaises(FileExistsError): capture.queue(self.root, 'B', 1, 3, 9)
        self.assertEqual((self.root / 'request.json').read_bytes(), (a / 'intent.json').read_bytes())

    def test_no_output_path_from_prefab(self):
        d = capture.queue(self.root, '../../../a.prefab', 1, 2, 3)
        self.assertEqual(d.parent, self.root / 'runs')
        self.assertEqual({p.name for p in d.iterdir()}, {'intent.json'})


if __name__ == '__main__':
    if len(sys.argv) == 3 and sys.argv[1] == '--write-controls':
        root = Path(sys.argv[2]); root.mkdir(exist_ok=False, parents=True)
        with tempfile.TemporaryDirectory() as temp, offline(Path(temp)):
            refs, _ = synthetic_reference(root)
            for defect in (None, 'empty-mask', 'stale-png', 'duplicate-pixels', 'hidden-patch'):
                f = fixture(root, defect)
                try:
                    print(f'{defect or "synthetic-positive"} {f}: {capture.verify(f, reference_root=refs)}')
                    if defect: raise AssertionError('expected failure')
                except ValueError as exc:
                    if not defect: raise
                    print(f'{defect} {f}: FAIL {exc}')
    else:
        unittest.main()
