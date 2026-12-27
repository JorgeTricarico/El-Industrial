"""Tests unitarios para scripts/maintenance_precheck.py (sin red real)."""
import json
import os
import sys
from datetime import datetime, timedelta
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
    monkeypatch.setattr(mp, "_fetch_origin_main", lambda *_a, **_kw: None)
    monkeypatch.setattr(mp, "_origin_ahead_count", lambda *_a, **_kw: 0)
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


def _hb_bytes(last_run_dt, tg_dt=None):
    tg_iso = (tg_dt or last_run_dt).isoformat()
    payload = {
        "nodes": {
            "raspberrypi5": {
                "last_run": last_run_dt.isoformat(),
                "last_outcome": "dup_skip",
                "status": "ok",
            }
        },
        "last_telegram_iso": tg_iso,
        "last_telegram_provider": "gemini",
    }
    return json.dumps(payload).encode("utf-8")


def test_check_local_health_uses_origin_heartbeat_when_behind(monkeypatch, tmp_path):
    import healthcheck

    status_dir = tmp_path / "status"
    status_dir.mkdir()
    stale_dt = datetime.now() - timedelta(hours=48)
    (status_dir / "heartbeat.json").write_bytes(_hb_bytes(stale_dt))
    orig_dir = str(status_dir)

    monkeypatch.setattr(healthcheck, "STATUS_DIR", orig_dir)
    monkeypatch.setattr(healthcheck, "detect_version_drift", lambda _hb: [])
    monkeypatch.setattr(healthcheck, "detect_public_site_stale", lambda: [])
    monkeypatch.setattr(mp, "_fetch_origin_main", lambda *_a, **_kw: None)
    monkeypatch.setattr(mp, "_origin_ahead_count", lambda *_a, **_kw: 3)

    fresh_hb = _hb_bytes(datetime.now())

    def fake_blob(_base_dir, _ref, rel_path):
        if rel_path == "status/heartbeat.json":
            return fresh_hb
        return None

    monkeypatch.setattr(mp, "_read_git_blob", fake_blob)

    assert mp.check_local_health() == []
    assert healthcheck.STATUS_DIR == orig_dir


def test_check_local_health_alerts_when_origin_heartbeat_is_stale(monkeypatch, tmp_path):
    import healthcheck

    status_dir = tmp_path / "status"
    status_dir.mkdir()
    stale_dt = datetime.now() - timedelta(hours=48)
    (status_dir / "heartbeat.json").write_bytes(_hb_bytes(stale_dt))
    orig_dir = str(status_dir)

    monkeypatch.setattr(healthcheck, "STATUS_DIR", orig_dir)
    monkeypatch.setattr(healthcheck, "detect_version_drift", lambda _hb: [])
    monkeypatch.setattr(healthcheck, "detect_public_site_stale", lambda: [])
    monkeypatch.setattr(mp, "_fetch_origin_main", lambda *_a, **_kw: None)
    monkeypatch.setattr(mp, "_origin_ahead_count", lambda *_a, **_kw: 3)

    stale_hb = _hb_bytes(stale_dt)

    def fake_blob(_base_dir, _ref, rel_path):
        if rel_path == "status/heartbeat.json":
            return stale_hb
        return None

    monkeypatch.setattr(mp, "_read_git_blob", fake_blob)

    issues = mp.check_local_health()
    assert any("Heartbeat viejo" in issue for issue in issues)
    assert healthcheck.STATUS_DIR == orig_dir


def test_check_local_health_falls_back_to_local_when_git_blob_missing(monkeypatch, tmp_path):
    import healthcheck

    status_dir = tmp_path / "status"
    status_dir.mkdir()
    stale_dt = datetime.now() - timedelta(hours=48)
    (status_dir / "heartbeat.json").write_bytes(_hb_bytes(stale_dt))
    orig_dir = str(status_dir)

    monkeypatch.setattr(healthcheck, "STATUS_DIR", orig_dir)
    monkeypatch.setattr(healthcheck, "detect_version_drift", lambda _hb: [])
    monkeypatch.setattr(healthcheck, "detect_public_site_stale", lambda: [])
    monkeypatch.setattr(mp, "_fetch_origin_main", lambda *_a, **_kw: None)
    monkeypatch.setattr(mp, "_origin_ahead_count", lambda *_a, **_kw: 2)
    monkeypatch.setattr(mp, "_read_git_blob", lambda *_a, **_kw: None)

    issues = mp.check_local_health()
    assert any("Heartbeat viejo" in issue for issue in issues)
    assert healthcheck.STATUS_DIR == orig_dir
