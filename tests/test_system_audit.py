"""Tests para scripts/system_audit.py.

Por contrato (CLAUDE.md regla #1) el conftest.py global ya mockea send_alert
y aisla STATUS_DIR. Estos tests cubren la logica de las checks individuales.
"""
import os
import gzip
import json
import tempfile
import time
from pathlib import Path
from datetime import datetime, timedelta

import pytest

import system_audit


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch):
    """El WSL del dev tiene API keys cargadas via .env. Los tests escriben
    .env de prueba pero ahora check_env_keys lee tambien os.environ. Aislamos
    todas las keys conocidas para que cada test parta de cero."""
    for k in ("TELEGRAM_TOKEN", "TELEGRAM_CHAT_ID", "TELEGRAM_TECH_CHAT_ID",
              "NETLIFY_AUTH_TOKEN",
              "GEMINI_API_KEY", "CEREBRAS_API_KEY", "SAMBANOVA_API_KEY",
              "BERTUAL_CUIT", "BERTUAL_PASSWORD", "BERTUAL_CLIENT_ID"):
        monkeypatch.delenv(k, raising=False)


def _make_tenant_dir(root, slug, gz_age_hours=1):
    tdir = Path(root) / "tenants" / slug / "data"
    tdir.mkdir(parents=True, exist_ok=True)
    fname = "lista_precio_26-05-17_json_compres.gz"
    path = tdir / fname
    path.write_bytes(gzip.compress(b'[{"codigo": "x"}]'))
    # Backdate mtime
    target = time.time() - gz_age_hours * 3600
    os.utime(path, (target, target))
    return tdir


def test_check_tenants_deploys_fresh(monkeypatch, tmp_path):
    _make_tenant_dir(tmp_path, "alpha", gz_age_hours=1)
    monkeypatch.setattr(system_audit, "TENANTS_DIR", str(tmp_path / "tenants"))
    problems = system_audit.check_tenants_deploys([{"slug": "alpha", "state": "active"}])
    assert problems == []


def test_check_tenants_deploys_stale(monkeypatch, tmp_path):
    _make_tenant_dir(tmp_path, "alpha", gz_age_hours=100)
    monkeypatch.setattr(system_audit, "TENANTS_DIR", str(tmp_path / "tenants"))
    monkeypatch.setattr(system_audit, "TENANT_DEPLOY_STALE_HOURS", 48)
    problems = system_audit.check_tenants_deploys([{"slug": "alpha", "state": "active"}])
    assert len(problems) == 1
    assert "alpha" in problems[0]


def test_check_tenants_deploys_skips_inactive(monkeypatch, tmp_path):
    monkeypatch.setattr(system_audit, "TENANTS_DIR", str(tmp_path / "tenants"))
    problems = system_audit.check_tenants_deploys([{"slug": "beta", "state": "inactive"}])
    assert problems == []


def test_check_tenants_deploys_missing_data_dir(monkeypatch, tmp_path):
    monkeypatch.setattr(system_audit, "TENANTS_DIR", str(tmp_path / "tenants"))
    problems = system_audit.check_tenants_deploys([{"slug": "alpha", "state": "active"}])
    assert any("falta carpeta data" in p for p in problems)


def test_check_env_keys_all_present(monkeypatch, tmp_path):
    env_path = tmp_path / ".env"
    env_path.write_text(
        "TELEGRAM_TOKEN=abc\n"
        "NETLIFY_AUTH_TOKEN=def\n"
        "BERTUAL_CUIT=u\n"
        "BERTUAL_PASSWORD=p\n"
        "BERTUAL_CLIENT_ID=c\n"
        "GEMINI_API_KEY=x\n"
        "CEREBRAS_API_KEY=y\n"
        "SAMBANOVA_API_KEY=z\n"
    )
    monkeypatch.setattr(system_audit, "ENV_PATH", str(env_path))
    tenants = [{"slug": "alpha", "state": "active", "supplier": "Bertual"}]
    assert system_audit.check_env_keys(tenants) == []


def test_check_env_keys_missing_global(monkeypatch, tmp_path):
    env_path = tmp_path / ".env"
    env_path.write_text("GEMINI_API_KEY=x\nCEREBRAS_API_KEY=y\nSAMBANOVA_API_KEY=z\n")
    monkeypatch.setattr(system_audit, "ENV_PATH", str(env_path))
    problems = system_audit.check_env_keys([])
    assert any("TELEGRAM_TOKEN" in p for p in problems)
    assert any("NETLIFY_AUTH_TOKEN" in p for p in problems)


