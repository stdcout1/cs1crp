"""
Verification tests for the CS2 side: the bridge's wire contract, and the real
`AssetImportPanel`/`PackageHelper` behaviour it depends on.

Two kinds of test live here, and they are deliberately separate:

  * OFFLINE tests (`BridgeContract`) pin the HTTP/JSON contract of the bridge mod
    by reading its source. They run anywhere, with no game, and their job is to
    catch the class of bug that only shows up in game: a route that was renamed,
    a default that silently changed, a guard that was deleted.

  * LIVE tests (`BridgeLive`) are marked `live` and skip unless the game is
    running with the bridge listening. They are the only tests that can prove the
    game actually bound the mod and imported an asset.

Run offline (default):

    python -m pytest tests/ -q

Run everything against a live game:

    python -m pytest tests/ -q --run-live

The live suite is what turns "the build succeeded" into "the game did it":
a successful `dotnet build` proves bytes reached a folder, and nothing more.
"""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request

import pytest

BRIDGE_SRC = os.environ.get(
    "CS2_BRIDGE_SRC",
    r"C:\Users\dev01\RiderProjects\cs2-devkit\bridge\Cs2Bridge\Bridge.cs")

BRIDGE_PORT = int(os.environ.get("CS2_BRIDGE_PORT", "8787"))
BRIDGE_BASE = f"http://127.0.0.1:{BRIDGE_PORT}"

# The asset folder proven to import end to end in an earlier session. It is a
# static prop, not a train: a prop proves the pipeline without vehicle
# complications, which is what the oracle recommended as step 3.
SAMPLE_ROOT = r"C:\Users\dev01\projects\cs1crp\ProjectFiles"
SAMPLE_FOLDER = r"C:\Users\dev01\projects\cs1crp\ProjectFiles\MP36TestCar"


def strip_comments(src: str) -> str:
    """Remove // and /* */ comments so negative assertions mean something.

    Several invariants here are "this API must NOT appear", and the source
    documents each hazard in a comment right above the code that avoids it. A
    naive substring check therefore fails on a correct file. Stripping comments
    makes the assertion bite on code only -- and ``test_comments_are_stripped``
    keeps this helper honest. Strings are preserved; these files contain no
    string literal that looks like a comment opener, and a mis-strip would be
    caught by the positive assertions that follow.
    """
    out = []
    i, n = 0, len(src)
    while i < n:
        c = src[i]
        # String and char literals must be copied verbatim. Skipping this is how
        # "http://127.0.0.1:8787/" gets truncated at its own "//" -- which made
        # test_binds_loopback_only fail on a correct file, since the bind prefix
        # IS a URL containing a comment opener.
        if c in '"':
            j = i + 1
            while j < n:
                if src[j] == "\\":
                    j += 2
                    continue
                if src[j] == c:
                    j += 1
                    break
                j += 1
            out.append(src[i:j])
            i = j
        elif c == "'":
            j = i + 1
            while j < n:
                if src[j] == "\\":
                    j += 2
                    continue
                if src[j] == "'" or src[j] == "\n":
                    j += 1
                    break
                j += 1
            out.append(src[i:j])
            i = j
        elif src.startswith("//", i):
            j = src.find("\n", i)
            i = n if j < 0 else j
        elif src.startswith("/*", i):
            j = src.find("*/", i + 2)
            i = n if j < 0 else j + 2
        else:
            out.append(c)
            i += 1
    return "".join(out)


# --------------------------------------------------------------------------
# HTTP helpers
# --------------------------------------------------------------------------

def http_json(path: str, payload=None, timeout: float = 30.0):
    """POST (or GET when payload is None) and return the decoded envelope."""
    url = BRIDGE_BASE + path
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url, data=data,
        headers={"Content-Type": "application/json"},
        method="POST" if payload is not None else "GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def bridge_alive() -> bool:
    """Is the deployed bridge answering? Only ever true inside a live run.

    The offline suite must not reach the real game, and that includes *asking*
    it: a connection to 127.0.0.1:8787 is refused by `tests/_liveguard.py`, and
    this function is called at import time by three modules (as a skipif).
    Connecting first and catching the refusal would work, but it would also make
    every offline run look like it tried to touch the game -- which is exactly
    the signal the guard exists to keep clean. So the probe is gated on the same
    opt-in the live tests already require, before any socket is opened.
    """
    if os.environ.get("CS2_RUN_LIVE", "") != "1":
        return False
    try:
        return bool(http_json("/health", timeout=3).get("data", {}).get("ok"))
    except Exception:
        return False


