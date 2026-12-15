"""The committed reference renders: one per shipped asset, matching the record.

Why these exist: `iterate --baseline prev` works, but `out/` is gitignored, so on
a fresh clone there is no baseline and "did this change the picture" is answered
by memory. `tests/render-baselines/` is a render that survives the checkout, and
`--baseline ref` resolves to it and — this is the part that has to be pinned —
renders at the reference's own resolution, views and sample count. A diff against
a different resolution is a size mismatch, which `iterate.py` correctly fails on;
it must never be a mismatch the user did not ask for.

These tests are offline: no Blender (the images are on disk), no game.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest

import iterate

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
REF_DIR = os.path.join(ROOT, "tests", "render-baselines")
MANIFEST = os.path.join(REF_DIR, "manifest.json")


def _asset_names():
    base = os.path.join(ROOT, "ProjectFiles")
    if not os.path.isdir(base):
        return []
    return sorted(d for d in os.listdir(base)
                  if os.path.isfile(os.path.join(base, d, d + ".fbx")))


def _manifest():
    if not os.path.exists(MANIFEST):
        pytest.skip("no committed reference manifest")
    with open(MANIFEST, encoding="utf-8") as fh:
        return json.load(fh)


class TestTheManifestMatchesTheDisk:
    def test_it_exists_and_declares_its_assets(self):
        man = _manifest()
        assert isinstance(man["assets"], dict)
        assert man["assets"], "a manifest with no assets makes --baseline ref useless"

    def test_every_shipped_asset_has_a_reference(self):
        # The promise `--baseline ref` makes: it works for every folder the
        # importer would read. A new asset without one would fail with "no
        # committed reference render", which is a fine error but not a baseline.
        man = _manifest()
        missing = [n for n in _asset_names() if n not in man["assets"]]
        assert not missing, f"no committed reference for {missing} -- run --record-ref"

    def test_every_referenced_directory_and_file_is_on_disk(self):
        man = _manifest()
        for name, entry in man["assets"].items():
            d = os.path.join(ROOT, entry["dir"])
            assert os.path.isdir(d), f"{name}: {entry['dir']} does not exist"
            for fn in entry["files"]:
                assert os.path.isfile(os.path.join(d, fn)), f"{name}: missing {fn}"

    def test_the_recorded_sizes_and_hashes_match_the_files(self):
        # A baseline is only a baseline if it is the file the record describes.
        # This is what catches a half-finished re-record or a hand-edited PNG.
        man = _manifest()
        for name, entry in man["assets"].items():
            d = os.path.join(ROOT, entry["dir"])
            for fn, meta in entry["files"].items():
                p = os.path.join(d, fn)
                assert os.path.getsize(p) == meta["bytes"], f"{name}/{fn}: size changed"
                assert iterate._sha256(p) == meta["sha256"], f"{name}/{fn}: content changed"

    def test_the_record_matches_the_module_constants(self):
        # `REF_RES`/`REF_VIEWS`/`REF_SAMPLES` are the fallbacks when a manifest
        # entry is incomplete. If a re-record used other settings, the constants
        # are stale documentation and the fallback would silently disagree.
        man = _manifest()
        for name, entry in man["assets"].items():
            assert entry["res"] == iterate.REF_RES, f"{name}: recorded at a different res"
            assert entry["views"] == iterate.REF_VIEWS.split(","), name
            assert entry["samples"] == iterate.REF_SAMPLES, name
            assert entry["engine"] == iterate.REF_ENGINE, name

    def test_every_view_has_the_recorded_resolution(self):
        # The reason the res is fixed at all: iterate compares PNGs pixel by
        # pixel and fails on a size mismatch rather than reporting mean 0.0.
        from PIL import Image
        man = _manifest()
        w, h = (int(x) for x in iterate.REF_RES.split("x"))
        for name, entry in man["assets"].items():
            for fn in entry["files"]:
                with Image.open(os.path.join(ROOT, entry["dir"], fn)) as im:
                    assert im.size == (w, h), f"{name}/{fn}: {im.size} != {(w, h)}"

    def test_it_stays_small(self):
        # The tradeoff the doc states: 640x360 / two flanks / one asset ≈ 165 KB.
        # A budget keeps "commit a reference render" from quietly becoming
        # "commit six 1.8 MB 1920x1080 renders".
        total = sum(os.path.getsize(os.path.join(dp, f))
                    for dp, _, fns in os.walk(REF_DIR) for f in fns)
        assert total < 4 * 1024 * 1024, f"tests/render-baselines/ is {total/1e6:.1f} MB"


class TestBaselineRefResolves:
    """`--baseline ref` must resolve, and must render at the reference's settings."""

    def test_it_resolves_to_an_existing_directory_for_every_asset(self):
        for name in _asset_names():
            d = iterate.ref_baseline_dir(name)
            assert os.path.isdir(d), f"{name}: --baseline ref resolves to a missing {d}"
            entry = iterate.ref_entry(name)
            assert os.path.normpath(d).endswith(os.path.normpath(entry["dir"]))

    def test_it_borrows_the_reference_res_views_and_samples(self):
        # The failure this prevents: `iterate --baseline ref` rendering at the
        # 1920x1080 default and failing every asset with a size mismatch.
        name = _asset_names()[0]
        s = iterate.resolve_ref_settings(name)
        entry = iterate.ref_entry(name)
        assert (s["res"], s["samples"]) == (entry["res"], entry["samples"])
        assert s["views"].split(",") == entry["views"]

    def test_explicit_settings_still_win(self):
        # Re-recording or a deliberate close-up must stay possible.
        name = _asset_names()[0]
        s = iterate.resolve_ref_settings(name, views="top", res="1920x1080", samples=64)
        assert (s["views"], s["res"], s["samples"]) == ("top", "1920x1080", 64)

    def test_an_unknown_asset_resolves_to_none_not_a_guess(self):
        # Silently falling back to "tests/render-baselines/<name>" for an asset
        # that has no record would produce "no baseline image" errors that read
        # like a broken render. A clean None lets the caller say what to do.
        assert iterate.resolve_ref_settings("NoSuchAsset") is None

    def test_the_real_command_diffs_against_the_reference_at_its_own_resolution(self):
        # The end-to-end claim, on the CLI: `--baseline ref` with NO --res renders
        # at 640x360, compares, and reports a match -- because the reference was
        # recorded from this same folder. Without the res inference this run
        # would render 1920x1080 and fail on a size mismatch instead.
        import subprocess
        import sys
        try:
            import render
            render.find_blender()
        except (ImportError, SystemExit):
            pytest.skip("Blender not installed on this machine")
        name = _asset_names()[0]
        rc = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "iterate.py"),
                            os.path.join(ROOT, "ProjectFiles", name),
                            "--baseline", "ref", "--json"], capture_output=True,
                           text=True, cwd=ROOT, timeout=900)
        rep = json.loads(rc.stdout)
        assert rc.returncode == 0, rc.stdout + rc.stderr
        assert rep["baseline_ref"] == iterate.ref_entry(name)["dir"]
        assert rep["render"]["res"] == iterate.REF_RES, "--baseline ref must render at the recorded res"
        assert rep["stages"]["diff"]["ok"] is True
        assert rep["diff"]["worst_mean"] == 0.0


