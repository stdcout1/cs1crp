"""Place, capture and remove parked vehicles in an already opted-in, leased test city. Never boots."""
import argparse
import csv
import http.client
import io
import json
import math
import os
import re
import shutil
import subprocess
import sys
import time
import uuid
from contextlib import contextmanager, redirect_stdout, redirect_stderr
from datetime import datetime
from pathlib import Path

import capture
from capture import require

REPO = Path(__file__).resolve().parents[2]
TOOLS = REPO / 'tools'
LOCAL = 'http://127.0.0.1:8787'
PREFABS = ('GOMP36PHCoach', 'GOMP36PH', 'GOMP36PHCab', 'GOMP36PHBikeCoach', 'TTCT1Subway',
           'TTCT1SubwayCar', 'GOEnviro500', 'GOMCID4505', 'TTCNovaLFS', 'TTCOrionVII')
STAGE = dict(x=158, y=600, z=204)
STALE = 'stale entity/version or not a placed vehicle'


def write(path, value):
    with path.open('x', encoding='utf8') as f:
        json.dump(value, f, indent=2, allow_nan=False)


def ident(row):
    pair = row['entity'], row['version']
    require(all(type(n) is int and 0 < n < 2**31 for n in pair), 'invalid entity/version')
    return pair


def post(route, body):
    # No proxies, redirects, configurable destinations, launch or retry on a lost reply.
    conn = http.client.HTTPConnection('127.0.0.1', 8787, timeout=20)
    try:
        conn.request('POST', route, json.dumps(body), {'Content-Type': 'application/json'})
        reply = conn.getresponse()
        require(reply.status == 200, f'{route}: HTTP {reply.status}')
        return json.loads(reply.read())
    finally:
        conn.close()


def check_environment(env):
    require(not env.get('CS1CRP_GAMELOCK_DIR'), 'refusing a redirected game lock')
    require(all(env.get(k, LOCAL) == LOCAL for k in ('CS2_BRIDGE_BASE', 'CS2_BRIDGE_URL')), 'not the local bridge')


def current_markers(userdata, status, started):
    # File mtimes alone can be fresh for stale lines in an appended log. Bind the actual markers.
    logs = userdata / 'Logs'
    lines = (logs / 'SceneFlow.log').read_text(encoding='utf-8-sig', errors='replace').splitlines()
    scene = lines[status['log_offset']]
    require('Command line:' in scene, 'cannot identify current SceneFlow session')
    tag = 'Opted in; awaiting a fresh PID-bound request for the pinned test save'
    opt = next((s for s in reversed((logs / 'Cs1crpStateCapture.log').read_text(encoding='utf-8-sig').splitlines())
                if re.search(r'\[INFO\]\s+' + re.escape(tag) + r'\s*$', s)), '')
    for label, line in [('SceneFlow session', scene), ('capture opt-in', opt)]:
        match = re.match(r'^\[([\d-]+ [\d:,]+)\]', line)
        require(match, f'missing timestamped {label}')
        stamp = datetime.strptime(match[1], '%Y-%m-%d %H:%M:%S,%f').timestamp()
        # gamelock's Windows GetProcessTimes returns seconds since 1601, not Unix seconds.
        require(started - 11644473600 - .001 <= stamp <= time.time() + 1, f'{label} is not from this process')
    return [scene.split(']')[0][1:], opt.split(']')[0][1:]]