requires_live = pytest.mark.skipif(
    os.environ.get("CS2_RUN_LIVE", "") != "1",
    reason="live suite: set CS2_RUN_LIVE=1 with the game running")


# --------------------------------------------------------------------------
# OFFLINE: the bridge source contract
# --------------------------------------------------------------------------

class TestBridgeContract:
    """
    Reads Bridge.cs and asserts the invariants that are expensive to rediscover in
    game. Every assertion here corresponds to a defect that actually happened.
    """

    @pytest.fixture(autouse=True)
    def _src(self):
        if not os.path.exists(BRIDGE_SRC):
            pytest.skip(f"bridge source not present: {BRIDGE_SRC}")
        self.raw = open(BRIDGE_SRC, encoding="utf-8-sig").read()
        self.src = strip_comments(self.raw)

    def test_all_documented_routes_exist(self):
        # A route that silently disappears is indistinguishable, from the client
        # side, from a game that failed to load the mod.
        for route in ("/health", "/world", "/prefabs", "/bones", "/prefab",
                      "/databases", "/import", "/vt", "/package", "/job/"):
            assert f'"{route}' in self.src or f"case \"{route}\"" in self.src, \
                f"bridge no longer routes {route}"

    def test_binds_loopback_only(self):
        # A wildcard prefix needs a URL ACL and admin rights; a mod must not.
        assert 'http://127.0.0.1:' in self.src, "bridge must bind 127.0.0.1, not a wildcard"
        assert '"http://+:' not in self.src and '"http://*:' not in self.src

    def test_comments_are_stripped_for_code_assertions(self):
        # Guard the guard: two of these tests initially failed against the source
        # merely because the comments explaining the hazard name the hazard. If
        # strip_comments ever regresses, every negative assertion goes vacuous.
        assert 'GetContextAsync' not in self.src
        assert 'GetContextAsync' in self.raw
        # ...and stripping must not eat string literals: the bind prefix is a URL,
        # whose "//" looks exactly like a comment opener.
        assert 'http://127.0.0.1:8787/' in self.raw
        assert 'http://127.0.0.1:8787/' in self.src

    def test_accept_loop_is_synchronous(self):
        # GetContextAsync resolves through UnityEngine.UnityWebRequestModule in
        # Unity's Mono profile, which a mod does not reference; using it fails the
        # build with CS0012. The blocking GetContext on a dedicated thread does not.
        assert "GetContext()" in self.src, "accept loop must use blocking GetContext()"
        assert "GetContextAsync" not in self.src, \
            "GetContextAsync needs UnityEngine.UnityWebRequestModule and breaks the build"

    def test_import_is_serialised(self):
        # AssetImportPipeline keeps targetDatabase/importSeed/s_MainThreadDispatcher
        # in statics with no lock. Two concurrent imports corrupt each other --
        # observed as a NullReferenceException in GeometryAsset.CreateDataFromGeometry
        # with no Geometry assets produced at all.
        assert "s_Gate" in self.src and "SemaphoreSlim" in self.src, \
            "imports must be serialised behind a semaphore"
        assert "TryEnterGate" in self.src

    def test_convert_to_vt_defaults_false(self):
        # ImportPath(convertToVT: true) is a guaranteed NRE in the shipped game:
        # it passes surfaces: null to ProcessSurfacesForVT ->
        # GetTextureReferenceCount(null) -> foreach over null.
        m = re.search(r'MiniJson\.GetBool\(req,\s*"convertToVT",\s*(true|false)\)', self.src)
        assert m, "convertToVT must be read with an explicit default"
        assert m.group(1) == "false", \
            "convertToVT must default false; true hits the null-surfaces NRE in ImportPath"

    def test_import_passes_convert_to_vt_false(self):
        # Even with the flag on, the import call itself must not pass it through.
        block = self.src[self.src.index("AssetImportPanel.ImportAssets"):]
        block = block[: block.index(");") + 2]
        # ImportAssets takes no convertToVT argument at all -- it hardcodes false
        # internally -- so this is really a check that we call ImportAssets rather
        # than ImportPath(convertToVT: true).
        assert "ImportAssets" in block
        assert "convertToVT: true" not in block

    def test_vt_uses_the_shipping_parameters(self):
        # PackageHelper.BuildVT: ConvertSurfacesToVT(list, list, writeVTSettings:false,
        # 512, 3, mipBias, force:false) then BuildMidMipsCache(list, 512, 3, database).
        assert "writeVTSettings: false" in self.src
        assert "tileSize: 512" in self.src
        assert "midMipsCount: 3" in self.src
        assert "BuildMidMipsCache" in self.src, "VT is incomplete without the mid-mip cache"
        # The two enumerables must be the real lists, never null. This is the exact
        # shape of the shipped bug.
        assert re.search(r"ConvertSurfacesToVT\(\s*surfaces,\s*allSurfaces,", self.src), \
            "ConvertSurfacesToVT must receive real surface lists for BOTH arguments"

    def test_no_null_passed_to_convert(self):
        assert "ProcessSurfacesForVT(VTMaterials, null" not in self.src

    def test_bone_endpoint_reads_procedural_animation(self):
        # Bone names are the wiring for CS2 vehicle animation and they exist only in
        # prefab data. Without this endpoint the port cannot learn the vanilla names,
        # and a train imports looking perfect but with wheels that never turn.
        assert "ProceduralAnimationProperties" in self.src
        assert "m_Bones" in self.src
        assert "m_Type" in self.src, "the bone type is the thing that makes a wheel roll"

    def test_package_uses_the_real_packager(self):
        # Packaging must go through PackageHelper (which runs BuildVT), not a
        # hand-built .cok: VT artefacts come from Colossal.AssetPipeline.Native.
        assert "PackageHelper.CreatePackage" in self.src
        assert "DependencyCollector" in self.src

    def test_references_the_two_missing_assemblies(self):
        csproj = BRIDGE_SRC.replace("Bridge.cs", "Cs2Bridge.csproj")
        if not os.path.exists(csproj):
            pytest.skip("csproj not present")
        text = open(csproj, encoding="utf-8-sig").read()
        # Both are absent from the stock Mod.props reference set, and both are
        # required: Colossal.AssetPipeline for ImportMode, Colossal.PSI.Common for
        # EnvPath. Missing either is a build failure with a misleading message.
        assert "Colossal.AssetPipeline" in text, "ImportMode lives here (CS0012 without it)"
        assert "Colossal.PSI.Common" in text, "Colossal.PSI.Environment lives here (CS0234)"

    def test_assembly_name_is_unique(self):
        # Two mods sharing a deploy folder (Windows is case-insensitive) overwrite
        # each other and only one loads. This happened: a sibling bridge at a path
        # differing only in case clobbered this one.
        csproj = BRIDGE_SRC.replace("Bridge.cs", "Cs2Bridge.csproj")
        if not os.path.exists(csproj):
            pytest.skip("csproj not present")
        text = open(csproj, encoding="utf-8-sig").read()
        assert "<AssemblyName>" in text, "AssemblyName must be pinned explicitly"


