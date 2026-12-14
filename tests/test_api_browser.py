"""A real scan through the web API on the fixture site (browser, no LLM)."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from accessagent.api.app import create_app
from conftest import SiteServer, make_test_settings
from test_api import wait_done

pytestmark = pytest.mark.browser


def test_real_scan_via_api(site_server: SiteServer, tmp_path: Path) -> None:
    settings = make_test_settings().model_copy(
        update={
            "database_path": tmp_path / "db.sqlite",
            "data_dir": tmp_path / "scans",
            "max_pages_per_scan": 3,
        }
    )
    with TestClient(create_app(settings)) as client:
        response = client.post(
            "/api/scans", json={"url": site_server.url("/about.html"), "fix": True, "max_pages": 1}
        )
        assert response.status_code == 202, response.text
        scan_id = response.json()["id"]
        view = wait_done(client, scan_id, timeout=120)
        assert view["scan"]["status"] == "done", view["scan"]["error"]
        assert view["scan"]["fixes_verified"] >= 2  # lang + contrast
        report = client.get(f"/api/scans/{scan_id}/report.html")
        assert report.status_code == 200
        assert "Verified in browser" in report.text
        assert "data:image/jpeg;base64," in report.text  # evidence crops embedded
