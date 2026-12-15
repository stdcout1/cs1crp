"""An offline stand-in for Cs2Bridge that is as unfriendly as the real one.

`tools/live_shot.py` is the only tool in this repo that must talk to the game, and
the failure modes that cost the most time are all *plumbing*, not pixels:

  * `/object/place` answers `ok:true` with `spawned:0` when the spawn silently
    failed (the real bridge's payload carries `spawned`, not the envelope);
  * `/screenshot` returns before the PNG exists, and overwrites whatever was at the
    path -- so "the file exists" is true for a frame from a previous run;
  * `/camera {focusPrefab}` centres on the *first* entity of that prefab, which
    after one abandoned run was a parked copy at a different yaw (83 of them);
  * `/object/remove {prefab}` deletes every instance.

So this stub models an actual little world: a list of placed instances, a camera,
and a renderer whose frame depends on (camera angle, which instances exist). That
is what makes it possible to test the *causal* subject gate offline: remove the
entity, the bright blob leaves the picture, and the diff must notice.

The renderer is deliberately crude numpy -- no game, no images to commit -- but the
two properties the tests depend on hold:

  * a different camera angle gives a different (still noisy) background, because
    the background seed is the rounded angle;
  * the subject is a hard-edged high-contrast rectangle drawn at a configurable
    normalised position, present only while its entity is alive.
"""
from __future__ import annotations

import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import numpy as np
from PIL import Image

FRAME_W, FRAME_H = 320, 180


class World:
    """Mutable state for one stub bridge: instances, camera, and render options."""

    def __init__(self, prefab: str = "GOMP36PH"):
        self.prefab = prefab
        self.lock = threading.Lock()
        self.instances: list = []          # {entity, version, prefab, x, y, z, yaw}
        self.next_entity = 63069
        self.camera = {"pivot": {"x": 0.0, "y": 0.0, "z": 0.0}, "zoom": 60.0,
                       "angle": {"x": 0.0, "y": 25.0}}
        self.routes: list = []             # (path, payload) in order
        self.screenshots: list = []        # paths requested, in order

        # failure injection
        self.spawn_ok = True
        self.spawn_count = 1
        self.return_identity = True
        self.write_frames = True
        self.truncate_png = False
        self.shot_delay = 0.15
        self.old_mtime = False
        self.size_reply = (FRAME_W, FRAME_H)
        self.remove_ok = True              # False: the route answers ok, nothing is removed
        self.yaw_bias = 0.0                # world heading vs requested, in degrees
        self.snap_y = 12.0                 # terrain height the placement reports
        self.reply_offset = (0.0, 0.0)     # lie about where it landed (x, z)
        self.in_frame_m = 45.0             # the camera sees this far, in world metres

        # render options
        self.render_subject = True
        self.subject_offset_m = (0.0, 0.0)  # world (dx, dz) added to where it says it is
        self.subject_px = None              # override the distance-derived blob size
        self.drift = False                 # background changes after the first frame
        # A static UI panel (milestone/modal) drawn identically whatever the camera
        # angle is: the one thing in a frame that does NOT move when the camera does.
        # False = no panel; a (row0,row1,col0,col1) fraction tuple draws one.
        self.modal = None
        self.frozen_frames = False         # every frame identical, whatever the camera
        self.shot_index = 0

        # the prefab's geometry, as /prefab/ecs would report it
        self.bounds = {"min": {"x": -1.5, "y": 0.0, "z": -12.0},
                       "max": {"x": 1.5, "y": 4.2, "z": 12.0}}

    # -- helpers ---------------------------------------------------------
    def add(self, prefab=None, x=0.0, y=0.0, z=0.0, yaw=0.0) -> dict:
        with self.lock:
            self.next_entity += 1
            inst = {"entity": self.next_entity, "version": 1,
                    "prefab": prefab or self.prefab, "x": float(x), "y": float(y),
                    "z": float(z), "yaw": float(yaw)}
            self.instances.append(inst)
            return dict(inst)

    def visible(self) -> list:
        """[(instance, (row_frac, col_frac, (h, w)))] for what the camera can see.

        The projection is deliberately simple -- a pinhole in front of the pivot --
        because the tests only need the causal property: an object at the pivot lands
        in the middle of the frame at a size set by the zoom, and an object 40 m to
        the side lands off-centre or leaves the frame entirely.
        """
        p = self.camera["pivot"]
        zoom = max(float(self.camera["zoom"]), 1.0)
        out = []
        for inst in self.instances:
            if inst["prefab"] != self.prefab:
                continue
            dx = inst["x"] - p["x"] + self.subject_offset_m[0]
            dz = inst["z"] - p["z"] + self.subject_offset_m[1]
            # Frame-space offsets in units of the camera distance: 1.0 == one zoom.
            col = 0.5 + 0.5 * (dx / zoom)
            row = 0.5 + 0.5 * (dz / zoom)
            # Perspective size: the object's 24 m length at `zoom` metres away.
            h = int(1200.0 / zoom)
            w = int(2900.0 / zoom)
            if self.subject_px:
                h, w = self.subject_px
            out.append((inst, (row, col, (max(1, h), max(1, w)))))
        return out

    def subject_alive(self) -> bool:
        """Is an instance of the prefab in front of the camera?

        Proximity to the camera pivot, not "does one exist somewhere": the whole
        point of the 83-copy defect is that copies parked hundreds of metres away
        were irrelevant to the frame and only confused the *aiming*. A stub that
        rendered the blob for any instance anywhere would fail the very tests that
        model that defect.
        """
        p = self.camera["pivot"]
        return any(i["prefab"] == self.prefab
                   and ((i["x"] - p["x"]) ** 2 + (i["z"] - p["z"]) ** 2) ** 0.5
                   <= self.in_frame_m
                   for i in self.instances)

    def paths(self) -> list:
        return [p for p, _ in self.routes]

    def payloads(self, path: str) -> list:
        return [b for p, b in self.routes if p == path]


