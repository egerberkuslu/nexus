"""The UI helper which turns a start answer into a toast (needs node and tsc)."""

import json
import shutil
import subprocess

import pytest

from conftest import REPO

SOURCE = REPO / "frontend" / "src" / "utils" / "emulationStart.ts"


@pytest.fixture(scope="module")
def run(tmp_path_factory):
    local = REPO / "frontend" / "node_modules" / ".bin" / "tsc"
    tsc = str(local) if local.exists() else shutil.which("tsc")
    if not tsc or not shutil.which("node"):
        pytest.skip("node or tsc is not installed")
    out = tmp_path_factory.mktemp("js")
    (out / "package.json").write_text('{"type": "module"}')
    subprocess.run(
        [
            tsc,
            "--target",
            "es2020",
            "--module",
            "es2020",
            "--strict",
            "--outDir",
            out,
            SOURCE,
        ],
        check=True,
    )

    def call(code):
        done = subprocess.run(
            ["node", "--input-type=module", "-e", code],
            cwd=out,
            check=True,
            capture_output=True,
            text=True,
        )
        return json.loads(done.stdout)

    return call


@pytest.fixture(scope="module")
def notice(run):
    return lambda *args: run(
        "import {emulationStartNotice as f} from './emulationStart.js';"
        f"console.log(JSON.stringify(f(...{json.dumps(args)})))"
    )


@pytest.fixture(scope="module")
def show(run):
    """Return the toasts which `showStartNotice` puts on the screen."""
    return lambda answer, text: run(
        "import * as m from './emulationStart.js'; const seen = [];"
        "const toast = (t) => seen.push(['warning', t]);"
        "toast.success = (t) => seen.push(['success', t]);"
        "toast.error = (t) => seen.push(['error', t]);"
        f"m.showStartNotice(toast, {json.dumps(answer)}, {json.dumps(text)} ?? undefined);"
        "console.log(JSON.stringify(seen))"
    )


def test_warnings_are_not_success(notice):
    got = notice({"success": True, "warnings": ["devices not created: h1"]})
    assert got["level"] == "warning"
    assert "devices not created: h1" in got["message"]


@pytest.mark.parametrize(
    "answer", [{"success": True, "warnings": []}, {"success": True}, None]
)
def test_plain_start_is_success(notice, answer):
    assert notice(answer, "done") == {"level": "success", "message": "done"}


def test_failure_is_an_error(notice):
    got = notice({"success": False, "message": "no", "warnings": ["x"]})
    assert got == {"level": "error", "message": "no"}


@pytest.mark.parametrize(
    "answer, text, shown",
    [
        (
            {"success": True, "warnings": ["no h1"], "message": "w"},
            "Imported & started",
            [["warning", "w"]],
        ),
        ({"success": False, "message": "no"}, "Imported & started", [["error", "no"]]),
        ({"success": True}, "Imported & started", [["success", "Imported & started"]]),
        ({"success": True}, None, []),
    ],
)
def test_exactly_one_toast_is_shown(show, answer, text, shown):
    assert show(answer, text) == shown


@pytest.mark.parametrize(
    "page",
    ["pages/ProjectList.tsx", "features/projects/components/ImportTopologyModal.tsx"],
)
def test_import_pages_leave_the_start_toast_to_the_helper(page):
    source = (REPO / "frontend" / "src" / page).read_text()
    assert "showStartNotice(toast, " in source
    assert "toast.success(data.started" not in source
