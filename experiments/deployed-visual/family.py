"""Render just the four pinned GO imports from a copied family snapshot.

0: captured (or same measured RGB); 1: incomplete/invalid coverage; 2: changed
same-state pixels. No image is accepted as artistically correct by this tool.
"""
import argparse
import json
from pathlib import Path
import sys
from time import perf_counter

import deployed as d

# Snapshot layout only. The identity and render selection inside each subdirectory
# still come from the .Prefab/.cid chain, never the directory or blob filename.
ROOTS = {'GOMP36PH': 'engine', d.COACH: 'gomp36ph_coach', 'GOMP36PHCab': 'gomp36ph_cab',
         'GOMP36PHBikeCoach': 'gomp36ph_bikecoach'}


def survey(snapshot, out, library, against=None):
    start = perf_counter()
    if against is not None:
        d.require(not out.resolve().is_relative_to(against.resolve()), 'do not write inside the comparison receipt directory')
        index = json.loads((against/'family.json').read_text(encoding='utf-8'))
        d.require(isinstance(index, dict) and isinstance(index.get('states'), dict), 'invalid prior family index')
        previous = set(index['states'])
        files = {p.parent.relative_to(against).as_posix() for p in against.glob('*/lod*/receipt.json')}
        d.require(index.get('returncode') in (0,2) and index.get('errors') == [] and previous and previous == files
                  and all(isinstance(s,dict) and s.get('result') in ('captured','same','changed') for s in index['states'].values()),
                  'incomplete prior family index or receipt set')
    out = d.new_output(out, snapshot)
    states, controls, errors = {}, {}, []

    def render(asset, level):
        key = f'{asset}/lod{level}'
        ref = against/key/'receipt.json' if against is not None else None
        try:
            r = d.run(snapshot/ROOTS[asset], level, library, out/key, ref, asset)
        except d.REFUSALS as exc:
            states[key] = {'result': 'refused', 'error': str(exc)}
            return None
        result = 'captured' if ref is None else 'same' if all(r['matches_reference'].values()) else 'changed'
        states[key] = {'result': result, 'receipt': f'{key}/receipt.json'}
        if ref is not None:
            states[key]['changed_inputs'] = r['changed_inputs']
        return r

    for asset, folder in ROOTS.items():
        base = render(asset, 0)
        if base is None:
            continue  # no complete base receipt for this member; never guess
        count = len(base['declared_render_cids'])
        for level in range(1, count):
            render(asset, level)
        # Exercise the real, first undeclared LOD. A different refusal, or any
        # leftover output, is a broken control rather than evidence of coverage.
        key = f'{asset}/lod{count}'
        dest = out/'negative'/key
        try:
            d.run(snapshot/folder, count, library, dest, asset=asset)
        except d.REFUSALS as exc:
            controls[key] = {'error': str(exc), 'output_created': dest.exists()}
            expected = f'LOD{count} not declared: {count-1} secondary LOD(s)'
            if isinstance(exc, ValueError) and str(exc) == expected and not dest.exists():
                continue
        errors.append(f'{key}: expected undeclared-LOD refusal with no output')

    if against is not None:
        # A removed LOD would otherwise never be requested; a missing receipt
        # for an added LOD is already refused by the per-state comparison.
        if previous != set(states):
            errors.append(f'comparison state set differs: missing={sorted(previous-states.keys())}, '
                          f'added={sorted(states.keys()-previous)}')
    outcomes = {s['result'] for s in states.values()}
    code = 1 if errors or 'refused' in outcomes else 2 if 'changed' in outcomes else 0
    report = {'kind': 'on-disk GO family, static unlit surrogate; not a desired golden',
              'states': states, 'first_undeclared': controls, 'errors': errors,
              'seconds': round(perf_counter()-start, 4), 'returncode': code}
    (out/'family.json').write_text(json.dumps(report, indent=2)+'\n', encoding='utf-8')
    return report


if __name__ == '__main__':
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--snapshot', type=Path, required=True, help='copied snapshot with engine/ and three car roots')
    ap.add_argument('--out', type=Path, required=True, help='fresh directory inside this experiment, outside snapshot')
    ap.add_argument('--meshopt', type=Path, default=d.DEFAULT_LIB)
    ap.add_argument('--against', type=Path, help='prior family.json and per-state receipts directory (read only)')
    args = ap.parse_args()
    try:
        report = survey(args.snapshot, args.out, args.meshopt, args.against)
    except d.REFUSALS as exc:
        sys.exit(f'refused: {exc}')
    print(json.dumps(report, indent=2))
    sys.exit(report['returncode'])