class Session:
    def __init__(self, city, lock, pid, lane):
        self.city, self.lock, self.pid, self.lane = city, lock, pid, lane
        self.userdata = city.user_data_path()
        self.root = self.userdata / 'Mods' / 'Cs1crpStateCapture'
        self.first = None
        self.unsafe = False

    def gate(self):
        """Sticky: after losing the world/lease, even an exact-index cleanup is unsafe."""
        require(not self.unsafe, 'session guard already lost; refusing further actions')
        self.unsafe = True
        gl = self.lock
        check_environment(os.environ)
        rec = gl._read()
        require(rec.get('version') == 2 and rec['lane'] == self.lane and rec['token'] and
                gl._is_my_owner(rec) and not gl._lease_expired(rec), 'fresh shared lease not owned by this caller/lane')
        owner = rec['owner']
        require(rec['pid'] == owner['pid'] and owner['started'] is not None and gl._process_start_time(owner['pid']) == owner['started'],
                'unproven lock owner start time')
        raw = subprocess.check_output(['tasklist', '/FI', 'IMAGENAME eq Cities2.exe', '/NH', '/FO', 'CSV'], text=True, timeout=10)
        pids = [int(r[1]) for r in csv.reader(raw.splitlines()) if len(r) > 1 and r[0].lower() == 'cities2.exe']
        require(pids == [self.pid], f'expected only Cities2.exe PID {self.pid}, got {pids}')
        started = gl._process_start_time(self.pid)
        require(started is not None, 'cannot bind game process start time')
        st = self.city.status()
        require(st['process'] is True and st['phase'] == 'in-city' and st['is_test_city'] is True and
                st['last_load'] == dict(mode='Game', purpose='LoadGame', is_save_load=True) and
                (st['asset_kind'], st['asset_guid']) == ('SaveGameMetadata', capture.PIN) and
                st['asset'].startswith(f'CS1CRP Test City (SaveGameMetadata:{capture.PIN} '), 'not the loaded pinned SaveGameMetadata')
        proof = dict(pid=self.pid, gameStarted=started, lane=self.lane, owner=owner, token=rec['token'], asset=st['asset'],
                     sessionOffset=st['log_offset'], load=st['loads'], markerTimes=current_markers(self.userdata, st, started))
        require(self.first is None or self.first == proof, 'world, process or lease changed during batch')
        self.first = proof
        self.unsafe = False
        return proof

    @classmethod
    def open(cls, tools, pid, lane):
        require(os.name == 'nt', 'Windows fixture required')
        tools = tools.resolve(strict=True)
        sys.path.insert(0, str(tools))
        import gamelock, testcity
        for mod in (gamelock, testcity):
            require(Path(mod.__file__).resolve().parent == tools, 'wrong integration tools checkout')
        return cls(testcity, gamelock, pid, lane)


