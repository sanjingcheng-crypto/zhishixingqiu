from __future__ import annotations

import json
import zipfile

from xingqiu_forwarder.diagnostics import export_diagnostics
from xingqiu_forwarder.paths import AppPaths
from xingqiu_forwarder.security import PlaintextProtector
from xingqiu_forwarder.storage import Storage


def test_diagnostics_excludes_sensitive_content(tmp_path) -> None:
    paths = AppPaths(
        root=tmp_path,
        database=tmp_path / "state.db",
        logs=tmp_path / "logs",
        records=tmp_path / "records",
        browser_profile=tmp_path / "browser",
        temporary=tmp_path / "temp",
        diagnostics=tmp_path / "diagnostics",
    )
    paths.ensure()
    storage = Storage(paths.database, PlaintextProtector())
    storage.set_setting("planet_id", "secret-planet-id")
    storage.set_setting("skill_user_id", "secret-user-id")
    storage.add_target_group("机密群名")

    output = export_diagnostics(paths, storage, tmp_path / "bundle.zip")

    with zipfile.ZipFile(output) as archive:
        summary = archive.read("summary.json").decode("utf-8")
        parsed = json.loads(summary)
    assert parsed["configuration"]["planet_configured"] is True
    assert parsed["configuration"]["target_group_count"] == 1
    assert "secret-planet-id" not in summary
    assert "secret-user-id" not in summary
    assert "机密群名" not in summary
