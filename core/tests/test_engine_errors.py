"""The page shows the engine's own sentence, not Python's class name or Pyodide's bug-report lines (T-731)."""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def _plain(messages: list[str]) -> list[str]:
    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    src = (ROOT / "web" / "worker.js").read_text(encoding="utf-8")
    fn = re.search(r"^function plainError\(err\) \{.*?^\}", src, re.S | re.M).group(0)
    script = f"{fn}\nconsole.log(JSON.stringify({json.dumps(messages)}.map((m) => plainError(new Error(m)))));"
    out = subprocess.run([node, "--input-type=module", "-e", script], capture_output=True, text=True, check=True)
    return json.loads(out.stdout)


def test_engine_errors_keep_only_the_sentence():
    traceback = ("Traceback (most recent call last):\n  File \"/lib/python3.12/site-packages/fdmcore/api/design.py\", line 12, in edge\n"
                 "    raise ValueError(\"No sharp edge there: click on a corner of the part.\")\n"
                 "ValueError: No sharp edge there: click on a corner of the part.\n")
    assert _plain([
        traceback,
        "fdmcore.errors.PartError: The part isn't closed.",
        "ValueError: No sharp edge there.\nSee https://pyodide.org/en/stable/usage/faq.html for help.",
        "KeyError: ",
        "Engine worker failed to start",
    ]) == [
        "No sharp edge there: click on a corner of the part.",
        "The part isn't closed.",
        "No sharp edge there.",
        "KeyError",
        "Engine worker failed to start",
    ]


def test_a_crashed_engine_says_so_in_plain_words():
    engine = (ROOT / "web" / "engine.js").read_text(encoding="utf-8")
    assert 't("engine.crashed")' in engine
    assert '"engine.crashed":' in (ROOT / "web" / "messages" / "en.js").read_text(encoding="utf-8")
