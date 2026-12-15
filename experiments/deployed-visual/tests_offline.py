"""Isolated checks. Run directly: no repository test discovery or game fixture."""
import contextlib
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
import urllib.request

import numpy as np
from PIL import Image

import deployed as d
import family


def setUpModule():
    stack = contextlib.ExitStack(); unittest.addModuleCleanup(stack.close)
    local = d.HERE/'local'; local.mkdir(exist_ok=True)
    userdata = stack.enter_context(tempfile.TemporaryDirectory(dir=local))
    stack.enter_context(patch.dict(os.environ, {'CSII_INSTALLATIONPATH': str(Path(userdata)/'not-installed'),
                                               'CSII_USERDATAPATH': userdata, 'CS2_BRIDGE_BASE': 'http://127.0.0.1:9'}))
    denied = Mock(side_effect=AssertionError('no game, network, or subprocess in offline unit tests'))
    city = Mock(boot=denied, _bridge=denied)
    stack.enter_context(patch.dict(sys.modules, {'testcity': city, 'tools.testcity': city}))
    stack.enter_context(patch.object(subprocess, 'Popen', denied))
    stack.enter_context(patch.object(urllib.request, 'urlopen', denied))
    stack.enter_context(patch.object(socket.socket, 'connect', denied))


class CoachChecks(unittest.TestCase):
    def test_seed_not_filename_and_no_duplicates(self):
        local = d.HERE/'local'; local.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=local) as t:
            p = Path(t); truth = p/'old_name.Geometry'; truth.write_bytes(b'123')
            (p/'old_name.Geometry.cid').write_text(d.VEHICLE)
            (p/(d.VEHICLE+'.Geometry')).write_bytes(b'wrong')
            self.assertEqual(d.Seed(p).get('geo',d.VEHICLE,'.Geometry'), b'123')
            (p/'other.Geometry.cid').write_text(d.VEHICLE)
            with self.assertRaisesRegex(ValueError, 'got 2'):
                d.Seed(p).get('geo',d.VEHICLE,'.Geometry')

    def test_pinned_vehicle_is_not_a_name_or_mesh_guess(self):
        # The two coach types can have byte-identical geometry, but a different
        # vehicle CID/class/name is never an acceptable substitute.
        bike = 'GOMP36PHBikeCoach'; bike_cid, bike_class = d.GO_FAMILY[bike]
        with tempfile.TemporaryDirectory(dir=d.HERE/'local') as tmp:
            root = Path(tmp); path = root/'arbitrary.Prefab'
            path.with_suffix('.Prefab.cid').write_text(bike_cid)
            path.write_text(json.dumps({'name': bike, 'active': True, '$type': 'wrong-class'}))
            with self.assertRaisesRegex(ValueError, 'wrong vehicle identity'):
                d.load(root, 0, None, bike)
            with self.assertRaisesRegex(ValueError, f'vehicle CID {d.VEHICLE} in seed, got 0'):
                d.load(root, 0, None, d.COACH)
            path.write_text(json.dumps({'name': d.COACH, 'active': True, '$type': bike_class}))
            with self.assertRaisesRegex(ValueError, 'wrong vehicle identity'):
                d.load(root, 0, None, bike)

    def test_native_orientation_and_nearer_flank(self):
        # Two parallel rectangular flanks with different V directions and four texels.
        tex = np.arange(12, dtype='u1').reshape(2,2,3)
        corners = [(0,0),(0,1),(1,1),(1,0)]  # (y,z)
        pos = np.array([[x,y,z] for x in (-1,1) for y,z in corners])
        uv = np.array([[z,y if x == 1 else 1-y] for x in (-1,1) for y,z in corners])
        f = np.array([[0,1,2],[0,2,3],[4,5,6],[4,6,7]])
        for eye in (1,-1):
            im,n = d.flank(pos,uv,f,tex,eye,(16,16)); self.assertGreater(n,0)
            a = np.asarray(im)
            for row,y in [(4,1),(12,0)]:
                for col,z in [(4,0),(12,1)]:
                    self.assertEqual(a[row,col].tolist(),(tex[y,z] if eye == 1 else tex[1-y,1-z]).tolist())
        with self.assertRaisesRegex(ValueError,'empty or uniform flank'):
            d.flank(pos,uv,f,np.full_like(tex,128),1,(16,16))

    def test_saved_state_and_refusals(self):
        out = d.HERE/'evidence'
        read = lambda p: json.loads(p.read_text())
        receipts = [read(out/key/'receipt.json') for key in ('lod0','lod1','mirror')]
        zero,one,mirror = receipts
        for name,r in zip(('lod0','lod1','mirror'), receipts):
            self.assertEqual(r['inputs']['vehicle']['cid'], d.VEHICLE)
            self.assertEqual(r['inputs']['base_color']['cid'], r['surface_slots']['_BaseColorMap'])
            for v in r['views'].values():
                path = out/name/v['png']; self.assertEqual(d.sha(path.read_bytes()),v['sha256_png'])
                with Image.open(path) as im:
                    self.assertEqual(list(im.size),r['state']['size']); self.assertEqual(d.sha(im.tobytes()),v['sha256_rgb'])
                self.assertGreater(v['covered_pixels'],200_000)
        self.assertEqual([(r['state']['lod'],r['vertices'],r['triangles']) for r in (zero,one)],[(0,1754,1226),(1,763,513)])
        self.assertNotEqual(zero['inputs']['geometry']['cid'],one['inputs']['geometry']['cid'])
        self.assertNotEqual(zero['inputs']['surface']['cid'],one['inputs']['surface']['cid'])
        self.assertEqual(mirror['changed_inputs'],['geometry'])
        self.assertEqual(mirror['matches_reference'],{'right':False,'left':False})
        data = read(out/'probe.json'); self.assertTrue(data['all_root_inputs_byte_identical_after'])
        self.assertEqual(data['runs']['repeat_copy']['status'],0); self.assertEqual(data['runs']['uv_mirror']['status'],2)
        for key in ('wrong_vehicle','bound_wrong_map','empty_geometry','wrong_lod_comparison','undeclared_lod','lod1_as_lod0'):
            self.assertEqual(data['runs'][key]['status'],1); self.assertIn('refused:',data['runs'][key]['stderr'])
        for view,delta in data['mirror_vs_deployed'].items():
            with Image.open(out/'lod0'/f'{view}.png') as a, Image.open(out/'mirror'/f'{view}.png') as b:
                y,x = np.where((np.asarray(a) != np.asarray(b)).any(2))
            self.assertEqual(len(x),delta['changed_pixels']); self.assertEqual(len(x),1331)
            self.assertEqual([x.min(),y.min(),x.max(),y.max()],delta['inclusive_bbox'])


