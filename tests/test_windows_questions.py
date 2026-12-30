"""Nothing in this program may reach Python's WMI helper, which can end the program later (chaser_agent/windows_questions.py)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

SOURCE = str(Path(__file__).resolve().parents[1] / "src")
ASK = """
import json, os, platform, subprocess, sys
started = []
sys.addaudithook(lambda event, args: started.append(event) if event in ('subprocess.Popen', 'os.system', 'os.startfile') else None)
platform._uname_cache = None
try:
    import _wmi
    helper = 'imported'
except ImportError:
    helper = 'no helper'
said = [platform.system(), platform.release(), platform.version(), platform.machine(), platform.node(), platform.win32_ver()]
platform.platform(), platform.processor()
print(json.dumps([helper, started, *said]))
"""


def _run(code: str) -> list:
    done = subprocess.run([sys.executable, "-B", "-c", code], capture_output=True, text=True, timeout=120, env={**os.environ, "PYTHONPATH": SOURCE},
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


@pytest.mark.skipif(os.name != "nt", reason="WMI is Windows' own")
@pytest.mark.parametrize("before", ["import chaser_agent", "import platform, chaser_agent", "import platform; platform.uname(); import chaser_agent", "import _wmi, chaser_agent"])
def test_windows_is_never_asked_through_wmi_or_a_command_whatever_was_loaded_first(before: str) -> None:
    helper, started, system, release, version, machine, node, whole = _run(before + ASK)
    assert (helper, started) == ("no helper", [])
    seen = sys.getwindowsversion()
    assert (system, version) == ("Windows", "{}.{}.{}".format(*max(seen[:3], seen.platform_version)))
    assert release and machine == os.environ["PROCESSOR_ARCHITECTURE"]
    assert node.casefold().startswith(os.environ["COMPUTERNAME"].casefold())
    assert whole == [release, version, f"SP{seen.service_pack_major}", "Multiprocessor Free"]


@pytest.mark.skipif(os.name != "nt", reason="WMI is Windows' own")
def test_a_question_it_has_no_answer_for_is_a_plain_no() -> None:
    from chaser_agent.windows_questions import _answer

    for asked in (("CPU", "Manufacturer"), ("OS", "SerialNumber"), ("OS", "Version", "SerialNumber"), ()):
        with pytest.raises(OSError, match="not supported"):
            _answer(*asked)


@pytest.mark.skipif(os.name != "nt", reason="WMI is Windows' own")
@pytest.mark.parametrize(("told", "file", "right"), [((10, 0, 26300), (10, 0, 26100), "10.0.26300"), ((6, 2, 9200), (10, 0, 26100), "10.0.26100"), ((10, 0, 19045), None, "10.0.19045")])
def test_the_version_is_the_higher_of_the_two_windows_gives(monkeypatch: pytest.MonkeyPatch, told: tuple, file: tuple | None, right: str) -> None:
    from chaser_agent import windows_questions

    class Seen(tuple):
        platform_version, product_type, service_pack_major, service_pack_minor = file, 1, 0, 0

    monkeypatch.setattr(windows_questions.sys, "getwindowsversion", lambda: Seen(told))
    assert list(windows_questions._answer("OS", "Version", "ProductType")) == [right, "1"]


@pytest.mark.skipif(os.name == "nt", reason="elsewhere nothing changes")
def test_nothing_changes_elsewhere() -> None:
    from chaser_agent.windows_questions import leave_wmi_alone

    before = sys.modules.get("_wmi", "not there")
    leave_wmi_alone()
    assert sys.modules.get("_wmi", "not there") == before
