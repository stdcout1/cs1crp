"""Protocol tests: in-memory bridge, fake PID/lease/world/clock, file-only renderer. Never opens a game session."""
import io
import json
import os
import shutil
import tempfile
import time
import unittest
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock, patch

from PIL import Image
import capture
import parked
from test_capture import fixture, offline, write_pair


def read(path):
    return json.loads(path.read_bytes())


class Parked(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(); self.addCleanup(temp.cleanup)
        self.tmp = Path(temp.name); self.out = self.tmp / 'archive'; user = self.tmp / 'mock-user'
        self.guards = ExitStack(); self.addCleanup(self.guards.close); self.guards.enter_context(offline(user))
        # Keep the *real* env at :9. Exercise URL/lock policy separately on dictionaries, with no HTTP.
        self.envcheck = parked.check_environment
        self.mock(parked, 'check_environment', side_effect=lambda env: self.envcheck({}))
        self.mock(parked.subprocess, 'check_output', return_value='"Cities2.exe","77","Console","1","120 K"')
        (user / 'Mods').mkdir(parents=True); logs = user / 'Logs'; logs.mkdir()
        since = time.time() - 5
        self.record = dict(version=2, pid=19, owner=dict(pid=19, started=3.), token='lease-token', lane='fixture')
        self.lock = Mock(); self.lock._read.side_effect = lambda: self.record.copy()
        self.lock._is_my_owner.return_value = True; self.lock._lease_expired.return_value = False
        self.lock._process_start_time.side_effect = {19: 3., 77: since + 11644473600}.get
        stamp = datetime.fromtimestamp(since + 1).strftime('[%Y-%m-%d %H:%M:%S,%f] [INFO]  ')
        (logs / 'SceneFlow.log').write_text(stamp + 'Command line: mock\\Cities2.exe\n')
        (logs / 'Cs1crpStateCapture.log').write_text(stamp + 'Opted in; awaiting a fresh PID-bound request for the pinned test save\n')
        city = Mock(); city.user_data_path.return_value = user
        self.status = dict(process=True, phase='in-city', last_load=dict(mode='Game', purpose='LoadGame', is_save_load=True),
                           is_test_city=True, asset_kind='SaveGameMetadata', asset_guid=capture.PIN,
                           asset=f'CS1CRP Test City (SaveGameMetadata:{capture.PIN} $mock)', log_offset=0, loads=1)
        city.status.side_effect = lambda: self.status.copy()
        self.session = parked.Session(city, self.lock, 77, 'fixture')
        self.post = self.mock(parked, 'post', side_effect=self.bridge)
        self.mock(parked.time, 'sleep', side_effect=self.render)  # one fake frame; no real wait even for negatives
        self.rows = []; self.placed = 0; self.defect = None

    def mock(self, obj, member, **kwargs):
        return self.guards.enter_context(patch.object(obj, member, **kwargs))

    def bridge(self, route, body):
        if route == '/object/list':
            rows = [r.copy() for r in self.rows if r['prefab'] == body['prefab']]
            data = dict(count=len(rows), objects=rows)
        elif route == '/object/place':
            self.assertEqual(body, dict(prefab=body['prefab'], yaw=0, snapToTerrain=False, position=dict(x=158, y=600, z=204)))
            self.placed += 1
            row = dict(prefab=body['prefab'], entity=7+self.placed, version=3, position=body['position'])
            self.rows.append(row); data = dict(**row, spawned=1)
            if self.defect == 'post-place-world-change': self.status.update(loads=2)
            if self.defect == 'place-existing': data.update(entity=12, version=7)
        elif route == '/object/remove':
            self.assertEqual(set(body), {'entity', 'version'})
            old = len(self.rows); self.rows = [r for r in self.rows if parked.ident(r) != parked.ident(body)]
            data = dict(removed=old - len(self.rows))
            if self.defect == 'cleanup-unknown': data['removed'] = 0
        else:
            self.fail(f'unexpected bridge route: {route}')
        return dict(ok=True, data=dict(ok=True, **data))

    def render(self, _seconds):
        # Emulate the consumer of the real queue() bytes in temporary files; no generated image is live evidence.
        inbox = self.session.root / 'request.json'; q = read(inbox)
        folder = self.session.root / 'runs' / q['runId']; inbox.rename(folder / 'claimed.json')
        if q['entityVersion'] >= 10000:
            r = dict(**q, schema=2, status='failed', errors=[parked.STALE], views=[], expectedStateIds=list(capture.IDS),
                     profile=capture.PRESETS[q['preset']][1], saveGuid=capture.PIN, startedUtcMs=q['issuedUtcMs'], finishedUtcMs=q['issuedUtcMs'])
            if self.defect == 'negative-wrong-error': r['errors'] = ['wrong world']
            if self.defect == 'negative-PNG': (folder / 'stale.png').touch()
        else:
            src = fixture(self.tmp / 'synthetic', self.defect, preset=q['preset'], prefab=q['prefab'])
            r = read(src / 'receipt.json'); r.update(q, startedUtcMs=q['issuedUtcMs'], finishedUtcMs=q['issuedUtcMs']+1000)
            for v in r['views']:
                v['entityPosition'] = [158, 600, 204]
                if self.defect == 'offstage': v['entityPosition'][1] = 0
                if q['prefab'] == 'GOMP36PHCoach' and q['preset'] == capture.DEFAULT:
                    # Exercise the real exit-0 silhouette verifier using the known masks, NOT the original RGB or a new oracle.
                    refs = capture.silhouette.REFS
                    origin = read(refs / (read(refs / 'index.json')[q['prefab']]['receiptSha256'] + '.json'))
                    mv = next(m for m in origin['views'] if m['id'] == v['id'])
                    with Image.open(refs / (mv['maskSha256'] + '.png')) as m:
                        im = Image.new('RGBA', m.size)
                        for i, a in enumerate(m.getchannel('A').getdata()):
                            if a: im.putpixel((i % m.width, i // m.width), (i % 255, 2, 3, 255))
                        write_pair(folder, v, im, m)
                else:
                    for k in ('image', 'mask'): shutil.copy2(src / v[k], folder / v[k])
                for k in ('image', 'mask'):
                    stamp = (q['issuedUtcMs']+100)*1000000
                    os.utime(folder / v[k], ns=(stamp, stamp))
        (folder / 'receipt.json').write_text(json.dumps(r), encoding='utf8')

    def batch(self, names=None, preset=capture.DEFAULT, stale=False):
        r = parked.batch(self.session, names or ['GOEnviro500'], preset, stale, self.out)
        self.assertEqual(r, read(self.out / 'manifest.json')); return r

    def test_cli_multi_positive_negative_archives(self):
        self.assertEqual(parked.TOOLS, parked.REPO / 'tools')
        opened = self.mock(parked.Session, 'open', return_value=self.session)
        tools = self.tmp / 'integration-tools'
        with redirect_stdout(io.StringIO()):
            code = parked.main(['--pid', '77', '--lane', 'fixture', '--prefab', 'GOMP36PHCoach', '--prefab', 'GOEnviro500',
                                '--stale-negative', '--tools-dir', str(tools), '--out', str(self.out)])
        opened.assert_called_once_with(tools, 77, 'fixture')
        self.assertEqual(code, 2); r = read(self.out / 'manifest.json'); self.assertEqual(r['errors'], [])
        self.assertEqual([s['status'] for s in r['subjects']], ['verified-silhouette', 'review-required'])
        self.assertEqual(r['appearance'], 'not-judged'); self.assertFalse(self.rows)
        for i, row in enumerate(r['subjects'], 1):
            self.assertTrue(row['cleaned'] and row['staleRefused']); self.assertEqual(row['states'], list(capture.IDS))
            self.assertEqual(row['entity'], [7+i, 3]); dr = self.out / row['positive']; ng = self.out / row['negative']
            self.assertEqual(read(ng / 'receipt.json')['entityVersion'], 10003); self.assertEqual(list(ng.glob('*.png')), [])
            self.assertEqual(len(list(dr.glob('*.png'))), 4)
            for f in dr.iterdir():
                src = self.session.root / 'runs' / dr.name / f.name
                self.assertEqual(f.read_bytes(), src.read_bytes()); self.assertEqual(f.stat().st_mtime_ns, src.stat().st_mtime_ns)
        events = [json.loads(line) for line in (self.out / 'events.jsonl').read_text().splitlines()]
        for action in ['/object/place', 'queue-negative', 'queue-positive', '/object/remove']:
            records = [e for e in events if e['action'] == action]
            self.assertEqual([e[k]['token'] for e in records for k in ('before', 'after') if k in e], ['lease-token']*4)

    def test_silhouette_only_zero_and_detail_needs_review(self):
        r = self.batch(['GOMP36PHCoach']); self.assertEqual(r['exit'], 0); self.assertEqual(r['appearance'], 'not-judged')
        self.out = self.tmp / 'second'; r = self.batch(['GOMP36PHCoach'], capture.DETAIL)
        self.assertEqual(r['exit'], 2); v = read(self.out / r['subjects'][0]['positive'] / 'receipt.json')['views'][0]
        self.assertEqual(v['width'], 2048)

    def test_incomplete_and_cleanup_fail_even_if_another_needs_review(self):
        for defect in ('missing-state', 'negative-wrong-error', 'negative-PNG', 'offstage', 'cleanup-unknown'):
            with self.subTest(defect=defect):
                self.out = self.tmp / defect; self.defect = defect
                r = self.batch(['GOEnviro500', 'GOMP36PHCoach'], stale=True)
                self.assertEqual(r['exit'], 1); self.assertIn('missing/duplicate/unexpected batch subjects', r['errors'])
                self.assertEqual(len(r['subjects']), 1); self.assertFalse(self.rows)
                if defect == 'missing-state': self.assertEqual(r['subjects'][0]['states'], [capture.IDS[0]])
                if defect == 'cleanup-unknown': self.assertFalse(r['subjects'][0]['cleaned'])

    def test_no_overwrite_or_unknown_placement_cleanup(self):
        self.out.mkdir(); (self.out / 'keep').write_bytes(b'old')
        with self.assertRaises(FileExistsError): self.batch()
        self.post.assert_not_called(); self.assertEqual((self.out / 'keep').read_bytes(), b'old')
        self.rows = [dict(prefab='GOEnviro500', entity=12, version=7, position=dict(x=0,y=0,z=0))]
        self.defect = 'place-existing'; self.out = self.tmp / 'ambiguous'
        self.assertEqual(self.batch()['exit'], 1)
        self.assertNotIn('/object/remove', [c.args[0] for c in self.post.call_args_list])

    def test_timeout_archives_partial_and_no_new_request(self):
        self.mock(parked.time, 'monotonic', side_effect=[0, 56])
        r = self.batch(); self.assertEqual(r['exit'], 1); self.assertIn('timed out waiting for receipt', r['errors'][0])
        row = r['subjects'][0]; files = list((self.out / row['positive']).iterdir())
        self.assertEqual([p.name for p in files], ['intent.json'])
        self.assertEqual(files[0].read_bytes(), (self.session.root / 'request.json').read_bytes()); self.assertTrue(row['cleaned'])

    def test_lost_guard_after_place_no_removal_or_queue(self):
        self.defect = 'post-place-world-change'; r = self.batch(); self.assertEqual(r['exit'], 1)
        self.assertEqual([c.args[0] for c in self.post.call_args_list], ['/object/list', '/object/place'])
        self.assertFalse(self.session.root.exists()); self.assertFalse(r['subjects'][0]['cleaned'])
        self.status['loads'] = 1
        with self.assertRaisesRegex(ValueError, 'already lost'): self.session.gate()

    def test_gate_refuses_before_any_bridge(self):
        for defect in ('wrong-pid', 'different-guid', 'unpinned-kind', 'foreign-owner', 'expired', 'missing-lock', 'stale-owner', 'old-opt-in', 'old-scene'):
            with self.subTest(defect=defect), ExitStack() as guards:
                self.out = self.tmp / defect; self.session.first = None; self.session.unsafe = False
                if defect == 'wrong-pid': guards.enter_context(patch.object(self.session, 'pid', 78))
                if defect == 'different-guid': guards.enter_context(patch.dict(self.status, asset_guid='0'*32))
                if defect == 'unpinned-kind': guards.enter_context(patch.dict(self.status, asset_kind='SaveGameData'))
                if defect == 'foreign-owner': guards.enter_context(patch.object(self.lock._is_my_owner, 'return_value', False))
                if defect == 'expired': guards.enter_context(patch.object(self.lock._lease_expired, 'return_value', True))
                if defect == 'missing-lock': guards.enter_context(patch.dict(self.record, clear=True))
                if defect == 'stale-owner': guards.enter_context(patch.dict(self.record['owner'], started=9.))
                if defect.startswith('old-'):
                    path = self.session.userdata / 'Logs' / ('SceneFlow.log' if defect == 'old-scene' else 'Cs1crpStateCapture.log')
                    original = path.read_bytes(); guards.callback(path.write_bytes, original)
                    path.write_bytes(b'[2000-01-01 00:00:00,000]' + original.split(b']', 1)[1])
                self.assertEqual(self.batch()['exit'], 1); self.post.assert_not_called()

    def test_environment_cli_and_inbox_fail_closed(self):
        self.envcheck({}); self.envcheck(dict(CS2_BRIDGE_BASE=parked.LOCAL))
        for k in ['CS2_BRIDGE_BASE', 'CS2_BRIDGE_URL', 'CS1CRP_GAMELOCK_DIR']:
            with self.assertRaises(ValueError): self.envcheck({k: 'other'})
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as exc:
            parked.main(['--prefab', 'GOMP36PHCoach', '--lane', 'fixture'])
        self.assertEqual(exc.exception.code, 1)
        self.session.root.mkdir(); inbox = self.session.root / 'request.json'; inbox.write_bytes(b'original')
        self.assertEqual(self.batch()['exit'], 1); self.assertEqual(inbox.read_bytes(), b'original'); self.post.assert_not_called()


if __name__ == '__main__':
    unittest.main()
