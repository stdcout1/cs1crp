"""Test visible shape separately from successful capture and from inspection of paint/livery.

Production references are repository-owned, never supplied by a capture request. No update/bless command.
"""
import hashlib
import io
import json
import re
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageOps


class ReviewRequired(ValueError):
    """Structurally valid capture, but the independent visual oracle is missing."""

    def __init__(self, message, **facts):
        super().__init__(message)
        self.facts = facts  # decoded/checked by the verifier; never a request's acceptance claims


class IsolationFailure(ValueError):
    """Decoded real pixels fail a visible-subject predicate; don't bless the shot."""


PROFILE = 'stock-spike-512-pitch12-fov10-ev14-singleLod'
COACH = 'GOMP36PHCoach'
REFS = Path(__file__).with_name('references')


def count(alpha):
    return alpha.histogram()[255]


def detached(alpha):
    """Ratio outside the connected body core. Tolerate 1px split seams in this opaque broadside coach.

    Find a point on a longest horizontal run. Mark its component in a 1px dilated matte, then count
    ORIGINAL pixels not connected to it. No iterative registration, dropping speckles, or image repair.
    """
    x0, y0, x1, y1 = alpha.getbbox()
    crop = alpha.crop((x0, y0, x1, y1)); w, _ = crop.size
    best = (0, 0, 0); pixels = crop.tobytes()
    for start in range(0, len(pixels), w):
        for run in re.finditer(b'\xff+', pixels[start:start+w]):
            best = max(best, (run.end()-run.start(), run.start(), start//w))
    expanded = crop.filter(ImageFilter.MaxFilter(3))
    ImageDraw.floodfill(expanded, best[1:], 128)
    outside = ImageChops.multiply(crop, expanded.point(lambda c: 0 if c == 128 else 255))
    return count(outside)/count(alpha)


def coach_check(masks):
    """Known enclosed coach only. Reject scattered components and unmatched opposite silhouettes.

    Not a proof of full visibility: the same cutout in both views could pass. That is why a reviewed
    reference is mandatory *in addition*, not the candidate's other side used as ground truth.
    """
    parts = [detached(m) for m in masks]
    a, b = masks[0], ImageOps.mirror(masks[1])
    mirrored_iou = count(ImageChops.darker(a,b))/count(ImageChops.lighter(a,b))
    if max(parts) > .02 or mirrored_iou < .92:
        raise IsolationFailure(f'coach visibility: detached={parts[0]:.3%}/{parts[1]:.3%} (max 2%), '
                               f'mirrored IoU={mirrored_iou:.4f} (min .92); suspect occlusion/scenery')
    return dict(detached=parts, mirroredIou=mirrored_iou)


def pinned(root, sha, suffix):
    if not isinstance(sha, str) or not re.fullmatch('[0-9a-f]{64}', sha): raise ValueError('invalid reference digest')
    file = root / (sha + suffix)
    if file.is_symlink(): raise ValueError('redirected reference file')
    raw = file.read_bytes()
    if hashlib.sha256(raw).hexdigest() != sha: raise ValueError('stale reference bytes')
    return raw


def reference_mask(root, view, size):
    raw = pinned(root, view['maskSha256'], '.png')
    if len(raw) != view['maskBytes']: raise ValueError('wrong reference mask length')
    with Image.open(io.BytesIO(raw)) as im:
        if im.format != 'PNG' or im.mode != 'RGBA' or im.size != size or im.n_frames != 1:
            raise ValueError('bad reference mask grid')
        if {c for _, c in im.getcolors(3) or []} != {(0, 0, 0, 0), (255, 255, 255, 255)}:
            raise ValueError('empty/invalid reference matte')
        alpha = im.getchannel('A')
        if count(alpha) != view['maskPixels']: raise ValueError('wrong reference mask count')
        return alpha


def match(matte, ref, sid):
    # These are the actual offscreen image grids of the same state; no assumed FOV->pixel conversion,
    # shifting, rescaling or aligning the candidate's *visible* bits. One pixel of edge jitter only.
    n, nr = count(matte), count(ref)
    extra = count(ImageChops.subtract(matte, ref.filter(ImageFilter.MaxFilter(3))))
    # Only the reviewed outline gets a jitter band. Dilating the candidate would also forgive
    # arbitrarily many one-pixel holes *inside* the body (even a checkerboard).
    missing = count(ImageChops.subtract(ref.filter(ImageFilter.MinFilter(3)), matte))
    precision, recall = 1-extra/n, 1-missing/nr
    if min(precision, recall) < .99:
        raise IsolationFailure(f'{sid} differs from reviewed silhouette: precision={precision:.4f}, recall={recall:.4f} '
                               f'(require both >=.99; {extra} stray / {missing} missing pixels after 1px allowance)')
    return dict(precision=precision, recall=recall, extraPixels=extra, missingPixels=missing)


def reviewed_source(root, run):
    """Resolve the pinned receipt for this prefab, never the candidate as its own reference."""
    prefab = run['prefab']
    index = json.loads((root / 'index.json').read_bytes())
    if not isinstance(index, dict): raise ValueError('invalid reference index')
    ref = index.get(prefab)
    if ref is None: raise ReviewRequired(f'no independently reviewed silhouette reference for {prefab!r}')
    origin = ref['sourceRunId']
    if (ref['profile'] != PROFILE or not re.fullmatch('[0-9a-f]{32}', origin) or
            not isinstance(ref.get('reviewEvidence'), str) or not ref['reviewEvidence'].strip()):
        raise ValueError('invalid/unreviewed reference provenance')
    if origin == run['runId']: raise ReviewRequired('reference source cannot verify its own silhouette; capture a second run')
    src = json.loads(pinned(root, ref['receiptSha256'], '.json'))
    if src['runId'] != origin or src['prefab'] != prefab:
        raise ValueError('reference source receipt does not bind this prefab/run')
    # A renamed copy of the original request/receipt isn't an independent observation either.
    # Do NOT require different pixel hashes across runs: a good deterministic capture can repeat pixels.
    if all(run[k] == src[k] for k in ('pid', 'entityIndex', 'entityVersion', 'startedUtcMs', 'finishedUtcMs')):
        raise ReviewRequired('same source capture interval and subject; capture a second run')
    return ref, src
