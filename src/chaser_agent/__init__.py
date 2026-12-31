"""Standalone-first Chaser Agent package."""
__version__ = "0.2.3"

from .windows_questions import leave_wmi_alone as _leave_wmi_alone

_leave_wmi_alone()  # Before anything else is loaded: Python's own WMI helper can end the whole program on a busy computer.