# --------------------------------------------------------------------------
# LIVE: the game actually doing it
# --------------------------------------------------------------------------

@requires_live
class TestBridgeLive:
    """
    Requires the game running with Cs2Bridge deployed. These tests are the only
    proof that the mod bound and the pipeline ran.
    """

    def test_health(self):
        d = http_json("/health")["data"]
        assert d["ok"] is True
        assert d["mod"] == "Cs2Bridge"

    def test_world_identity(self):
        # The design rests on there being exactly one world that survives the
        # editor transition: a system registered at boot keeps ticking in Editor.
        d = http_json("/world")["data"]
        assert d["hasWorld"] is True
        assert d["worldIsDefault"] is True
        assert d["prefabSystem"] is True
        assert d["userDatabase"] is True

    def test_unknown_route_is_a_typed_error(self):
        d = http_json("/nope")
        assert d["ok"] is False
        assert "no route" in d["error"]

    def test_missing_asset_folder_is_rejected_before_any_work(self):
        d = http_json("/import", {"projectRoot": SAMPLE_ROOT,
                                 "assetFolder": r"C:\does\not\exist"})
        assert d["ok"] is False
        assert "not a directory" in d["error"]

    def test_existing_prefab_without_template_is_rejected(self):
        # preset=ExistingPrefab without a template would clone a null prefab; the
        # guard must fire at request time, not halfway through an import.
        d = http_json("/import", {"projectRoot": SAMPLE_ROOT,
                                 "assetFolder": SAMPLE_FOLDER,
                                 "preset": "ExistingPrefab"})
        assert d["ok"] is False
        assert "template" in d["error"]

    def test_unknown_preset_lists_the_valid_ones(self):
        d = http_json("/import", {"projectRoot": SAMPLE_ROOT,
                                 "assetFolder": SAMPLE_FOLDER,
                                 "preset": "NotAPreset"})
        assert d["ok"] is False
        assert "ExistingPrefab" in d["error"], "the error must name the valid presets"

    def test_import_a_static_prop_end_to_end(self):
        r = http_json("/import", {"projectRoot": SAMPLE_ROOT,
                                 "assetFolder": SAMPLE_FOLDER,
                                 "preset": "None",
                                 "convertToVT": False}, timeout=300)
        assert r["ok"] is True, r
        job_id = r["data"]["jobId"]

        # Poll: an import is asynchronous by construction (it pumps a main-thread
        # dispatcher), so a synchronous result would be the surprising outcome.
        import time
        deadline = time.time() + 300
        job = None
        while time.time() < deadline:
            job = http_json(f"/job/{job_id}")["data"]
            if job["state"] in ("done", "failed"):
                break
            time.sleep(2)

        assert job is not None and job["state"] == "done", job
        res = job["result"]
        assert res["rootCount"] >= 1
        # Preset.None yields a bare RenderPrefab -- no vehicle components, which is
        # exactly why a train needs ExistingPrefab + a vanilla template.
        assert res["rootPrefabs"][0]["type"] == "RenderPrefab"
        assert res["rootPrefabs"][0]["name"]

    def test_bones_are_readable_from_a_loaded_prefab(self):
        # If this cannot answer, the port cannot learn the vanilla bone names, and
        # the train's wheels will never turn however good the mesh is.
        prefabs = http_json("/prefabs")["data"]
        if not prefabs["prefabs"]:
            pytest.skip("no prefabs in the user database yet")
        name = prefabs["prefabs"][0]["name"]
        d = http_json("/bones", {"prefab": name})["data"]
        assert d["ok"] is True
        assert d["prefab"] == name
        assert "boneCount" in d and "components" in d


