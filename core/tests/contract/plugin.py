"""pytest-Hooks der Vertragsprüfung (in conftest.py importiert):
- Laufzeitprüfung (tests/contract/test_runtime.py) immer zuletzt, damit sie die Aufzeichnungen aller anderen Tests sieht.
- Berichte aller Vertragstests am Ende der Ausgabe (auch mit -q), Vorschläge für tools/apiannotate.js als JSON-Zeilen."""
from __future__ import annotations

import json

from . import recorder


def pytest_collection_modifyitems(session, config, items):
    last = [i for i in items if "contract/test_runtime" in i.nodeid.replace("\\", "/")]
    if last:
        items[:] = [i for i in items if i not in last] + last


def pytest_terminal_summary(terminalreporter, exitstatus, config):
    if not recorder.REPORTS and not recorder.ANNOTATE and not recorder.ERRORS:
        return
    tr = terminalreporter
    tr.section("Vertragsprüfung (api/)")
    for name in sorted(recorder.REPORTS):
        tr.write_line(recorder.REPORTS[name])
        tr.write_line("")
    for a in recorder.ANNOTATE:
        tr.write_line("CONTRACT-ANNOTATE " + json.dumps(a, sort_keys=True, ensure_ascii=False))
    if recorder.ERRORS:
        tr.write_line("CONTRACT-ERRORS " + json.dumps(recorder.ERRORS, sort_keys=True))