def _render(world: World) -> np.ndarray:
    """The frame: noisy ground, a horizon, and the subject blob if it is alive.

    `frozen_frames` models the case the overlay detector exists to catch and cannot
    disambiguate: the camera is *told* to move, and the frames come back identical
    anyway. Either the camera ignored the request (so a static UI element is
    indistinguishable from scene) or something upstream is serving a stale image.
    The differential must report "cannot measure", not "clean".
    """
    if world.frozen_frames:
        # One fixed frame, subject omitted: nothing moves, so no camera-motion
        # evidence exists. This is the unmeasurable case, not a clean one.
        rng = np.random.default_rng(7)
        base = np.empty((FRAME_H, FRAME_W, 3), np.float32)
        y = np.linspace(0, 1, FRAME_H)[:, None, None]
        base[:, :, 0] = 38 + 90 * y[:, :, 0]
        base[:, :, 1] = 62 + 70 * y[:, :, 0]
        base[:, :, 2] = 30 + 44 * y[:, :, 0]
        base += rng.normal(0, 14, base.shape)
        return np.clip(base, 0, 255).astype(np.uint8)
    rng = np.random.default_rng(int(round(world.camera["angle"]["x"])) & 0xFFFF)
    y = np.linspace(0, 1, FRAME_H)[:, None, None]
    base = np.empty((FRAME_H, FRAME_W, 3), np.float32)
    base[:, :, 0] = 38 + 90 * y[:, :, 0]
    base[:, :, 1] = 62 + 70 * y[:, :, 0]
    base[:, :, 2] = 30 + 44 * y[:, :, 0]
    base += rng.normal(0, 14, base.shape)
    if world.drift and world.shot_index > 1:
        # A lighting/weather change: the *whole* background moves, not just the subject.
        base += 25.0
    if world.render_subject:
        for _inst, (row, col, (h, w)) in world.visible():
            cy, cx = int(row * FRAME_H), int(col * FRAME_W)
            y0, y1 = max(0, cy - h // 2), min(FRAME_H, cy + h // 2)
            x0, x1 = max(0, cx - w // 2), min(FRAME_W, cx + w // 2)
            if y0 >= y1 or x0 >= x1:
                continue
            base[y0:y1, x0:x1] = (232, 64, 48)      # the livery, near enough
            base[y0:y1, x0:x1:2] = (250, 240, 200)  # a stripe, not one flat colour
    if world.modal:
        # Painted AFTER the world and independent of the camera angle, because that
        # is what a UI panel is: it never moves when the camera does. Not one flat
        # colour either -- a real modal has a gradient, an illustration and text, so
        # a flat rectangle would let a broken detector look right.
        r0, r1, c0, c1 = world.modal
        y0, y1 = int(r0 * FRAME_H), int(r1 * FRAME_H)
        x0, x1 = int(c0 * FRAME_W), int(c1 * FRAME_W)
        panel = np.empty((y1 - y0, x1 - x0, 3), np.float32)
        panel[:, :, 0] = 52 + 40 * np.linspace(0, 1, y1 - y0)[:, None]
        panel[:, :, 1] = 58 + 30 * np.linspace(0, 1, y1 - y0)[:, None]
        panel[:, :, 2] = 74 + 26 * np.linspace(0, 1, y1 - y0)[:, None]
        base[y0:y1, x0:x1] = panel
        base[y0 + 6:y0 + 18, x0 + 10:x1 - 10] = (236, 214, 120)   # a trophy block
    return np.clip(base, 0, 255).astype(np.uint8)


def _handler(world: World):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(n) or b"{}")
            with world.lock:
                world.routes.append((self.path, body))

            if self.path == "/health":
                return self._json({"ok": True, "data": {"ok": True, "mod": "Cs2Bridge",
                                                        "port": 8787}})

            if self.path == "/object/place":
                if not world.spawn_ok:
                    return self._json({"ok": True, "data": {"ok": True,
                                                            "prefab": body.get("prefab"),
                                                            "spawned": 0, "entity": None}})
                pos = body.get("position") or {}
                x = float(pos.get("x", 0.0))
                z = float(pos.get("z", 0.0))
                yaw = float(body.get("yaw", 0.0))
                placed = []
                for _ in range(world.spawn_count):
                    placed.append(world.add(body.get("prefab"), x=x, y=world.snap_y, z=z,
                                            yaw=yaw + world.yaw_bias))
                first = placed[0]
                ox, oz = world.reply_offset
                data = {"ok": True, "prefab": body.get("prefab"),
                        "position": {"x": first["x"] + ox, "y": first["y"],
                                     "z": first["z"] + oz},
                        "yaw": yaw, "spawned": len(placed),
                        "note": "confirmed on a later frame; /object/list reports it"}
                if world.return_identity:
                    data["entity"] = first["entity"]
                    data["version"] = first["version"]
                return self._json({"ok": True, "data": data})

            if self.path == "/object/list":
                want = body.get("prefab")
                rows = [{"entity": i["entity"], "version": i["version"], "prefab": i["prefab"],
                         "position": {"x": i["x"], "y": i["y"], "z": i["z"]}}
                        for i in world.instances
                        if not want or i["prefab"] == want]
                return self._json({"ok": True, "data": {"ok": True, "count": len(rows),
                                                        "objects": rows}})

            if self.path == "/object/remove":
                idx = body.get("entity", -1)
                if idx is None or int(idx) < 0:
                    # The real bridge removes every instance of a prefab. This stub
                    # accepts the call but records it: a test asserts it never happens.
                    return self._json({"ok": True, "data": {"ok": True,
                                                            "removed": len(world.instances),
                                                            "by_prefab": True}})
                ver = body.get("version")
                if not world.remove_ok:
                    # The route answers, the object stays: a read-back is the only way
                    # to tell this from a real removal, which is why the tool does one.
                    return self._json({"ok": True, "data": {"ok": True, "removed": 0}})
                keep, removed = [], 0
                for i in world.instances:
                    if i["entity"] == int(idx) and (ver is None or i["version"] == int(ver)):
                        removed += 1
                    else:
                        keep.append(i)
                world.instances = keep
                return self._json({"ok": True, "data": {"ok": True, "removed": removed}})

            if self.path == "/camera":
                req = body
                yaw = None
                if req.get("focusPrefab"):
                    hits = [i for i in world.instances
                            if i["prefab"] == req["focusPrefab"]]
                    if not hits:
                        return self._json({"ok": False,
                                           "error": f"no placed instance of "
                                                    f"'{req['focusPrefab']}'"})
                    # EXACTLY the real bridge's behaviour: the first one wins.
                    yaw = hits[0]["yaw"]
                    world.camera["pivot"] = {"x": hits[0]["x"], "y": hits[0]["y"],
                                             "z": hits[0]["z"]}
                if isinstance(req.get("pivot"), dict):
                    world.camera["pivot"] = {k: float(req["pivot"].get(k, 0.0))
                                             for k in ("x", "y", "z")}
                if req.get("zoom") is not None:
                    world.camera["zoom"] = float(req["zoom"])
                if isinstance(req.get("angle"), dict):
                    world.camera["angle"] = {"x": float(req["angle"].get("x", 0.0)),
                                             "y": float(req["angle"].get("y", 25.0))}
                return self._json({"ok": True, "data": {
                    "ok": True, "pivot": world.camera["pivot"], "zoom": world.camera["zoom"],
                    "angle": world.camera["angle"], "objectYaw": yaw}})

            if self.path == "/prefab/ecs":
                comps = body.get("components") or []
                if "ObjectGeometryData" not in comps:
                    return self._json({"ok": True, "data": {"ok": True,
                                                            "components": {}}})
                return self._json({"ok": True, "data": {
                    "ok": True, "prefab": body.get("prefab"),
                    "components": {"ObjectGeometryData": {"m_Bounds": world.bounds}}}})

            if self.path == "/screenshot":
                path = body["path"]
                os.makedirs(os.path.dirname(path), exist_ok=True)
                world.shot_index += 1
                with world.lock:
                    world.screenshots.append(path)
                if not world.write_frames:
                    # The real bridge answers ok and the frame never lands (paused
                    # editor, load in progress). Nothing may be read as a capture.
                    return self._json({"ok": True, "data": {
                        "ok": True, "path": path, "width": world.size_reply[0],
                        "height": world.size_reply[1],
                        "note": "written at end of frame; poll for the file"}})
                img = _render(world)

                def write_later():
                    time.sleep(world.shot_delay)
                    if world.truncate_png:
                        with open(path, "wb") as fh:
                            fh.write(b"\x89PNG\r\n\x1a\n\x00\x00")   # header only
                        return
                    Image.fromarray(img).save(path)
                    if world.old_mtime:
                        old = time.time() - 3600
                        os.utime(path, (old, old))

                threading.Thread(target=write_later, daemon=True).start()
                return self._json({"ok": True, "data": {
                    "ok": True, "path": path, "width": world.size_reply[0],
                    "height": world.size_reply[1],
                    "note": "written at end of frame; poll for the file"}})

            return self._json({"ok": False, "error": f"no route {self.path}"})

        def _json(self, obj):
            raw = json.dumps(obj).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    return Handler


class StubBridge:
    """A stub on 127.0.0.1:<ephemeral>, with its `World` exposed as `.world`."""

    def __init__(self, prefab: str = "GOMP36PH", base_url: str | None = None):
        self.world = World(prefab)
        self.server = HTTPServer(("127.0.0.1", 0), _handler(self.world))
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.base_url = base_url or f"http://127.0.0.1:{self.server.server_address[1]}"

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()
        return False