# --------------------------------------------------------------------------
# Generic world primitives (BridgeWorld.cs). Asset-agnostic: any port, any
# generated-asset iteration loop uses the same routes.
# --------------------------------------------------------------------------

BRIDGE_WORLD_SRC = BRIDGE_SRC.replace("Bridge.cs", "BridgeWorld.cs")
GENERIC_ROUTES = ("/prefab/set", "/prefab/save", "/prefab/ecs", "/object/place",
                  "/object/list", "/object/remove", "/camera", "/editor/inspect",
                  "/screenshot")


class TestBridgeWorldContract:
    @pytest.fixture(autouse=True)
    def _src(self):
        if not os.path.exists(BRIDGE_WORLD_SRC):
            pytest.skip(f"bridge world source not present: {BRIDGE_WORLD_SRC}")
        self.src = strip_comments(open(BRIDGE_WORLD_SRC, encoding="utf-8-sig").read())
        self.router = strip_comments(open(BRIDGE_SRC, encoding="utf-8-sig").read())

    def test_every_generic_route_is_registered(self):
        for r in GENERIC_ROUTES:
            assert f'RegisterRoute("{r}"' in self.src, f"{r} not registered"

    def test_router_falls_through_to_the_registry(self):
        # The switch must consult s_Routes, or registered modules are unreachable.
        assert "s_Routes.TryGetValue(path" in self.router
        assert "RegisterBuiltinRoutes()" in self.router

    def test_routes_are_asset_agnostic(self):
        # The user's rule: bridge additions must serve any asset, not one port.
        for word in ("MP36", "Train", "Bogie", "Loco"):
            assert word not in self.src, f"BridgeWorld.cs hardcodes '{word}'"

    def test_placement_uses_the_permanent_definition_path(self):
        # PlaceholderSystem's path: CreationDefinition(Permanent) + ObjectDefinition
        # + Updated. Without Permanent the object is a Temp preview that vanishes.
        assert "CreationFlags.Permanent" in self.src
        assert "ObjectDefinition" in self.src and "AddComponent<Updated>" in self.src

    def test_definitions_are_cleaned_up(self):
        # No active tool destroys a hand-made definition; a leak re-spawns it.
        # The local is `definition` in the current source (it was `def` when this
        # assertion was written); accept either name, but require the destroy.
        assert re.search(r"DestroyEntity\((?:def|definition)\)", self.src), \
            "the placed object's CreationDefinition entity is never destroyed"

    def test_prefab_edits_reregister_the_prefab(self):
        # Editing a PrefabBase field does nothing until PrefabSystem re-initialises it.
        assert "UpdatePrefab(prefab)" in self.src

    def test_screenshot_module_is_referenced(self):
        csproj = BRIDGE_SRC.replace("Bridge.cs", "Cs2Bridge.csproj")
        assert "UnityEngine.ScreenCaptureModule" in open(csproj, encoding="utf-8-sig").read()

    def test_delayed_work_is_pumped(self):
        assert "PumpDelayed()" in self.router


