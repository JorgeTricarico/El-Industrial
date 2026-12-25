"""Tests unitarios para scripts/maintenance_precheck.py (sin red real)."""
import json
import os
import sys
from unittest.mock import MagicMock

SCRIPT_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "scripts")
sys.path.insert(0, SCRIPT_DIR)
import maintenance_precheck as mp  # noqa: E402


def _mock_resp(ok=True, status_code=200, json_data=None):
    m = MagicMock()
    m.ok = ok
    m.status_code = status_code
    m.json.return_value = json_data if json_data is not None else {}
    return m


def _patch_all_healthy(monkeypatch):
    def fake_get(url, **_kw):
        if "api.github.com" in url:
            return _mock_resp(json_data={"workflow_runs": [{"conclusion": "success", "id": 1, "name": "wf"}]})
        if "branding.json" in url:
            return _mock_resp(json_data={"siteName": "El Industrial"})
        return _mock_resp(status_code=200)

    monkeypatch.setattr(mp.requests, "get", fake_get)
    import healthcheck
    monkeypatch.setattr(healthcheck, "diagnose", lambda: ("ok", []))


def test_all_healthy_returns_exit_1(monkeypatch, capsys):
    _patch_all_healthy(monkeypatch)
    rc = mp.main([])
    out = capsys.readouterr().out
    assert rc == 1
    assert "skip" in out.lower()


def test_failed_workflow_returns_exit_0(monkeypatch, capsys):
    _patch_all_healthy(monkeypatch)

    def fake_get(url, **_kw):
        if "e2e_post_deploy.yml" in url:
            return _mock_resp(json_data={"workflow_runs": [{
                "conclusion": "failure",
                "id": 999,
                "name": "E2E Post-Deploy",
                "html_url": "https://github.com/x/y/actions/runs/999",
            }]})
        if "api.github.com" in url:
            return _mock_resp(json_data={"workflow_runs": [{"conclusion": "success"}]})
        if "branding.json" in url:
            return _mock_resp(json_data={"siteName": "El Industrial"})
        return _mock_resp(status_code=200)

    monkeypatch.setattr(mp.requests, "get", fake_get)
    rc = mp.main([])
    out = capsys.readouterr().out
    assert rc == 0
    assert "E2E Post-Deploy" in out
    assert "999" in out


def test_healthcheck_alert_returns_exit_0(monkeypatch, capsys):
    _patch_all_healthy(monkeypatch)
    import healthcheck
    monkeypatch.setattr(healthcheck, "diagnose", lambda: ("alert", ["Heartbeat viejo"]))
    rc = mp.main([])
    out = capsys.readouterr().out
    assert rc == 0
    assert "Heartbeat viejo" in out


def test_public_site_500_returns_exit_0(monkeypatch, capsys):
    _patch_all_healthy(monkeypatch)

    def fake_get(url, **_kw):
        if "api.github.com" in url:
            return _mock_resp(json_data={"workflow_runs": [{"conclusion": "success"}]})
        if "branding.json" in url:
            return _mock_resp(json_data={"siteName": "El Industrial"})
        if url.endswith("/"):
            return _mock_resp(ok=False, status_code=500)
        return _mock_resp(status_code=200)

    monkeypatch.setattr(mp.requests, "get", fake_get)
    rc = mp.main([])
    out = capsys.readouterr().out
    assert rc == 0
    assert "HTTP 500" in out


def test_json_output_format(monkeypatch, capsys):
    _patch_all_healthy(monkeypatch)
    import healthcheck
    monkeypatch.setattr(healthcheck, "diagnose", lambda: ("alert", ["Test issue"]))
    rc = mp.main(["--json"])
    payload = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert payload["needs_attention"] is True
    assert any("Test issue" in i for i in payload["issues"])
