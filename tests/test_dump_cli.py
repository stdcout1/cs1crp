"""`tools/dump.py` has a working command line, and it is not silent.

The defect this pins is worse than a crash: for the whole life of the project
`python tools/dump.py <crp> --out <dir>` exited **0** and wrote **nothing**,
because the module was a library with no `main()`. A silent zero is
indistinguishable from success to every caller -- a person, a shell script and an
agent all read exit 0 as "it worked". It cost a lane of the port wave real time:
the dump "succeeded", the folder they went on to read was stale, and nothing said
so.

The CLI was appended at the end of the file deliberately, so the line numbers
cited by `docs/dump/07-dds-flip.md` and pinned by
`tests/test_dump_doc_c.py::test_flip_comment_names_the_rule_and_its_line` stay
put. These tests hold both facts at once.
"""
from __future__ import annotations

import os
import subprocess
import sys

import pytest

_HERE = os.path.dirname(os.path.abspath(__file__))
_REPO = os.path.dirname(_HERE)
sys.path.insert(0, os.path.join(_REPO, "tools"))

import dump  # noqa: E402

_DUMP = os.path.join(_REPO, "tools", "dump.py")
_INDEX = os.path.join(_REPO, "cs1types.json")


def _run(*args):
    return subprocess.run([sys.executable, _DUMP, *args], capture_output=True,
                          text=True, cwd=_REPO)


class TestTheCommandLineExists:
    def test_dump_exposes_a_main(self):
        assert callable(dump.main)

    def test_no_arguments_is_an_argument_error_not_a_silent_zero(self):
        """The old behaviour: exit 0, no output, nothing written."""
        r = _run()
        assert r.returncode != 0, "dump.py with no arguments must not exit 0"
        assert "usage" in (r.stdout + r.stderr).lower()

    def test_help_lists_the_output_root_and_does_not_need_the_index(self):
        r = _run("--help")
        assert r.returncode == 0
        assert "--out" in r.stdout
        assert "--index" in r.stdout

    def test_a_missing_package_fails_loudly(self, tmp_path):
        r = _run(str(tmp_path / "nope.crp"), "--out", str(tmp_path / "o"))
        assert r.returncode == 2, r.stdout + r.stderr
        assert "FAIL" in r.stdout or "error" in (r.stdout + r.stderr).lower()

    def test_a_missing_index_names_how_to_build_it(self, tmp_path, monkeypatch):
        r = _run(str(tmp_path / "nope.crp"), "--index", str(tmp_path / "no-index.json"))
        assert r.returncode == 2
        assert "typeindex" in (r.stdout + r.stderr), \
            "the error must say how to build the index, not just that it is absent"


class TestThePinnedLineNumbersStillHold:
    def test_the_cli_is_appended_after_the_dds_flip_comment(self):
        """docs/dump/07-dds-flip.md cites dump.py:120-128; the CLI must not move it."""
        lines = open(_DUMP, encoding="utf-8").read().splitlines()
        assert lines[120].strip().startswith("# Unity uploads DDS bytes as-is")
        assert lines[126].strip() == "image = image.transpose(Image.FLIP_TOP_BOTTOM)"
        # ... and the CLI lives below every line that doc quotes.
        cli_start = next(i for i, l in enumerate(lines) if l.startswith("def main(argv=None)"))
        assert cli_start > 128


@pytest.mark.skipif(not os.path.exists(_INDEX), reason="no cs1types.json in this checkout")
def test_a_real_package_dumps_through_the_cli(tmp_path):
    """End to end, on a package that is in the workshop folder if it is present."""
    crp = r"C:\Users\dev01\Downloads\New folder\steamapps\workshop\content\255710\orion\TTCOrionVII.crp"
    if not os.path.exists(crp):
        pytest.skip("workshop package not present on this machine")
    r = _run(crp, "--out", str(tmp_path))
    assert r.returncode == 0, r.stdout + r.stderr
    out = tmp_path / "TTCOrionVII"
    assert (out / "manifest.json").exists()
    assert list((out / "meshes").glob("*.obj")), "no OBJ meshes were written"
    assert "OK" in r.stdout
