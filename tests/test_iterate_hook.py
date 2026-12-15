"""The pre-commit gate: which staged changes run it, and what happens when they do.

The hook itself is four lines of shell (`.githooks/pre-commit`) wrapping
`tools/iterate.py --hook`. What is worth pinning is the DECISION -- a hook that
fires on a docs commit gets turned off by the second person who hits it, and a
hook that stays quiet for an asset edit is worse than none. So the decision is a
pure function (`iterate.hook_decision`) and these tests drive it directly, in
milliseconds, with no git, no commit and no rendering.

The last class drives the real thing once: a scratch git repo with the real
script installed as `core.hooksPath`, a real `git commit` that must be refused,
and a real `git commit` that must pass. That is the only way to know the shell
and the Python agree about what "the hook ran" means.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys

import pytest

import iterate

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
HOOK = os.path.join(ROOT, ".githooks", "pre-commit")


def _git(*args, cwd, check=True):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True,
                          check=check)


class TestHookDecision:
    """`hook_decision(staged_paths, env)` -- pure, no git, no files touched."""

    def test_docs_and_tools_changes_do_not_run_it(self):
        d = iterate.hook_decision(["docs/FAST-LOOP.md", "tools/iterate.py",
                                   "tests/test_iterate_hook.py", "README.md"])
        assert d["run"] is False
        assert d["bypass"] is False
        assert d["assets"] == []
        assert "no asset folder changed" in d["reason"]

    def test_an_asset_file_runs_it_for_that_asset_only(self):
        d = iterate.hook_decision(["ProjectFiles/GOMP36PH/GOMP36PH_BaseColor.png",
                                   "docs/FAST-LOOP.md"])
        assert d["run"] is True
        assert d["assets"] == ["GOMP36PH"]

    def test_two_assets_are_both_named_and_sorted(self):
        d = iterate.hook_decision(["ProjectFiles/MP36TestCar/MP36TestCar.fbx",
                                   "ProjectFiles/GOMP36PH/GOMP36PH.fbx"])
        assert d["assets"] == ["GOMP36PH", "MP36TestCar"]

    def test_a_rig_json_counts_because_it_produces_the_fbx(self):
        # ports/<name>.rig.json is the input to the rig stage; a change there
        # changes the shipped FBX, so it must be preflighted like one.
        assert iterate.hook_decision(["ports/GOMP36PH.rig.json"])["assets"] == ["GOMP36PH"]
        assert iterate.hook_decision(["ports/GOMP36PH.state.json"])["assets"] == ["GOMP36PH"]

    def test_a_path_that_only_looks_like_an_asset_is_skipped(self):
        # ports/README.md is not an asset; it must not be resolved to a folder.
        d = iterate.hook_decision(["ports/README.md"])
        assert d["run"] is False
        assert d["assets"] == []

    def test_a_retired_asset_folder_is_skipped_not_fatal(self):
        # Deleting a whole asset leaves no folder to preflight. That is legal.
        d = iterate.hook_decision(["ProjectFiles/NoSuchAsset/NoSuchAsset.fbx"])
        assert d["run"] is False
        assert d["assets"] == []
        assert "NoSuchAsset" in d["reason"]

    def test_backslashes_and_leading_dot_slash_are_normalised(self):
        # Windows git reports forward slashes, but a hand-built list may not.
        d = iterate.hook_decision(["./ProjectFiles\\GOMP36PH\\GOMP36PH.fbx"])
        assert d["assets"] == ["GOMP36PH"]

    @pytest.mark.parametrize("value", ["1", "true", "TRUE", "yes", "on", "anything"])
    def test_the_bypass_short_circuits(self, value):
        d = iterate.hook_decision(["ProjectFiles/GOMP36PH/GOMP36PH.fbx"],
                                  {"CS1CRP_SKIP_ITERATE": value})
        assert d["run"] is False
        assert d["bypass"] is True

    @pytest.mark.parametrize("value", ["", "0", "false", "off", "no"])
    def test_a_negative_bypass_value_does_not_bypass(self, value):
        # `CS1CRP_SKIP_ITERATE=0` must mean "run it", or the variable becomes a
        # trap for whoever exports it once at the top of a session.
        d = iterate.hook_decision(["ProjectFiles/GOMP36PH/GOMP36PH.fbx"],
                                  {"CS1CRP_SKIP_ITERATE": value})
        assert d["run"] is True
        assert d["bypass"] is False

    def test_no_staged_paths_is_a_no_op(self):
        assert iterate.hook_decision([])["run"] is False

    def test_it_reads_the_environment_when_none_is_passed(self, monkeypatch):
        monkeypatch.setenv("CS1CRP_SKIP_ITERATE", "1")
        assert iterate.hook_decision(["ProjectFiles/GOMP36PH/GOMP36PH.fbx"])["bypass"] is True


class TestTheHookScriptIsTrackedAndHonest:
    def test_the_script_exists_inside_the_repo(self):
        # `.git/hooks` is not shared and not reviewable. The tracked directory is
        # the whole reason this lives at .githooks/pre-commit.
        assert os.path.isfile(HOOK), f"missing {HOOK}"
        assert ".githooks" in HOOK

    def test_it_calls_the_python_gate_and_names_the_bypass(self):
        text = open(HOOK, encoding="utf-8").read()
        assert "iterate.py" in text and "--hook" in text
        assert "core.hooksPath .githooks" in text, "the setup command must be in the file"
        assert "CS1CRP_SKIP_ITERATE" in text, "the bypass must be discoverable"

    def test_a_missing_interpreter_is_not_a_failed_commit(self):
        # A gate that fails closed on "python not found" blocks every commit on a
        # machine that has not set up its venv. It says so and gets out of the way.
        text = open(HOOK, encoding="utf-8").read()
        assert "no python found" in text


class TestTheDocStatesHowToTurnItOnAndHowToSkipIt:
    """A gate nobody can find the switch for is a gate nobody uses.

    The setup command and the bypass are the two facts a fresh agent needs, and
    both are one line in the doc and one line in the hook. Pinning them means a
    later rewrite cannot drop the command and leave a hook that never runs.
    """

    DOC = os.path.join(ROOT, "docs", "FAST-LOOP.md")
    AGENTS = os.path.join(ROOT, "AGENTS.md")

    def test_the_setup_command_and_the_bypass_are_documented(self):
        for path in (self.DOC, self.AGENTS):
            text = open(path, encoding="utf-8").read()
            assert "core.hooksPath .githooks" in text, f"{path} does not say how to enable it"
            assert "CS1CRP_SKIP_ITERATE" in text, f"{path} does not say how to skip it"

    def test_the_doc_names_the_committed_reference_and_its_resolution(self):
        text = open(self.DOC, encoding="utf-8").read()
        assert "--baseline ref" in text
        assert os.path.isdir(os.path.join(ROOT, "tests", "render-baselines"))
        assert "640x360" in text, "the committed resolution must be stated, not implied"
        assert "--record-ref" in text, "the doc must say how to re-record"

    def test_the_doc_no_longer_calls_this_unfinished_work(self):
        # The section used to read "neither done here because they need a decision".
        # Leaving that in place after implementing both is the stale note that
        # teaches the next agent the work is still open.
        text = open(self.DOC, encoding="utf-8").read()
        assert "Two changes worth making next" not in text
        assert "Not enabled here because it would surprise other lanes" not in text
        assert "Needs a call on repo size" not in text


class TestTheHookRefusesAndPassesForReal:
    """One scratch repo, two real `git commit` runs. No mocking of git."""

    @pytest.fixture()
    def repo(self, tmp_path):
        if not shutil.which("git"):
            pytest.skip("git not installed")
        if not (os.path.isdir(os.path.join(ROOT, "ProjectFiles"))):
            pytest.skip("repo has no ProjectFiles/")
        d = tmp_path / "repo"
        d.mkdir()
        _git("init", "-q", "-b", "main", cwd=str(d))
        _git("config", "user.email", "hook-test@example.com", cwd=str(d))
        _git("config", "user.name", "hook test", cwd=str(d))
        _git("config", "commit.gpgsign", "false", cwd=str(d))
        # The script and the tool it calls, copied as they are.
        shutil.copytree(os.path.join(ROOT, ".githooks"), d / ".githooks")
        # The whole tools/ tree: iterate.py imports preflight, prefabcheck and
        # render at module level, and preflight imports fbxbin. A partial copy
        # fails at import and would read as "the hook is broken".
        shutil.copytree(os.path.join(ROOT, "tools"), d / "tools",
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        # One real asset folder, copied whole so preflight has something to judge.
        shutil.copytree(os.path.join(ROOT, "ProjectFiles", "GOMP36PH"),
                        d / "ProjectFiles" / "GOMP36PH")
        (d / "docs").mkdir()
        (d / "docs" / "x.md").write_text("docs\n")
        _git("add", "-A", cwd=str(d))
        _git("commit", "-q", "-m", "base", cwd=str(d))
        # Turn the hook on exactly as the doc says.
        _git("config", "core.hooksPath", ".githooks", cwd=str(d))
        return d

    def test_a_broken_asset_change_is_refused(self, repo):
        # The defect the folder checks exist for: a stray file, which the
        # importer reads as part of the asset and which aborts nothing -- it just
        # silently produces a wrong prefab.
        (repo / "ProjectFiles" / "GOMP36PH" / "leftover_copy.png").write_bytes(b"x")
        _git("add", "-A", cwd=repo)
        r = _git("commit", "-m", "should be refused", cwd=repo, check=False)
        assert r.returncode != 0, "the hook must refuse a broken asset change"
        assert "pre-commit: FAIL GOMP36PH" in r.stderr
        assert "folder.stray" in r.stderr, "the actual error must be printed"
        # Refused means nothing was committed: the log is still just the base.
        log = _git("log", "--oneline", cwd=repo).stdout.strip().splitlines()
        assert len(log) == 1, f"a refused commit left {len(log)} commits behind"

    def test_a_clean_asset_change_passes_and_is_quiet(self, repo):
        (repo / "ProjectFiles" / "GOMP36PH" / "settings.json").write_text("{}\n")
        _git("add", "-A", cwd=repo)
        r = _git("commit", "-m", "clean", cwd=repo, check=False)
        assert r.returncode == 0, r.stderr
        assert "FAIL" not in r.stderr
        assert "FAIL" not in r.stdout

    def test_a_docs_only_commit_never_blocks(self, repo):
        (repo / "docs" / "x.md").write_text("more docs\n")
        _git("add", "-A", cwd=repo)
        r = _git("commit", "-m", "docs", cwd=repo, check=False)
        assert r.returncode == 0, r.stderr

    def test_the_bypass_lets_a_broken_change_through(self, repo):
        (repo / "ProjectFiles" / "GOMP36PH" / "leftover_copy.png").write_bytes(b"x")
        _git("add", "-A", cwd=repo)
        env = dict(os.environ, CS1CRP_SKIP_ITERATE="1")
        r = subprocess.run(["git", "commit", "-m", "bypassed"], cwd=repo,
                           capture_output=True, text=True, env=env)
        assert r.returncode == 0, r.stderr
        assert "skipped" in r.stderr.lower()


class TestTheGateSkipsCleanlyWhenItCannotRun:
    """A gate that cannot run must say so and get out of the way -- not crash.

    This is the difference between a hook people keep and a hook people delete.
    Three ways it can fail to run, all of which must exit 0 with a message that
    names what was NOT checked:

      * the tool is an older revision with no `--hook` at all (the shell probes
        the source for it and skips silently -- the other worktrees sharing this
        git dir run that revision);
      * the interpreter is missing (the shell says so);
      * the tool imports but a sibling module does not (`--hook` degrades to a
        skip; every other mode raises, so a real run never silently loses numpy).
    """

    def test_a_missing_interpreter_skips_without_blocking(self, tmp_path):
        # A real shell run with a PATH holding git but no python at all -- the
        # exact branch `command -v python python3 py` falls through.
        if not os.path.exists(HOOK):
            pytest.skip("hook not present")
        shim = tmp_path / "bin"
        shim.mkdir()
        # A git that answers only the one call the script makes.
        g = shim / "git"
        g.write_text(f"#!/bin/sh\necho {ROOT}\n", encoding="utf-8")
        g.chmod(0o755)
        env = {"PATH": str(shim), "ITERATE_PYTHON": ""}
        r = subprocess.run(["sh", HOOK], capture_output=True, text=True, env=env,
                           cwd=ROOT)
        assert r.returncode == 0, "no interpreter must not fail a commit"
        assert "no python found" in r.stderr
        assert "skipping" in r.stderr.lower()

    def test_git_missing_or_no_toplevel_is_a_silent_skip(self, tmp_path):
        # `set -e` used to turn this into exit 127: a blocked commit with a shell
        # error and no explanation. Every early failure must skip, not fail.
        if not os.path.exists(HOOK):
            pytest.skip("hook not present")
        env = {"PATH": str(tmp_path / "empty"), "ITERATE_PYTHON": ""}
        r = subprocess.run(["sh", HOOK], capture_output=True, text=True, env=env,
                           cwd=ROOT)
        assert r.returncode == 0, f"git missing must not block a commit: {r.stderr}"
        assert "command not found" not in r.stderr
        assert "line " not in r.stderr

    def test_an_older_revision_is_skipped_silently(self, tmp_path):
        # The other worktrees share this git dir, so `core.hooksPath .githooks`
        # points them at *this* script while their tools/iterate.py may predate
        # --hook. Firing a gate from a checkout it cannot judge is noise.
        d = tmp_path / "old"
        (d / "tools").mkdir(parents=True)
        (d / "tools" / "iterate.py").write_text("# no hook here\n", encoding="utf-8")
        script = open(HOOK, encoding="utf-8").read()
        # Run the script with its `root` pointing at the old tree.
        probe = tmp_path / "probe.sh"
        probe.write_text(script.replace("git rev-parse --show-toplevel",
                                        f"echo {d.as_posix()}"), encoding="utf-8")
        r = subprocess.run(["sh", str(probe)], capture_output=True, text=True,
                           cwd=str(d), env=dict(os.environ))
        assert r.returncode == 0
        assert r.stderr.strip() == "", f"an old revision must be silent, got {r.stderr!r}"

    def test_a_half_imported_tool_degrades_to_a_skip(self, tmp_path):
        # The failure the guard exists for: numpy or a sibling tool missing in a
        # checkout whose tools/ is not fully set up. `--hook` must print a skip
        # and exit 0; it must not be a stack trace in the middle of a commit.
        code = (
            "import sys, builtins\n"
            "real = builtins.__import__\n"
            "def fake(name, *a, **k):\n"
            "    if name in ('numpy', 'preflight', 'prefabcheck', 'render'):\n"
            "        raise ImportError('simulated missing ' + name)\n"
            "    return real(name, *a, **k)\n"
            "builtins.__import__ = fake\n"
            "sys.path.insert(0, r'%s')\n"
            "import iterate\n"
            "raise SystemExit(iterate.run_hook(staged=['ProjectFiles/GOMP36PH/x.png']))\n"
            % os.path.join(ROOT, "tools")
        )
        r = subprocess.run([sys.executable, "-c", code], capture_output=True,
                           text=True, cwd=ROOT, timeout=300)
        assert r.returncode == 0, r.stderr
        assert "cannot run here" in r.stderr, r.stderr
        assert "NOT checked" in r.stderr, "a silent pass is not on offer either"
        assert "Traceback" not in r.stderr

    def test_no_staged_asset_is_silent_and_zero(self):
        # Nothing asset-shaped staged: no output, exit 0. This is the common case
        # (docs and tool edits) and it must be invisible.
        rc = iterate.run_hook(staged=["docs/FAST-LOOP.md", "tools/iterate.py"])
        assert rc == 0

    def test_the_gate_never_renders(self):
        # The cost claim in the doc: the gate is the --no-render path only. If it
        # ever called the renderer, every asset-touching commit would cost 4 s
        # and that is the reason people would turn it off.
        import inspect
        src = inspect.getsource(iterate.run_hook)
        assert "do_render=False" in src
        assert "render_mod.render" not in src

    def test_a_real_run_still_fails_loudly_with_the_original_error(self):
        # The other half of the guard: tolerating a broken import in the gate must
        # not tolerate it anywhere else. A real run has to raise THE import error,
        # not a `NameError` on whichever unbound name it touches first -- that
        # names the symptom and hides the cause.
        code = (
            "import sys, builtins\n"
            "real = builtins.__import__\n"
            "def fake(name, *a, **k):\n"
            "    if name == 'numpy':\n"
            "        raise ImportError('simulated missing numpy')\n"
            "    return real(name, *a, **k)\n"
            "builtins.__import__ = fake\n"
            "sys.path.insert(0, r'%s')\n"
            "import iterate\n"
            "iterate.main([r'%s'])\n"
            % (os.path.join(ROOT, "tools"),
               os.path.join(ROOT, "ProjectFiles", "GOMP36PH"))
        )
        r = subprocess.run([sys.executable, "-c", code], capture_output=True,
                           text=True, cwd=ROOT, timeout=300)
        assert r.returncode != 0
        assert "simulated missing numpy" in r.stderr, r.stderr
        assert "NameError" not in r.stderr, (
            "a real run must name the cause, not the unbound name: " + r.stderr)

    def test_one_asset_that_raises_is_skipped_and_the_commit_goes_on(
            self, capsys, monkeypatch):
        # The per-asset guard, which the half-imported test above does NOT reach
        # (that one fails at import time, before any asset is looked at). A
        # preflight can raise on a malformed folder -- a truncated PNG, a JSON rig
        # file that will not parse -- and that has to cost the commit a message,
        # not a traceback. Verified by mutation: replacing run_hook's `continue`
        # with `raise` left the whole suite green until this test existed.
        def boom(*a, **k):
            raise ValueError("malformed folder")

        monkeypatch.setattr(iterate, "iterate", boom)
        rc = iterate.run_hook(staged=["ProjectFiles/GOMP36PH/GOMP36PH.fbx"])
        err = capsys.readouterr().err
        assert rc == 0, "an asset that raises must not fail the commit"
        assert "could not preflight GOMP36PH" in err, err
        assert "malformed folder" in err, "the message must carry the reason"
