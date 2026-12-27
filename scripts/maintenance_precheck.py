#!/usr/bin/env python3
"""Precheck inteligente para el auto-mantenimiento diario con Antigravity.

100% read-only y sin efectos externos (no envia Telegram ni escribe disco).

Contrato de exit codes (para `orca automations create --precheck`):
  - exit 0 -> hay al menos un problema real que amerita despertar a Antigravity.
  - exit 1 -> todo esta saludable; Orca saltea el run (`skipped_precheck`, 0 tokens).

Chequeos:
  1. Ultima corrida completada de workflows criticos en GitHub Actions.
  2. Salud local del cluster via `healthcheck.diagnose()`.
  3. Disponibilidad basica del sitio publico en Netlify.
"""
import argparse
import contextlib
import json
import os
import shutil
import subprocess
import sys
import tempfile

import requests

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
BASE_DIR = os.path.dirname(SCRIPT_DIR)
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

REPO = os.getenv("GITHUB_REPOSITORY", "JorgeTricarico/El-Industrial")
CRITICAL_WORKFLOWS = (
    "e2e_post_deploy.yml",
    "test_pipeline.yml",
    "dead_man_switch.yml",
)
PUBLIC_BASE_URL = os.getenv("PUBLIC_SITE_URL", "https://el-industrial.netlify.app")
TIMEOUT = 10


def check_github_workflows(repo=REPO, workflows=CRITICAL_WORKFLOWS):
    """Consulta la ultima corrida completada de cada workflow critico."""
    issues = []
    headers = {"Accept": "application/vnd.github+json"}
    token = os.getenv("GITHUB_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"

    for wf in workflows:
        url = (
            f"https://api.github.com/repos/{repo}/actions/workflows/"
            f"{wf}/runs?per_page=1&status=completed"
        )
        try:
            res = requests.get(url, headers=headers, timeout=TIMEOUT)
            if not res.ok:
                continue  # rate-limit o error transitorio de GH API -> no falso positivo
            runs = (res.json() or {}).get("workflow_runs") or []
            if not runs:
                continue
            latest = runs[0]
            if latest.get("conclusion") == "failure":
                run_id = latest.get("id", "?")
                html_url = latest.get("html_url", "")
                name = latest.get("name") or wf
                issues.append(
                    f"CI workflow '{name}' ({wf}) fallo en ultima corrida "
                    f"(run_id={run_id}): {html_url}"
                )
        except Exception:
            continue  # fallo de red local -> no despertar agente en vano
    return issues


def _fetch_origin_main(base_dir=BASE_DIR):
    """Actualiza refs de origin/main sin modificar el working tree."""
    try:
        subprocess.run(
            ["git", "-C", base_dir, "fetch", "origin", "main", "--quiet"],
            timeout=TIMEOUT,
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except (subprocess.TimeoutExpired, FileNotFoundError, OSError):
        pass


def _origin_ahead_count(base_dir=BASE_DIR, ref="origin/main"):
    """Cantidad de commits en `ref` que todavia no estan en HEAD."""
    try:
        out = subprocess.check_output(
            ["git", "-C", base_dir, "rev-list", "--count", f"HEAD..{ref}"],
            timeout=TIMEOUT,
            stderr=subprocess.DEVNULL,
        )
        return int(out.decode("utf-8", errors="replace").strip())
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, FileNotFoundError, OSError, ValueError):
        return 0


def _read_git_blob(base_dir, ref, rel_path):
    """Lee un blob crudo (bytes) desde git sin tocar el working tree."""
    try:
        return subprocess.check_output(
            ["git", "-C", base_dir, "show", f"{ref}:{rel_path}"],
            timeout=TIMEOUT,
            stderr=subprocess.DEVNULL,
        )
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, FileNotFoundError, OSError):
        return None


@contextlib.contextmanager
def _fresh_status_dir(healthcheck_mod, base_dir=BASE_DIR, ref="origin/main"):
    """Si HEAD esta detras de origin/main, redirige STATUS_DIR a un dir temporal
    con status/heartbeat.json de origin/main para evitar falsos positivos sin
    hacer git pull sobre el working tree."""
    _fetch_origin_main(base_dir)
    if _origin_ahead_count(base_dir, ref) <= 0:
        yield
        return

    hb_bytes = _read_git_blob(base_dir, ref, "status/heartbeat.json")
    if hb_bytes is None:
        yield
        return

    with tempfile.TemporaryDirectory(prefix="el_ind_precheck_") as tmp_dir:
        with open(os.path.join(tmp_dir, "heartbeat.json"), "wb") as f:
            f.write(hb_bytes)

        metrics_bytes = _read_git_blob(base_dir, ref, "status/metrics.jsonl")
        if metrics_bytes is not None:
            with open(os.path.join(tmp_dir, "metrics.jsonl"), "wb") as f:
                f.write(metrics_bytes)
        else:
            local_metrics = os.path.join(healthcheck_mod.STATUS_DIR, "metrics.jsonl")
            if os.path.exists(local_metrics):
                try:
                    shutil.copy2(local_metrics, os.path.join(tmp_dir, "metrics.jsonl"))
                except OSError:
                    pass

        orig_status_dir = healthcheck_mod.STATUS_DIR
        healthcheck_mod.STATUS_DIR = tmp_dir
        try:
            yield
        finally:
            healthcheck_mod.STATUS_DIR = orig_status_dir


def check_local_health():
    """Ejecuta `healthcheck.diagnose()` sin efectos externos."""
    try:
        import healthcheck
        with _fresh_status_dir(healthcheck):
            status, problems = healthcheck.diagnose()
        if status == "alert" and problems:
            return [f"healthcheck: {p}" for p in problems]
    except Exception as e:
        return [f"healthcheck error: {type(e).__name__}: {e}"]
    return []


def check_public_site(base_url=PUBLIC_BASE_URL):
    """Verifica disponibilidad basica de /, branding.json y analytics.js."""
    issues = []
    base = base_url.rstrip("/")

    for path in ("/", "/js/modules/analytics.js"):
        try:
            res = requests.get(base + path, timeout=TIMEOUT)
            if res.status_code != 200:
                issues.append(f"sitio publico {path} respondio HTTP {res.status_code}")
        except Exception as e:
            issues.append(f"sitio publico {path} no accesible ({type(e).__name__})")

    try:
        res = requests.get(base + "/config/branding.json", timeout=TIMEOUT)
        if res.status_code != 200:
            issues.append(f"sitio publico /config/branding.json respondio HTTP {res.status_code}")
        else:
            data = res.json()
            if not (isinstance(data, dict) and (data.get("siteName") or "").strip()):
                issues.append("sitio publico /config/branding.json sin siteName")
    except Exception as e:
        issues.append(f"sitio publico /config/branding.json invalido ({type(e).__name__})")

    return issues


def collect_issues():
    issues = []
    issues.extend(check_github_workflows())
    issues.extend(check_local_health())
    issues.extend(check_public_site())
    return issues


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="Imprimir salida en JSON")
    args = parser.parse_args(argv)

    issues = collect_issues()
    needs_attention = len(issues) > 0

    if args.json:
        print(json.dumps({"needs_attention": needs_attention, "issues": issues}, ensure_ascii=False, indent=2))
    elif needs_attention:
        print(f"ISSUES DETECTED ({len(issues)}):")
        for issue in issues:
            print(f"  - {issue}")
    else:
        print("OK: sistema saludable, skip.")

    # Contrato Orca --precheck: 0 = ejecutar agente, != 0 = saltar (skipped_precheck)
    return 0 if needs_attention else 1


if __name__ == "__main__":
    sys.exit(main())