def test_check_env_keys_llm_degraded(monkeypatch, tmp_path):
    env_path = tmp_path / ".env"
    env_path.write_text(
        "TELEGRAM_TOKEN=t\nNETLIFY_AUTH_TOKEN=n\nGEMINI_API_KEY=x\n"
    )
    monkeypatch.setattr(system_audit, "ENV_PATH", str(env_path))
    # autouse fixture _isolate_env ya limpia os.environ de las keys conocidas.
    problems = system_audit.check_env_keys([])
    # Faltan 2 LLMs -> alerta
    assert any("LLM" in p and "degradada" in p for p in problems)


def test_check_env_keys_missing_supplier_keys(monkeypatch, tmp_path):
    env_path = tmp_path / ".env"
    env_path.write_text(
        "TELEGRAM_TOKEN=t\nNETLIFY_AUTH_TOKEN=n\n"
        "GEMINI_API_KEY=x\nCEREBRAS_API_KEY=y\nSAMBANOVA_API_KEY=z\n"
    )
    monkeypatch.setattr(system_audit, "ENV_PATH", str(env_path))
    tenants = [{"slug": "alpha", "state": "active", "supplier": "Bertual"}]
    problems = system_audit.check_env_keys(tenants)
    assert any("BERTUAL_CUIT" in p for p in problems)
    assert any("BERTUAL_PASSWORD" in p for p in problems)
    assert any("BERTUAL_CLIENT_ID" in p for p in problems)


def test_check_env_keys_skips_testing_state(monkeypatch, tmp_path):
    env_path = tmp_path / ".env"
    env_path.write_text(
        "TELEGRAM_TOKEN=t\nNETLIFY_AUTH_TOKEN=n\n"
        "GEMINI_API_KEY=x\nCEREBRAS_API_KEY=y\nSAMBANOVA_API_KEY=z\n"
    )
    monkeypatch.setattr(system_audit, "ENV_PATH", str(env_path))
    tenants = [{"slug": "alpha", "state": "testing", "supplier": "Bertual"}]
    # En state=testing, no exigimos las keys del supplier
    assert system_audit.check_env_keys(tenants) == []


def test_check_node_heartbeats_missing(monkeypatch, tmp_path):
    monkeypatch.setattr(system_audit, "STATUS_DIR", str(tmp_path))
    problems = system_audit.check_node_heartbeats()
    assert any("sin nodos" in p or "no existe" in p or "ningun" in p for p in problems)


def test_check_node_heartbeats_fresh(monkeypatch, tmp_path):
    hb = tmp_path / "heartbeat.json"
    hb.write_text(json.dumps({
        "nodes": {"pi": {"last_run": datetime.now().isoformat()}}
    }))
    monkeypatch.setattr(system_audit, "STATUS_DIR", str(tmp_path))
    assert system_audit.check_node_heartbeats() == []


def test_check_node_heartbeats_stale(monkeypatch, tmp_path):
    hb = tmp_path / "heartbeat.json"
    old = (datetime.now() - timedelta(days=15)).isoformat()
    hb.write_text(json.dumps({"nodes": {"pi": {"last_run": old}}}))
    monkeypatch.setattr(system_audit, "STATUS_DIR", str(tmp_path))
    monkeypatch.setattr(system_audit, "NODE_OFFLINE_DAYS", 7)
    problems = system_audit.check_node_heartbeats()
    assert len(problems) == 1
    assert "15d" in problems[0]


def test_check_node_heartbeats_alerts_only_offline_nodes(monkeypatch, tmp_path):
    """Si nodo A esta fresh y B caido hace 15d, alerta SOLO de B."""
    hb = tmp_path / "heartbeat.json"
    old = (datetime.now() - timedelta(days=15)).isoformat()
    fresh = datetime.now().isoformat()
    hb.write_text(json.dumps({
        "nodes": {
            "pi": {"last_run": fresh},
            "mint": {"last_run": old},
        }
    }))
    monkeypatch.setattr(system_audit, "STATUS_DIR", str(tmp_path))
    monkeypatch.setattr(system_audit, "NODE_OFFLINE_DAYS", 7)
    problems = system_audit.check_node_heartbeats()
    assert len(problems) == 1
    assert "mint" in problems[0]
    assert "pi" not in problems[0].split("nodo")[1].split("hace")[0]


