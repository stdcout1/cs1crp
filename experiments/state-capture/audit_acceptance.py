"""Replay the recorded 1.7.0f1 vehicle acceptance offline; no game or bridge.

Run from the repository root: python experiments/state-capture/audit_acceptance.py
Set CS1CRP_CAPTURE_ARCHIVE to the directory holding the three original batches
if it is not under out/asset-lab. Missing evidence fails; it never self-baselines.
The detail profile must still return review-required, not automatic approval.
"""
import copy
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest

import capture
import parked

ROOT = Path(__file__).resolve().parents[2]
LAB = Path(os.environ.get('CS1CRP_CAPTURE_ARCHIVE', ROOT / 'out/asset-lab/20261214-171511'))
EXPECTED = {
    'cold512': ['GOMP36PHCoach'],
    'cold-detail': ['GOMP36PH', 'GOMP36PHCoach', 'GOMP36PHCab', 'GOMP36PHBikeCoach', 'GOMCID4505'],
    'cold-ports': ['TTCT1SubwayCar', 'TTCT1Subway', 'TTCOrionVII', 'GOMCID4505', 'TTCNovaLFS', 'GOEnviro500'],
}


class RecordedAcceptance(unittest.TestCase):
    def checked_json(self, path, digest):
        raw = path.read_bytes()
        self.assertEqual(hashlib.sha256(raw).hexdigest(), digest, path)
        return json.loads(raw)

    def receipt(self, directory, batch, row, ref, kind):
        run = directory / kind / Path(ref[kind]).name
        self.assertEqual(run.relative_to(directory.parent).as_posix(), row[kind])
        self.assertEqual(row[kind], ref[kind])
        key = 'receiptSha256' if kind == 'positive' else 'negativeReceiptSha256'
        receipt = self.checked_json(run / 'receipt.json', ref[key])
        intent = (run / 'intent.json').read_bytes()
        self.assertEqual(intent, (run / 'claimed.json').read_bytes())
        i, version = ref['entity']
        for record in (receipt, json.loads(intent)):
            self.assertEqual(record['runId'], run.name)
            self.assertEqual(record['pid'], batch['pid'])
            self.assertEqual(record['prefab'], ref['prefab'])
            self.assertEqual(record['preset'], batch['preset'])
            self.assertEqual(record['entityIndex'], i)
            self.assertEqual(record['entityVersion'], version + (10000 if kind == 'negative' else 0))
        self.assertEqual(receipt['saveGuid'], capture.PIN)
        self.assertEqual(receipt['expectedStateIds'], list(capture.IDS))
        return run, receipt

    def test_original_batches(self):
        index = json.loads((ROOT / 'docs/results/parked.json').read_bytes())
        self.assertEqual(index['saveGuid'], capture.PIN)
        self.assertEqual(index['states'], list(capture.IDS))
        self.assertEqual(index['appearance'], 'not-judged')
        self.assertEqual([b['batch'] for b in index['batches']], list(EXPECTED))
        seen = set()
        for batch in index['batches']:
            name = batch['batch']
            folder = LAB / name
            plan = self.checked_json(folder / 'plan.json', batch['planSha256'])
            self.assertEqual(plan['expectedPrefabs'], EXPECTED[name])
            self.assertEqual(plan['expectedStateIds'], list(capture.IDS))
            self.assertTrue(plan['staleNegative'])
            for key in ('pid', 'preset'):
                self.assertEqual(plan[key], batch[key])
            self.assertEqual(plan['saveGuid'], capture.PIN)
            manifest = self.checked_json(folder / 'manifest.json', batch['manifestSha256'])
            self.assertEqual(parked.finish(plan, manifest['subjects'], []), manifest)
            self.assertEqual(manifest['exit'], 0 if name == 'cold512' else 2)
            self.assertEqual([s['prefab'] for s in batch['subjects']], EXPECTED[name])
            self.assertEqual(len(manifest['subjects']), len(EXPECTED[name]))
            for i, ref in enumerate(batch['subjects']):
                row = manifest['subjects'][i]
                with self.subTest(batch=name, prefab=ref['prefab']):
                    for key in ('prefab', 'entity', 'status'):
                        self.assertEqual(row[key], ref[key])
                    directory = folder / f'{i+1:02d}'
                    neg, bad = self.receipt(directory, batch, row, ref, 'negative')
                    self.assertEqual(bad['errors'], [parked.STALE])
                    self.assertEqual(bad['status'], 'failed')
                    self.assertEqual(bad['views'], [])
                    self.assertFalse(list(neg.rglob('*.png')))
                    run, receipt = self.receipt(directory, batch, row, ref, 'positive')
                    seen.update((neg.name, run.name))
                    self.assertLessEqual(bad['finishedUtcMs'], receipt['issuedUtcMs'])
                    self.assertEqual(row['runId'], run.name)
                    self.assertTrue(all(parked.on_stage(v['entityPosition']) for v in receipt['views']))
                    if name == 'cold512':
                        facts = capture.verify(run)
                        self.assertEqual(facts['status'], 'verified-silhouette')
                    else:
                        with self.assertRaises(capture.silhouette.ReviewRequired) as review:
                            capture.verify(run)
                        facts = review.exception.facts
                        self.assertEqual((facts['width'], facts['height']), (2048, 2048))
                    for key in ('maskPixels', 'captureMs'):
                        self.assertEqual(facts[key], ref[key])
        self.assertEqual(len(seen), 24, 'all twelve placements require two distinct run IDs')

    def test_bad_receipts_do_not_reach_review(self):
        # Exercise the verifier itself, not just rejection by the independent
        # receipt digest above. Copy the PNGs with their original timestamps.
        original = LAB / 'cold-ports/01/positive/4721741f59394072bb5814efe22149ea'
        with tempfile.TemporaryDirectory() as temp:
            run = Path(temp) / original.name
            shutil.copytree(original, run)
            with self.assertRaises(capture.silhouette.ReviewRequired):
                capture.verify(run)
            path = run / 'receipt.json'
            receipt = json.loads(path.read_bytes())
            for fault in ('missing', 'duplicate', 'grid', 'prefab', 'entity', 'light', 'digest'):
                with self.subTest(fault=fault):
                    data = copy.deepcopy(receipt)
                    views = data['views']
                    if fault == 'missing':
                        views.pop()
                    elif fault == 'duplicate':
                        views[1] = views[0]
                    elif fault == 'grid':
                        views[0]['hdrpGridWithout'] = [512, 512]
                    elif fault == 'prefab':
                        data['prefab'] = 'GOMP36PH'
                    elif fault == 'entity':
                        data['entityIndex'] += 1
                    elif fault == 'light':
                        views[0]['timeOfDay'] = 22
                    elif fault == 'digest':
                        views[0]['imageSha256'] = 'f' * 64
                    path.write_text(json.dumps(data), encoding='utf-8')
                    with self.assertRaises(ValueError) as error:
                        capture.verify(run)
                    self.assertNotIsInstance(error.exception, capture.silhouette.ReviewRequired)


if __name__ == '__main__':
    unittest.main()
