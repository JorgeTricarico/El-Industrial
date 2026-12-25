"""Tests unitarios para scripts/posthog_summary.py (sin red real)."""
import json
import os
import sys
from unittest.mock import MagicMock

SCRIPT_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "scripts")
sys.path.insert(0, SCRIPT_DIR)
import posthog_summary as ps  # noqa: E402


def test_missing_api_key_returns_0(monkeypatch, capsys):
    monkeypatch.delenv("POSTHOG_PERSONAL_API_KEY", raising=False)
    monkeypatch.setattr(ps, "ENV_FILE", "/nonexistent/.env")
    rc = ps.main([])
    out = capsys.readouterr().out
    assert rc == 0
    assert "POSTHOG_PERSONAL_API_KEY" in out


def test_missing_api_key_json(monkeypatch, capsys):
    monkeypatch.delenv("POSTHOG_PERSONAL_API_KEY", raising=False)
    monkeypatch.setattr(ps, "ENV_FILE", "/nonexistent/.env")
    rc = ps.main(["--json"])
    payload = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert payload["ok"] is False
    assert payload["reason"] == "missing_api_key"


def test_hogql_summary_text_and_json(monkeypatch, capsys):
    monkeypatch.setenv("POSTHOG_PERSONAL_API_KEY", "fake_key")
    monkeypatch.setenv("POSTHOG_PROJECT_ID", "845133")
    monkeypatch.setenv("POSTHOG_API_HOST", "https://us.posthog.com")

    responses = [
        {"results": [[42, 6]]},
        {"results": [[2.5]]},
        {"results": [["abcd1234", 20, 5], ["efgh5678", 10, 2]]},
        {"results": [["tornillo", 15], ["mecha", 7]]},
        {"results": [["taladro xyz", 3]]},
        {"results": [["currency_toggle", 9], ["text_copied", 4]]},
        {"results": [["clientes", 30], ["direct", 12]]},
    ]
    call_idx = {"i": 0}

    def fake_post(url, **_kw):
        m = MagicMock()
        m.ok = True
        m.json.return_value = responses[call_idx["i"]]
        call_idx["i"] += 1
        return m

    monkeypatch.setattr(ps.requests, "post", fake_post)
    rc = ps.main(["--days", "7"])
    out = capsys.readouterr().out
    assert rc == 0
    assert "Visitas ($pageview): 42" in out
    assert "Dispositivos unicos: 6" in out
    assert "abcd1234*: 20 visita(s)" in out
    assert "'tornillo': 15" in out
    assert "'taladro xyz': 3" in out
    assert "currency_toggle: 9" in out
    assert "clientes: 30" in out

    # JSON mode
    call_idx["i"] = 0
    rc_j = ps.main(["--days", "7", "--json"])
    data = json.loads(capsys.readouterr().out)
    assert rc_j == 0
    assert data["ok"] is True
    assert data["pageviews"] == 42
    assert data["unique_devices"] == 6
    assert data["feature_events"]["currency_toggle"] == 9


def test_http_error_handled_gracefully(monkeypatch, capsys):
    monkeypatch.setenv("POSTHOG_PERSONAL_API_KEY", "fake_key")

    def fake_post(*_a, **_kw):
        m = MagicMock()
        m.ok = False
        m.status_code = 403
        m.text = "Forbidden"
        return m

    monkeypatch.setattr(ps.requests, "post", fake_post)
    rc = ps.main(["--json"])
    data = json.loads(capsys.readouterr().out)
    assert rc == 1
    assert data["ok"] is False
    assert data["reason"] == "query_error"