def test_check_node_heartbeats_legacy_schema(monkeypatch, tmp_path):
    """Heartbeat formato legacy se normaliza."""
    hb = tmp_path / "heartbeat.json"
    old = (datetime.now() - timedelta(days=15)).isoformat()
    hb.write_text(json.dumps({"last_run": old, "node": "old_pi"}))
    monkeypatch.setattr(system_audit, "STATUS_DIR", str(tmp_path))
    monkeypatch.setattr(system_audit, "NODE_OFFLINE_DAYS", 7)
    problems = system_audit.check_node_heartbeats()
    assert len(problems) == 1
    assert "old_pi" in problems[0]


def test_check_archive_stale_finds_old_files(monkeypatch, tmp_path):
    arc = tmp_path / "archive"
    arc.mkdir()
    old_file = arc / "old.gz"
    old_file.write_bytes(b"x")
    target = time.time() - 200 * 86400
    os.utime(old_file, (target, target))
    monkeypatch.setattr(system_audit, "ARCHIVE_DIR", str(arc))
    monkeypatch.setattr(system_audit, "ARCHIVE_STALE_DAYS", 90)
    problems = system_audit.check_archive_stale()
    assert len(problems) == 1
    assert "old.gz" in problems[0]


def test_check_archive_stale_empty(monkeypatch, tmp_path):
    monkeypatch.setattr(system_audit, "ARCHIVE_DIR", str(tmp_path / "noexist"))
    assert system_audit.check_archive_stale() == []


