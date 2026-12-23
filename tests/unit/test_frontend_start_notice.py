"""The UI helper which turns a start answer into a toast (needs node and tsc)."""

import json
import shutil
import subprocess

import pytest

from conftest import REPO

SOURCE = REPO / "frontend" / "src" / "utils" / "emulationStart.ts"


@pytest.fixture(scope="module")
def notice(tmp_path_factory):
    local = REPO / "frontend" / "node_modules" / ".bin" / "tsc"
    tsc = str(local) if local.exists() else shutil.which("tsc")
    if not tsc or not shutil.which("node"):
        pytest.skip("node or tsc is not installed")
    out = tmp_path_factory.mktemp("js")
    (out / "package.json").write_text('{"type": "module"}')
    subprocess.run(
        [tsc, "--target", "es2020", "--module", "es2020", "--strict", "--outDir", out, SOURCE],
        check=True,
    )

    def call(*args):
        code = (
            "import {emulationStartNotice as f} from './emulationStart.js';"
            f"console.log(JSON.stringify(f(...{json.dumps(args)})))"
        )
        done = subprocess.run(
            ["node", "--input-type=module", "-e", code],
            cwd=out, check=True, capture_output=True, text=True,
        )
        return json.loads(done.stdout)

    return call


def test_warnings_are_not_success(notice):
    got = notice({"success": True, "warnings": ["devices not created: h1"]})
    assert got["level"] == "warning"
    assert "devices not created: h1" in got["message"]


@pytest.mark.parametrize("answer", [{"success": True, "warnings": []}, {"success": True}, None])
def test_plain_start_is_success(notice, answer):
    assert notice(answer, "done") == {"level": "success", "message": "done"}


def test_failure_is_an_error(notice):
    got = notice({"success": False, "message": "no", "warnings": ["x"]})
    assert got == {"level": "error", "message": "no"}