@requires_live
class TestBridgeWorldLive:
    def test_generic_routes_answer(self):
        cam = http_json("/camera")
        if cam.get("ok") is False and "no route" in cam.get("error", ""):
            pytest.skip("deployed bridge predates BridgeWorld.cs; rebuild + restart")
        assert cam["ok"], cam
        assert "zoom" in cam["data"]

    def test_prefab_set_reports_before_and_after(self):
        d = http_json("/prefab/set", {"prefab": "__definitely_missing__", "set": {"m_X": 1}})
        assert d["ok"] is False and "no prefab" in str(d)


class TestTemplateLookup:
    """ExistingPrefab templates are vanilla prefabs: they live in the live
    PrefabSystem, not in AssetDatabase.user/packages. A lookup that only scans the
    databases fails with "no prefab named 'NA_TrainPassengerEngine01' is loaded"
    even in a fully loaded editor (seen 2026-12-12)."""

    def test_template_lookup_checks_the_live_prefab_system_first(self):
        if not os.path.exists(BRIDGE_SRC):
            pytest.skip(f"bridge source not present: {BRIDGE_SRC}")
        src = strip_comments(open(BRIDGE_SRC, encoding="utf-8-sig").read())
        assert "template = FindLoadedPrefab(templateName) ?? FindPrefab(templateName)" in src


class TestCameraViews:
    """Screenshots must be reproducible and object-relative: a 'front' view has to
    show the object's +Z face however it was placed, the zoom has to fit the prefab,
    and an armed placement tool must not ghost a second copy into the shot (all
    three bit the MP36PH livery check on 2026-12-12)."""

    @pytest.fixture(autouse=True)
    def _src(self):
        if not os.path.exists(BRIDGE_WORLD_SRC):
            pytest.skip(f"bridge world source not present: {BRIDGE_WORLD_SRC}")
        self.src = strip_comments(open(BRIDGE_WORLD_SRC, encoding="utf-8-sig").read())

    def test_named_views_exist(self):
        for v in ("front", "back", "left", "right", "top", "three-quarter"):
            assert f'case "{v}"' in self.src

    def test_views_are_relative_to_the_object_heading(self):
        assert "objYaw" in self.src and "math.atan2(fwd.x, fwd.z)" in self.src

    def test_zoom_fits_the_prefab_bounds(self):
        assert "ObjectGeometryData" in self.src and "cc.zoom = math.max(" in self.src

    def test_placement_tool_is_cleared_before_framing(self):
        assert "DefaultToolSystem" in self.src and "ts.activeTool = def" in self.src

    def test_temp_preview_is_not_focused(self):
        assert "ComponentType.Exclude<Temp>()" in self.src


