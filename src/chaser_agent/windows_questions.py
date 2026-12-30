"""Answer Python's questions about Windows in this program, so its platform module never asks Windows' management service (WMI).

Python's helper for that (`_wmi`) starts a thread and hands it the address of data on the asking thread's own stack. When Windows takes
longer than 100 ms, the helper gives up and returns while the thread is still running. The thread then goes on using a stack that is
no longer there, and it can end the whole program some time later, in whichever thread has that memory by then. A busy computer is all
it takes, and even platform.node(), which only wants the computer's name, asks. It was reported as
https://github.com/python/cpython/issues/125315. The repair there covers only part of it: 3.12.14 still reads the old stack, and 3.14
copies the data only once its thread has started.

Only switching the helper off isn't enough: Python then runs `cmd /c ver`, which is slow on a busy computer and can open a window. So the
version is answered here, from what Windows has already told this program. The processor's name comes from the environment, as Python
does itself without the helper, so it can be worded differently.
"""
from __future__ import annotations

import os
import sys
from collections.abc import Iterator


def _answer(table: str = "", *keys: str) -> Iterator[str]:
    """In place of platform._wmi_query. An OSError is how it says no, and platform then reads the environment."""
    if table != "OS":
        raise OSError("not supported")
    seen = sys.getwindowsversion()
    # Each can only be too low: the first for a program Windows runs in a compatibility mode, the second when an update left that file alone.
    version = max(tuple(seen[:3]), tuple(seen.platform_version or ()))
    known = {
        "Version": "{}.{}.{}".format(*version),
        "ProductType": str(seen.product_type),
        "BuildType": "Multiprocessor Free",  # What every released Windows says. Only Microsoft's own test builds differ.
        "ServicePackMajorVersion": str(seen.service_pack_major),
        "ServicePackMinorVersion": str(seen.service_pack_minor),
    }
    if not set(keys) <= set(known):
        raise OSError("not supported")
    return iter([known[key] for key in keys])


def leave_wmi_alone() -> None:
    """Call before anything can ask. Safe to call again, and it does nothing except on Windows."""
    if os.name != "nt":
        return
    sys.modules["_wmi"] = None  # type: ignore[assignment]  # So nothing else can import the helper either.
    import platform

    if hasattr(platform, "_wmi_query"):  # Python 3.12 and later
        platform._wmi_query = _answer