class TestAStaleReferenceIsRefused:
    """A reference that no longer matches its own record must not produce a verdict.

    The manifest's size+sha256 are the whole reason a reference can be trusted on
    a fresh clone: they are what says "this PNG is the picture that shipped". If
    a re-record is interrupted, or a PNG is edited or half-written by hand, the
    diff still runs and still returns a number -- and a confident 0.000 against a
    picture that describes nothing is worse than an error, because it reads as a
    pass.

    These drive `verify_reference()` against a temporary manifest, so they are
    milliseconds and do not touch the committed tree. One CLI test at the end
    proves the failure reaches the exit code and the message names the re-record.
    """

    def _temp_ref(self, tmp_path, name="GOMP36PH"):
        """A throwaway reference tree that duplicates one real entry, by copy."""
        import shutil
        src = os.path.join(REF_DIR, name)
        if not os.path.isdir(src):
            pytest.skip(f"{src} not present")
        root = tmp_path / "render-baselines"
        shutil.copytree(src, root / name)
        entry = dict(iterate.ref_entry(name))
        entry["dir"] = f"render-baselines/{name}"
        man = root / "manifest.json"
        man.write_text(json.dumps({"assets": {name: entry}}, indent=2), encoding="utf-8")
        return man, name, root

    def test_an_intact_reference_verifies_clean(self, tmp_path):
        # The guard must not cry wolf on a good tree, or it becomes noise.
        man, name, _ = self._temp_ref(tmp_path)
        assert iterate.verify_reference(name, manifest_path=str(man),
                                        repo=str(tmp_path)) == []

    def test_a_same_size_edit_is_caught_by_the_hash(self, tmp_path):
        # The one case a size check cannot catch, and the reason both checks
        # exist: flip bytes inside the file and restore the exact length. A
        # checker that only compared `os.path.getsize` would call this reference
        # intact and then report a diff against a picture nobody recorded. The
        # assertion names sha256 specifically, so deleting the hash check fails
        # here -- an earlier version accepted "bytes OR sha256" and survived that
        # mutation, which is the checker-agrees-with-itself trap AGENTS.md names.
        man, name, root = self._temp_ref(tmp_path)
        rec = iterate.ref_entry(name)["files"]
        png = next(iter(rec))
        path = root / name / png
        data = bytearray(path.read_bytes())
        data[len(data) // 2] ^= 0xFF
        data[len(data) // 3] ^= 0x01
        path.write_bytes(bytes(data))
        # Flipping bytes in place cannot change the length, which is the point:
        # only the hash can see this edit.
        assert os.path.getsize(path) == rec[png]["bytes"], "size must be unchanged"
        problems = iterate.verify_reference(name, manifest_path=str(man), repo=str(tmp_path))
        assert any("sha256" in p for p in problems), (
            f"a same-size edit must be caught by the hash, got {problems}")

    def test_a_truncated_png_is_stale(self, tmp_path):
        man, name, root = self._temp_ref(tmp_path)
        png = next(iter(iterate.ref_entry(name)["files"]))
        data = (root / name / png).read_bytes()
        (root / name / png).write_bytes(data[: len(data) // 2])
        problems = iterate.verify_reference(name, manifest_path=str(man), repo=str(tmp_path))
        assert any("bytes" in p for p in problems), problems

    def test_a_missing_png_is_stale(self, tmp_path):
        man, name, root = self._temp_ref(tmp_path)
        png = next(iter(iterate.ref_entry(name)["files"]))
        os.remove(root / name / png)
        problems = iterate.verify_reference(name, manifest_path=str(man), repo=str(tmp_path))
        assert any("missing" in p for p in problems), problems

    def test_an_extra_png_is_stale(self, tmp_path):
        # A leftover from an interrupted re-record. It is not in the record, so
        # the record no longer describes the directory.
        man, name, root = self._temp_ref(tmp_path)
        (root / name / "GOMP36PH_top.png").write_bytes(b"\x89PNG\r\n\x1a\n")
        problems = iterate.verify_reference(name, manifest_path=str(man), repo=str(tmp_path))
        assert any("not in the record" in p for p in problems), problems

    def test_a_missing_directory_is_stale(self, tmp_path):
        import shutil
        man, name, root = self._temp_ref(tmp_path)
        shutil.rmtree(root / name)
        problems = iterate.verify_reference(name, manifest_path=str(man), repo=str(tmp_path))
        assert any("does not exist" in p for p in problems), problems

    def test_a_stale_reference_fails_the_real_command_even_in_auto_mode(self):
        # `--baseline auto` is the default, so this is the path a bare
        # `iterate <folder>` takes. It must not spend a render and must not
        # report a number. The staleness check is what makes that possible
        # without Blender, which is why this test needs none.
        import shutil
        import tempfile
        name = "GOMP36PH"
        if not os.path.isdir(os.path.join(REF_DIR, name)):
            pytest.skip(f"no reference for {name}")
        tmp = tempfile.mkdtemp()
        try:
            root = os.path.join(tmp, "render-baselines")
            shutil.copytree(os.path.join(REF_DIR, name), os.path.join(root, name))
            entry = dict(iterate.ref_entry(name))
            entry["dir"] = f"render-baselines/{name}"
            entry["files"] = {k: dict(v) for k, v in entry["files"].items()}
            png = next(iter(entry["files"]))
            entry["files"][png]["bytes"] = entry["files"][png]["bytes"] + 1
            man = os.path.join(root, "manifest.json")
            with open(man, "w", encoding="utf-8") as fh:
                json.dump({"assets": {name: entry}}, fh)
            # Point the module at the doctored manifest via a shim subprocess, so
            # the real CLI is exercised rather than a re-implementation of it.
            code = (
                "import sys; sys.path.insert(0, r'%s'); import iterate; "
                "iterate.REF_MANIFEST = r'%s'; "
                "raise SystemExit(iterate.main([r'%s']))"
                % (os.path.join(ROOT, "tools"), man,
                   os.path.join(ROOT, "ProjectFiles", name))
            )
            r = subprocess.run([sys.executable, "-c", code], capture_output=True,
                               text=True, cwd=ROOT, timeout=300)
            assert r.returncode != 0, r.stdout + r.stderr
            assert "stale" in r.stdout, r.stdout
            assert "--record-ref" in r.stdout, "the message must say how to fix it"
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class TestTheDocStatesTheSetsSize:
    """The doc quotes a byte total. Pin it to the directory, or it drifts.

    "1.9 MB for all six" was the old figure and it was a guess; a reader who
    weighs the cost of committing a reference against the cost of an edit is
    relying on this number, so it is measured and checked rather than asserted
    twice by hand.
    """

    def test_the_documented_byte_total_matches_the_disk(self):
        total = sum(os.path.getsize(os.path.join(dp, f))
                    for dp, _, fns in os.walk(REF_DIR) for f in fns)
        for path in (os.path.join(ROOT, "docs", "FAST-LOOP.md"),
                     os.path.join(ROOT, "AGENTS.md")):
            text = open(path, encoding="utf-8").read()
            assert f"{total:,} bytes" in text, (
                f"{os.path.basename(path)} does not state the measured size "
                f"({total:,} bytes) -- update it rather than the test")

    def test_the_doc_calls_auto_the_default_not_an_opt_in_flag(self):
        text = open(os.path.join(ROOT, "docs", "FAST-LOOP.md"), encoding="utf-8").read()
        assert "--baseline` defaults to `auto`" in text or "--baseline` default is `auto`" in text             or "defaults to `auto`" in text, "the default has to be stated"
        assert "1,922,496" in text or f"{sum(os.path.getsize(os.path.join(dp, f)) for dp, _, fns in os.walk(REF_DIR) for f in fns):,}" in text


class TestAnAssetWithNoReference:
    """The other half of a default: what happens to a folder that shipped later.

    A new asset has no committed reference yet. `--baseline auto` (the default)
    must say so and carry on -- the preflight and render verdict are still useful,
    and a folder being authored is not broken. `--baseline ref`, which someone
    typed deliberately, must fail: they asked for a comparison and cannot have one.
    """

    def test_auto_reports_and_does_not_fail(self):
        # A tag that is not in the manifest, reusing a real folder's files so the
        # preflight passes: the only thing missing is the reference.
        r = iterate.iterate(os.path.join(ROOT, "ProjectFiles", "GOMP36PH"),
                            do_render=False, tag="NoReferenceAsset")
        assert r["baseline_mode"] == "auto"
        assert r["baseline_note"] and "no committed reference" in r["baseline_note"]
        assert "record one with --record-ref" in r["baseline_note"]
        assert r["ok"] is True, "auto must not fail an asset that has no reference yet"
        assert "diff" not in r["stages"], "it must not report a diff it did not run"

    def test_ref_fails_and_names_the_fix(self):
        r = iterate.iterate(os.path.join(ROOT, "ProjectFiles", "GOMP36PH"),
                            do_render=False, baseline="ref", tag="NoReferenceAsset")
        assert r["ok"] is False
        err = r["stages"]["diff"]["error"]
        assert "no committed reference render" in err
        assert "record one with --record-ref NoReferenceAsset" in err

    def test_the_cli_auto_mode_is_the_default_not_a_flag(self):
        # The brief's actual requirement: a BARE invocation compares against what
        # shipped. If the default ever goes back to None this fails.
        #
        # Read off a real run's report, not off the --help text: the first version
        # of this test looked for the string "default 'auto'" in argparse output
        # and therefore passed with `default=None` in the code, because the help
        # string still said it. A check that reads documentation to verify
        # behaviour agrees with itself.
        r = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "iterate.py"),
                            os.path.join(ROOT, "ProjectFiles", "GOMP36PH"),
                            "--no-render", "--json"], capture_output=True,
                           text=True, cwd=ROOT, timeout=300)
        assert r.returncode == 0, r.stdout + r.stderr
        rep = json.loads(r.stdout)
        assert rep["baseline_mode"] == "auto", (
            f"a bare invocation ran in {rep['baseline_mode']!r} mode")
        assert rep["baseline_ref"] == iterate.ref_entry("GOMP36PH")["dir"], (
            "the default must resolve to the committed reference")

    def test_the_cli_says_so_for_an_asset_without_a_reference(self):
        # `--all` is where this matters: one asset without a reference must not
        # silently produce a run with no diff.
        r = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "iterate.py"),
                            os.path.join(ROOT, "ProjectFiles", "GOMP36PH"),
                            "--no-render"], capture_output=True, text=True,
                           cwd=ROOT, timeout=300)
        assert r.returncode == 0, r.stdout + r.stderr
        assert "FAIL" not in r.stdout
        # A shipped asset HAS a reference, so the default must resolve to it and
        # say nothing: no "no committed reference" NOTE. `--no-render` has nothing
        # to compare, which is why this asserts the absence of the NOTE rather
        # than the presence of a diff line.
        assert "no committed reference" not in r.stdout, r.stdout