class FamilyChecks(unittest.TestCase):
    reference = d.HERE/'evidence'/'family'

    def test_family_receipts_and_stored_flanks(self):
        counts = {'GOMP36PH': [(2378,1770),(1197,619),(580,300)],
                  **{s: [(1754,1226),(763,513)] for s in (d.COACH,'GOMP36PHCab','GOMP36PHBikeCoach')}}
        run = json.loads((self.reference/'family.json').read_text())
        self.assertEqual(set(counts), set(family.ROOTS)); self.assertEqual(set(counts), set(d.GO_FAMILY))
        self.assertEqual(set(run['states']), {f'{a}/lod{i}' for a,pairs in counts.items() for i in range(len(pairs))})
        self.assertEqual(set(run['first_undeclared']), {f'{a}/lod{len(pairs)}' for a,pairs in counts.items()})
        self.assertEqual(run['returncode'],0); self.assertEqual(run['errors'],[])
        receipts = {}
        for a,pairs in counts.items():
            neg = run['first_undeclared'][f'{a}/lod{len(pairs)}']
            self.assertFalse(neg['output_created']); self.assertIn('not declared',neg['error'])
            for i,expected in enumerate(pairs):
                key = f'{a}/lod{i}'; state = run['states'][key]; self.assertEqual(state['result'],'captured')
                path = self.reference/state['receipt']; r = receipts[key] = json.loads(path.read_text())
                self.assertEqual((r['state']['asset'],r['state']['lod'],r['state']['vehicle']), (a,i,d.GO_FAMILY[a][0]))
                self.assertEqual(r['inputs']['vehicle']['cid'],d.GO_FAMILY[a][0])
                self.assertEqual(len(r['declared_render_cids']),len(pairs))
                self.assertEqual(r['inputs'][f'render_lod{i}']['cid'],r['declared_render_cids'][i])
                self.assertEqual(r['inputs']['base_color']['cid'],r['surface_slots']['_BaseColorMap'])
                self.assertEqual((r['vertices'],r['triangles']),expected)
                self.assertEqual(set(r['views']),set(d.VIEWS))
                for v in r['views'].values():
                    png = path.parent/v['png']; self.assertEqual(d.sha(png.read_bytes()),v['sha256_png'])
                    with Image.open(png) as im:
                        self.assertEqual(im.size,d.SIZE); self.assertEqual(d.sha(im.tobytes()),v['sha256_rgb'])
                    self.assertGreater(v['covered_pixels'],0)
        for i in (0,1):
            coach = receipts[f'{d.COACH}/lod{i}']; bike = receipts[f'GOMP36PHBikeCoach/lod{i}']
            prior = json.loads((self.reference.parent/f'lod{i}'/'receipt.json').read_text())
            self.assertEqual(coach['inputs'],prior['inputs'])
            self.assertEqual(coach['inputs']['geometry']['sha256'],bike['inputs']['geometry']['sha256'])
            self.assertNotEqual(coach['inputs']['geometry']['cid'],bike['inputs']['geometry']['cid'])
            for view in d.VIEWS:
                self.assertEqual(coach['views'][view]['sha256_rgb'],prior['views'][view]['sha256_rgb'])
                self.assertNotEqual(coach['views'][view]['sha256_rgb'],bike['views'][view]['sha256_rgb'])

    def test_truncated_prior_index_refused_before_writing(self):
        with tempfile.TemporaryDirectory(dir=d.HERE/'local') as tmp:
            base = Path(tmp); prior = base/'prior'; prior.mkdir()
            shutil.copyfile(self.reference/'family.json',prior/'family.json')  # no per-state receipts
            with self.assertRaisesRegex(ValueError,'incomplete prior family index or receipt set'):
                family.survey(base/'seed',base/'out',d.DEFAULT_LIB,prior)
            self.assertFalse((base/'out').exists())

    @unittest.skipUnless(os.environ.get('CS1CRP_GO_TEST_SNAPSHOT'), 'requires an explicit local copy of the measured family')
    def test_real_family_controls_on_disposable_copy(self):
        local = (d.HERE/'local').resolve(); src = Path(os.environ['CS1CRP_GO_TEST_SNAPSHOT']).resolve(strict=True)
        self.assertTrue(src.is_relative_to(local) and src != local, 'use only a snapshot copy under local/')
        with tempfile.TemporaryDirectory(dir=local) as tmp:
            seed = Path(tmp)/'seed'; seed.mkdir()
            for folder in family.ROOTS.values():
                shutil.copytree(src/folder,seed/folder)
            def original(asset):
                return json.loads((self.reference/asset/'lod0'/'receipt.json').read_text())
            def blob(asset, role):
                return seed/family.ROOTS[asset]/original(asset)['inputs'][role]['path']

            # Valid BC7 (same dimensions/format), wrong livery. Only the two bike
            # LODs bind this CID; the normal coach and engine must not change.
            bike = 'GOMP36PHBikeCoach'; shutil.copyfile(blob(d.COACH,'base_color'),blob(bike,'base_color'))
            r = family.survey(seed, Path(tmp)/'swap', d.DEFAULT_LIB, self.reference)
            self.assertEqual(r['returncode'],2); self.assertEqual(r['errors'],[])
            for key,s in r['states'].items():
                hit = key.startswith(bike+'/')
                self.assertEqual(s['result'],'changed' if hit else 'same')
                self.assertEqual(s['changed_inputs'],['base_color'] if hit else [])
                receipt = json.loads((Path(tmp)/'swap'/s['receipt']).read_text())
                self.assertEqual(receipt['matches_reference'],dict.fromkeys(d.VIEWS,not hit))
            wrong = Path(tmp)/'wrong-member'
            with self.assertRaisesRegex(ValueError,'reference state/asset/LOD mismatch'):
                d.run(seed/family.ROOTS[bike],0,d.DEFAULT_LIB,wrong,self.reference/d.COACH/'lod0'/'receipt.json',bike)
            self.assertFalse(wrong.exists())

            # Remove the engine's LOD2 declaration *without* removing its prefab,
            # geometry or map. A successful two-LOD run is incomplete vs the prior.
            engine = 'GOMP36PH'; path = blob(engine,'render_lod0'); last = original(engine)['declared_render_cids'][-1]
            pattern = (rb'("m_LodMeshes"\s*:\s*\{[^{}]*?"\$rlength"\s*:\s*)2'
                       rb'(\s*,\s*"\$rcontent"\s*:\s*\[\s*\$fstrref:"CID:[0-9a-f]{32}")'
                       rb'\s*,\s*\$fstrref:"CID:' + last.encode('ascii') + rb'"')
            data,n = re.subn(pattern,rb'\g<1>1\2',path.read_bytes()); self.assertEqual(n,1); path.write_bytes(data)
            r = family.survey(seed,Path(tmp)/'removed',d.DEFAULT_LIB,self.reference)
            self.assertEqual(r['returncode'],1); self.assertNotIn(engine+'/lod2',r['states'])
            self.assertIn("missing=['GOMP36PH/lod2']",r['errors'][0]); self.assertFalse((Path(tmp)/'removed'/engine/'lod2').exists())


if __name__ == '__main__':
    unittest.main(verbosity=2)
