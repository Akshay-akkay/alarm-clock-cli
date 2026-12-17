import importlib
import sys

import pytest

import alarm_clock


def test_an_old_python_gets_one_clear_line_instead_of_a_traceback(monkeypatch):
    monkeypatch.setattr(sys, "version_info", (3, 9, 6, "final", 0))

    with pytest.raises(SystemExit) as stopped:
        importlib.reload(alarm_clock)

    assert stopped.value.code == "alarm needs Python 3.11 or newer. This is Python 3.9."


def test_a_supported_python_imports_normally(monkeypatch):
    monkeypatch.setattr(sys, "version_info", (3, 11, 0, "final", 0))
    importlib.reload(alarm_clock)