class TestPrefabSetValueKinds:
    """`/prefab/set` had two holes that made a composed vehicle impossible:
    a field typed `PrefabBase` rejected a string, and a container one shorter
    than the needed composition had no way to grow. Both are now part of the
    route's contract, and both are cheap to lose in a refactor."""

    @pytest.fixture(autouse=True)
    def _src(self):
        if not os.path.exists(BRIDGE_WORLD_SRC):
            pytest.skip(f"bridge world source not present: {BRIDGE_WORLD_SRC}")
        self.src = strip_comments(open(BRIDGE_WORLD_SRC, encoding="utf-8-sig").read())

    def test_prefab_typed_field_accepts_a_prefab_name(self):
        # A prefab reference is written as the name of a loaded prefab; it must
        # resolve through the same lookup the route's own `prefab` argument uses,
        # or the two disagree about which prefabs exist.
        assert "typeof(PrefabBase).IsAssignableFrom(t)) return RequirePrefab(" in self.src

    def test_prefab_ref_field_accepts_a_prefab_name(self):
        # The ECS-shaped field: an entity reference, built from the same lookup.
        assert "t == typeof(PrefabRef)" in self.src
        assert "new PrefabRef { m_Prefab = Prefabs().GetEntity(RequirePrefab(" in self.src

    def test_unknown_prefab_name_names_the_prefab(self):
        # The failure must name the prefab that was not found, not the Type it
        # could not build: a caller reading `cannot build PrefabBase` learns nothing.
        assert "no prefab named '{name}' is loaded or in any database" in self.src

    def test_prefab_lookup_happens_before_the_object_and_change_type_paths(self):
        # Convert() checks Dictionary values for vectors after this point; a string
        # has to be handled before generic conversion or ChangeType throws first.
        prefab_lookup = self.src.index("typeof(PrefabBase).IsAssignableFrom(t)")
        assert prefab_lookup < self.src.index("if (value is Dictionary<string, object> d)")

    def test_index_equal_to_count_appends(self):
        assert "SelectWriteIndex(" in self.src
        assert "if (i == list.Count) container = Append(" in self.src

    def test_index_past_count_still_fails_and_names_count(self):
        # Padding a container with factory elements would hide a typo; only the
        # exact append slot is legal, and the message has to say what Count is.
        assert "[Count] appends" in self.src
        assert "if (i < 0 || i > list.Count)" in self.src

    def test_reads_do_not_append(self):
        # GetPath must keep using SelectIndex: reading `[Count]` is out of range,
        # and a read that resized the prefab would make `before` a lie.
        assert "cur = l[SelectIndex(l, sel)]" in self.src

    def test_appended_element_is_a_field_copy_of_the_last(self):
        # Writing only the differing fields is the whole point, so the new element
        # must start as a copy of the last one rather than as a default value.
        assert "Activator.CreateInstance(elemType)" in self.src
        assert "CloneElement(last, elemType)" in self.src
        assert "f.SetValue(dst, f.GetValue(src))" in self.src

    def test_grown_array_replaces_its_field_and_a_list_grows_in_place(self):
        # An array cannot grow in place, so the longer copy replaces the field;
        # without that write the prefab comes back unchanged -- silent, and the
        # worst kind of bug here. A resizable list is appended to instead, so any
        # other reference to the same list sees the new element too.
        assert "container[idx] = last ? Convert(" in self.src
        assert "field.SetValue(owner, grown)" in self.src
        assert "list.Add(CloneElement(last, elemType))" in self.src

    def test_append_refuses_an_unconstructible_element_type(self):
        # A class element with no parameterless ctor cannot be cloned; say so
        # instead of half-appending a null.
        assert "has no parameterless constructor" in self.src
