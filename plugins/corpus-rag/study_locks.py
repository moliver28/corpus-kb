"""The DuckDB file-lock decision for `status` (issue #638).

The engine doctor names the holder PID of a locked DuckDB file in the
check detail. When that PID is the study's own live server, the lock is
expected for a served study, and `status` answers ok instead of
"unreachable". Any other holder stays a failure.

Stdlib only.
"""

from __future__ import annotations

import json
import re

from process_utils import as_pid, pid_alive

_LOCK_CHECK_NAME = "DuckDB file lock"


def holder_pid(doctor_stdout: str) -> int | None:
    """The holder PID in the doctor's DuckDB file-lock check, or None.

    The doctor names the holder in the check detail ("The holder is PID
    12345."). A missing check, another failure, or an unnamed holder
    answers None.
    """
    try:
        report = json.loads(doctor_stdout)
    except ValueError:
        return None
    checks = report.get("checks") if isinstance(report, dict) else None
    if not isinstance(checks, list):
        return None
    for check in checks:
        if not isinstance(check, dict):
            continue
        if check.get("name") != _LOCK_CHECK_NAME or check.get("level") != "FAIL":
            continue
        match = re.search(r"PID (\d+)", str(check.get("detail", "")))
        return int(match.group(1)) if match else None
    return None


def lock_note(doctor_stdout: str, study: dict) -> str | None:
    """The expected-lock line for a study served by its own server, or None.

    None answers for every other case: a foreign holder, a holder the
    doctor did not name, a dead server row, or no lock check at all.
    """
    holder = holder_pid(doctor_stdout)
    server_pid = as_pid(study.get("pid"))
    if holder is None or server_pid is None or holder != server_pid:
        return None
    if not pid_alive(server_pid):
        return None
    return (
        "The DuckDB file lock is held by this study's server "
        f"(PID {server_pid}). That is expected."
    )