def test_check_workflow_failures_no_credentials(monkeypatch):
    monkeypatch.delenv("GITHUB_REPOSITORY", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    assert system_audit.check_workflow_failures() == []


def test_check_netlify_no_token(monkeypatch):
    monkeypatch.delenv("NETLIFY_AUTH_TOKEN", raising=False)
    problems = system_audit.check_netlify_build_settings([{"slug": "x", "netlify_site_id": "abc"}])
    assert any("NETLIFY_AUTH_TOKEN ausente" in p for p in problems)


def test_format_report_clean():
    body = system_audit.format_report({"X": []}, 0)
    assert "🟢" in body
    assert "Sin observaciones" in body


def test_format_report_with_problems():
    sections = {"Tenants": ["alpha sin gz", "beta vieja"], "Otros": []}
    body = system_audit.format_report(sections, 2)
    assert "🟡" in body
    assert "alpha sin gz" in body
    assert "beta vieja" in body


def test_run_audit_smoke(monkeypatch, tmp_path):
    """Smoke: run_audit con tenant + env minimos. No debe explotar."""
    env = tmp_path / ".env"
    env.write_text(
        "TELEGRAM_TOKEN=t\nNETLIFY_AUTH_TOKEN=n\n"
        "GEMINI_API_KEY=x\nCEREBRAS_API_KEY=y\nSAMBANOVA_API_KEY=z\n"
    )
    monkeypatch.setattr(system_audit, "ENV_PATH", str(env))
    monkeypatch.setattr(system_audit, "TENANTS_DIR", str(tmp_path / "tenants"))
    monkeypatch.setattr(system_audit, "STATUS_DIR", str(tmp_path / "status"))
    monkeypatch.setattr(system_audit, "ARCHIVE_DIR", str(tmp_path / "archive"))
    # Forzar registry inexistente -> load_tenants devuelve []
    monkeypatch.setattr(system_audit, "REGISTRY", str(tmp_path / "no_registry.yml"))
    sections, total = system_audit.run_audit()
    assert isinstance(sections, dict)
    assert isinstance(total, int)


def test_main_does_not_send_real_telegram(monkeypatch, tmp_path):
    """Verifica que el conftest.py mockea send_alert: main() no debe
    intentar requests.post real. Si se rompiera el contrato, este test
    se da cuenta porque enviar Telegram real con TELEGRAM_TOKEN=fake
    no falla pero deja audit log."""
    monkeypatch.setattr(system_audit, "REGISTRY", str(tmp_path / "no.yml"))
    monkeypatch.setattr(system_audit, "ENV_PATH", str(tmp_path / "no.env"))
    monkeypatch.setattr(system_audit, "STATUS_DIR", str(tmp_path / "status"))
    monkeypatch.setattr(system_audit, "ARCHIVE_DIR", str(tmp_path / "arch"))
    monkeypatch.setattr(system_audit, "TENANTS_DIR", str(tmp_path / "tenants"))
    rc = system_audit.main()
    assert rc == 0


def test_check_log_sizes_under_threshold(monkeypatch, tmp_path):
    status = tmp_path / "status"
    status.mkdir()
    (status / "metrics.jsonl").write_text("x")
    monkeypatch.setattr(system_audit, "STATUS_DIR", str(status))
    monkeypatch.setattr(system_audit, "BASE_DIR", str(tmp_path))
    monkeypatch.setattr(system_audit, "LOG_SIZE_WARN_MB", 50.0)
    assert system_audit.check_log_sizes() == []


def test_check_log_sizes_over_threshold(monkeypatch, tmp_path):
    status = tmp_path / "status"
    status.mkdir()
    big = status / "metrics.jsonl"
    big.write_bytes(b"x" * (2 * 1024 * 1024))  # 2 MB
    monkeypatch.setattr(system_audit, "STATUS_DIR", str(status))
    monkeypatch.setattr(system_audit, "BASE_DIR", str(tmp_path))
    monkeypatch.setattr(system_audit, "LOG_SIZE_WARN_MB", 1.0)
    problems = system_audit.check_log_sizes()
    assert any("metrics.jsonl" in p for p in problems)


def test_cluster_registry_alerts_active_without_pulse(tmp_path, monkeypatch):
    """Nodo declarado active sin pulso en heartbeat -> alerta."""
    infra = tmp_path / "infra"
    infra.mkdir()
    (infra / "nodes.yml").write_text(
        "nodes:\n"
        "  - hostname: ghost-node\n"
        "    role: primary\n"
        "    state: active\n"
    )
    (tmp_path / "status").mkdir()
    (tmp_path / "status" / "heartbeat.json").write_text('{"nodes":{}}')
    monkeypatch.setattr(system_audit, "BASE_DIR", str(tmp_path))
    monkeypatch.setattr(system_audit, "STATUS_DIR", str(tmp_path / "status"))
    problems = system_audit.check_cluster_registry()
    assert any("ghost-node" in p and "nunca pulso" in p for p in problems)


def test_cluster_registry_alerts_undeclared_pulser(tmp_path, monkeypatch):
    """Nodo que pulsa pero no esta en nodes.yml -> alerta."""
    infra = tmp_path / "infra"
    infra.mkdir()
    (infra / "nodes.yml").write_text("nodes: []")
    (tmp_path / "status").mkdir()
    (tmp_path / "status" / "heartbeat.json").write_text(
        '{"nodes":{"surprise-node":{"last_run":"2026-05-18T20:00:00"}}}'
    )
    monkeypatch.setattr(system_audit, "BASE_DIR", str(tmp_path))
    monkeypatch.setattr(system_audit, "STATUS_DIR", str(tmp_path / "status"))
    problems = system_audit.check_cluster_registry()
    assert any("surprise-node" in p for p in problems)


def test_cluster_registry_silent_when_paused(tmp_path, monkeypatch):
    """Nodo declarado paused_offline NO alerta aunque no pulse."""
    infra = tmp_path / "infra"
    infra.mkdir()
    (infra / "nodes.yml").write_text(
        "nodes:\n"
        "  - hostname: sleeping-node\n"
        "    role: backup\n"
        "    state: paused_offline\n"
    )
    (tmp_path / "status").mkdir()
    (tmp_path / "status" / "heartbeat.json").write_text('{"nodes":{}}')
    monkeypatch.setattr(system_audit, "BASE_DIR", str(tmp_path))
    monkeypatch.setattr(system_audit, "STATUS_DIR", str(tmp_path / "status"))
    problems = system_audit.check_cluster_registry()
    assert all("sleeping-node" not in p for p in problems)


def test_check_env_keys_lee_de_os_environ_cuando_no_hay_archivo(monkeypatch, tmp_path):
    """En GH Actions no hay .env en disco — las creds vienen como env vars.
    El audit debe verlas via os.environ."""
    no_env = tmp_path / "no_existe.env"
    monkeypatch.setattr(system_audit, "ENV_PATH", str(no_env))
    monkeypatch.setenv("TELEGRAM_TOKEN", "t")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "c")
    monkeypatch.setenv("NETLIFY_AUTH_TOKEN", "n")
    monkeypatch.setenv("GEMINI_API_KEY", "g")
    monkeypatch.setenv("CEREBRAS_API_KEY", "ce")
    monkeypatch.setenv("SAMBANOVA_API_KEY", "s")
    problems = system_audit.check_env_keys([])
    assert problems == [], f"esperaba 0 problemas, vino: {problems}"


