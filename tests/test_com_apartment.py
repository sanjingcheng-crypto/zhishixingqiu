from __future__ import annotations

import subprocess
import sys


def test_desktop_entry_selects_sta_before_automation_imports() -> None:
    completed = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import sys; "
                "import xingqiu_forwarder.ui.application; "
                "print(getattr(sys, 'coinit_flags', None))"
            ),
        ],
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    )

    assert completed.stdout.strip() == "2"