class Trial:
    def __init__(self, session, evidence, row, preset, log):
        self.session, self.dir, self.row, self.preset, self.log = session, evidence, row, preset, log
        self.name = row['prefab']

    def event(self, action, **data):
        print(json.dumps(dict(utcMs=time.time_ns() // 1000000, prefab=self.name, action=action, **data)), file=self.log, flush=True)

    @contextmanager
    def checked(self, action):
        try:
            self.event(action, before=self.session.gate())
            try:
                yield
            finally:
                self.event(action, after=self.session.gate())
        except Exception as ex:
            self.event(action, error=str(ex))
            raise

    def bridge(self, route, body):
        with self.checked(route):
            self.event(route, request=body)
            env = post(route, body)
            self.event(route, reply=env)
            require(env.get('ok') is True and env['data'].get('ok') is True, f'{route} rejected: {env}')
            return env['data']

    def objects(self):
        data = self.bridge('/object/list', dict(prefab=self.name, limit=2000))
        rows = data['objects']
        require(len(rows) == data['count'] < 2000 and all(o['prefab'] == self.name for o in rows), 'ambiguous/truncated object list')
        by_id = {ident(o): o for o in rows}
        require(len(by_id) == len(rows), 'duplicate object in list')
        return by_id

    def pair(self, index, version, negative=False):
        which = 'negative' if negative else 'positive'
        folder = None
        try:
            with self.checked('queue-' + which):
                folder = capture.queue(self.session.root, self.name, index, version, self.session.pid, self.preset)
                archive = self.dir / which / folder.name
                self.row[which] = f'{self.dir.name}/{which}/{folder.name}'
                self.event(which, source=str(folder), archive=str(archive))
            deadline = time.monotonic() + 55
            while not (folder / 'receipt.json').is_file():
                require(time.monotonic() < deadline, f'{which}: timed out waiting for receipt')
                time.sleep(.1)
        finally:
            if folder is not None:
                # Even a failed or partial capture is evidence. Never follow a link into unrelated files.
                capture.local(folder)
                for f in folder.iterdir():
                    capture.local(f); require(f.is_file(), 'unexpected capture subdirectory')
                shutil.copytree(folder, archive, copy_function=shutil.copy2, symlinks=True)
        with redirect_stdout(io.StringIO()) as stdout, redirect_stderr(io.StringIO()) as stderr:
            code = capture.main(['verify', str(archive)])
        write(self.dir / (which + '-verify.json'), dict(exit=code, stdout=stdout.getvalue(), stderr=stderr.getvalue()))
        raw = (archive / 'intent.json').read_bytes()
        intent = json.loads(raw); r = json.loads((archive / 'receipt.json').read_bytes())
        require((archive / 'claimed.json').read_bytes() == raw and all(record[k] == v for record in (intent, r) for k, v in
                dict(runId=folder.name, pid=self.session.pid, prefab=self.name, entityIndex=index, entityVersion=version).items()),
                'capture not bound to the placed subject, request and PID')
        require(r['saveGuid'] == capture.PIN and intent['preset'] == self.preset and r['expectedStateIds'] == list(capture.IDS), 'wrong capture contract')
        if negative:
            require(code == 1 and r['status'] == 'failed' and r['errors'] == [STALE] and r['views'] == [] and
                    {f.name for f in archive.iterdir()} == {'intent.json', 'claimed.json', 'receipt.json'} and
                    r['issuedUtcMs'] == intent['issuedUtcMs'] and 0 <= r['startedUtcMs'] - r['issuedUtcMs'] <= 60000 and
                    0 <= r['finishedUtcMs'] - r['startedUtcMs'] <= 45000 and
                    ((r['schema'] == 1 and 'profile' not in r and 'preset' not in r and self.preset == capture.DEFAULT) or
                     (r['schema'] == 2 and r['preset'] == self.preset and r['profile'] == capture.PRESETS[self.preset][1])),
                    'not a fresh stale-version refusal with zero images')
            self.row['staleRefused'] = True
            return
        self.row['states'] = [v['id'] for v in r['views']]
        require(code in (0, 2), f'positive verification failed: {stderr.getvalue() or stdout.getvalue()}')
        verdict = json.loads(stdout.getvalue())
        require(verdict['runId'] == folder.name and verdict['status'] == ('verified-silhouette' if code == 0 else 'review-required') and
                verdict['appearance'] == 'not-judged' and verdict['capture'] == 'verified-pixels' and
                (code != 0 or self.preset == capture.DEFAULT), 'unexpected positive verdict')
        require(all(on_stage(v['entityPosition']) for v in r['views']), 'capture left model stage')
        self.row.update(status=verdict['status'], runId=folder.name)

    def run(self, stale):
        before = self.objects()
        require(not any(all(abs(o['position'][k] - STAGE[k]) < 5 for k in ('x', 'z')) for o in before.values()), 'model stage occupied')
        place = self.bridge('/object/place', dict(prefab=self.name, position=STAGE, yaw=0, snapToTerrain=False))
        key = ident(place)
        require(type(place['spawned']) is int and place['spawned'] == 1 and place['prefab'] == self.name and key not in before,
                'placement did not return one fresh exact subject; inspect journal, no guessed cleanup')
        self.row['entity'] = list(key)
        try:
            objects = self.objects()
            require(objects.keys() - before.keys() == {key}, 'placement not confirmed as sole new identity')
            exact = objects[key]
            write(self.dir / 'exact.json', exact)
            require(on_stage([exact['position'][k] for k in ('x', 'y', 'z')]), 'placement missed elevated stage')
            if stale:
                self.pair(key[0], key[1] + 10000, negative=True)
            self.pair(*key)
        finally:
            require(key in self.objects(), 'exact placed prefab/entity/version not present for cleanup; no guessed removal')
            data = self.bridge('/object/remove', dict(entity=key[0], version=key[1]))
            require(type(data['removed']) is int and data['removed'] == 1 and self.objects().keys() == before.keys(), 'cleanup not confirmed')
            self.row['cleaned'] = True


def on_stage(xyz):
    return len(xyz) == 3 and math.dist(xyz, (STAGE['x'], STAGE['y'], STAGE['z'])) < .05


def finish(plan, rows, errors):
    if not rows or [r['prefab'] for r in rows] != plan['expectedPrefabs']:
        errors.append('missing/duplicate/unexpected batch subjects')
    for r in rows:
        if (r['states'] != plan['expectedStateIds'] or not r['cleaned'] or r['status'] not in ('verified-silhouette', 'review-required') or
                (plan['staleNegative'] and not r.get('staleRefused'))):
            errors.append(f"{r['prefab']}: incomplete states, verification, negative or cleanup")
    code = 1 if errors else 2 if any(r['status'] == 'review-required' for r in rows) else 0
    return dict(**plan, subjects=rows, appearance='not-judged', errors=errors, exit=code,
                status={0:'verified-silhouette', 1:'failed', 2:'review-required'}[code])


def batch(s, names, preset, stale, out):
    require(type(s.pid) is int and 0 < s.pid < 2**31 and s.lane.strip(), 'positive game PID and lock lane required')
    require(names and len(names) == len(set(names)) and all(n in PREFABS for n in names), 'explicit, unique fixture prefab names required')
    require(preset in capture.PRESETS, 'unknown preset')
    for protected in [s.userdata, os.environ.get('CSII_INSTALLATIONPATH')]:
        require(not protected or not out.resolve().is_relative_to(Path(protected).resolve()), 'archive must be outside the game directories')
    out.mkdir(parents=True, exist_ok=False)
    plan = dict(schema=1, expectedPrefabs=names, expectedStateIds=list(capture.IDS), stage=STAGE, preset=preset,
                staleNegative=stale, pid=s.pid, lane=s.lane, saveGuid=capture.PIN)
    write(out / 'plan.json', plan)
    rows, errors = [], []
    try:
        with (out / 'events.jsonl').open('x', encoding='utf8') as log:
            for i, name in enumerate(names, 1):
                row = dict(prefab=name, status='not-completed', states=[], cleaned=False)
                rows.append(row); evidence = out / f'{i:02d}'; evidence.mkdir()
                require(not (s.root / 'request.json').exists(), 'inbox already occupied; no placement')
                Trial(s, evidence, row, preset, log).run(stale)
    except (Exception, SystemExit, KeyboardInterrupt) as ex:
        errors.append(str(ex) or type(ex).__name__)
    manifest = finish(plan, rows, errors)
    write(out / 'manifest.json', manifest)
    return manifest


class Parser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(1, f'{self.prog}: {message}\n')  # 2 is reserved for a complete review-required batch


def main(argv=None):
    p = Parser(description=__doc__)
    p.add_argument('--pid', type=int, required=True); p.add_argument('--lane', required=True)
    p.add_argument('--prefab', action='append', choices=PREFABS, required=True)
    p.add_argument('--preset', choices=capture.PRESETS, default=capture.DEFAULT); p.add_argument('--stale-negative', action='store_true')
    p.add_argument('--out', type=Path, help='new batch directory; existing paths refused')
    p.add_argument('--tools-dir', type=Path, default=TOOLS, help='trusted integration tools directory (default: this repo\'s tools)')
    a = p.parse_args(argv)
    out = a.out or REPO / 'out' / 'state-capture' / ('parked-' + uuid.uuid4().hex)
    try:
        s = Session.open(a.tools_dir, a.pid, a.lane)
        result = batch(s, a.prefab, a.preset, a.stale_negative, out)
        print(json.dumps(dict(manifest=str((out / 'manifest.json').resolve()), status=result['status'], errors=result['errors'])))
        return result['exit']
    except (Exception, SystemExit) as ex:
        print(f'FAIL: {ex}', file=sys.stderr); return 1


if __name__ == '__main__':
    raise SystemExit(main())