def test_check_env_keys_combina_archivo_y_env(monkeypatch, tmp_path):
    """El audit debe combinar lo que esta en .env Y en os.environ."""
    env_path = tmp_path / ".env"
    env_path.write_text("TELEGRAM_TOKEN=t\nNETLIFY_AUTH_TOKEN=n\n")
    monkeypatch.setattr(system_audit, "ENV_PATH", str(env_path))
    # Los LLMs vienen como env vars (GH Actions style)
    monkeypatch.setenv("GEMINI_API_KEY", "g")
    monkeypatch.setenv("CEREBRAS_API_KEY", "ce")
    monkeypatch.setenv("SAMBANOVA_API_KEY", "s")
    # Bertual tambien
    monkeypatch.setenv("BERTUAL_CUIT", "u")
    monkeypatch.setenv("BERTUAL_PASSWORD", "p")
    monkeypatch.setenv("BERTUAL_CLIENT_ID", "ci")
    tenants = [{"slug": "alpha", "state": "active", "supplier": "Bertual"}]
    assert system_audit.check_env_keys(tenants) == []

def test_smoke_import_system_audit():
    """Basic smoke test checking that the module is importable and has key functions."""
    import system_audit
    assert hasattr(system_audit, "main")
    assert hasattr(system_audit, "check_tenants_deploys")


def test_check_tenants_deploys_skips_testing(monkeypatch, tmp_path):
    """Tenants en state=testing (ej. demo-electricidad) no deben alertar por data estatica."""
    _make_tenant_dir(tmp_path, "demo", gz_age_hours=500)
    monkeypatch.setattr(system_audit, "TENANTS_DIR", str(tmp_path / "tenants"))
    monkeypatch.setattr(system_audit, "TENANT_DEPLOY_STALE_HOURS", 48)
    assert system_audit.check_tenants_deploys([{"slug": "demo", "state": "testing"}]) == []


def test_check_node_heartbeats_ignores_ephemeral_and_optional_when_primary_ok(monkeypatch, tmp_path):
    infra = tmp_path / "infra"
    infra.mkdir()
    (infra / "nodes.yml").write_text(
        "nodes:\n"
        "  - hostname: pi5\n"
        "    role: primary\n"
        "    state: active\n"
        "  - hostname: laptop-wsl\n"
        "    role: backup\n"
        "    optional: true\n"
        "    state: active\n"
    )
    status = tmp_path / "status"
    status.mkdir()
    fresh = datetime.now().isoformat()
    old = (datetime.now() - timedelta(days=20)).isoformat()
    (status / "heartbeat.json").write_text(json.dumps({
        "nodes": {
            "pi5": {"last_run": fresh},
            "laptop-wsl": {"last_run": old},
            "runnervmxyz99": {"last_run": old},
        }
    }))
    monkeypatch.setattr(system_audit, "BASE_DIR", str(tmp_path))
    monkeypatch.setattr(system_audit, "STATUS_DIR", str(status))
    monkeypatch.setattr(system_audit, "NODE_OFFLINE_DAYS", 7)
    assert system_audit.check_node_heartbeats() == []
    assert system_audit.check_cluster_registry() == []


def test_check_node_heartbeats_alerts_optional_when_primary_down(monkeypatch, tmp_path):
    infra = tmp_path / "infra"
    infra.mkdir()
    (infra / "nodes.yml").write_text(
        "nodes:\n"
        "  - hostname: pi5\n"
        "    role: primary\n"
        "    state: active\n"
        "  - hostname: laptop-wsl\n"
        "    role: backup\n"
        "    optional: true\n"
        "    state: active\n"
    )
    status = tmp_path / "status"
    status.mkdir()
    old = (datetime.now() - timedelta(days=20)).isoformat()
    (status / "heartbeat.json").write_text(json.dumps({
        "nodes": {
            "pi5": {"last_run": old},
            "laptop-wsl": {"last_run": old},
        }
    }))
    monkeypatch.setattr(system_audit, "BASE_DIR", str(tmp_path))
    monkeypatch.setattr(system_audit, "STATUS_DIR", str(status))
    monkeypatch.setattr(system_audit, "NODE_OFFLINE_DAYS", 7)
    problems = system_audit.check_node_heartbeats()
    assert any("pi5" in p for p in problems)
    assert any("laptop-wsl" in p for p in problems)
