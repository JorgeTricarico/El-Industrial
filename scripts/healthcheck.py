#!/usr/bin/env python3
"""Healthcheck: alerta directa por Telegram cuando el sistema esta en problemas.

Dispara alerta si:
- heartbeat.json no existe o tiene > 26 horas.
- ultimas 3 corridas en metrics.jsonl tuvieron api == "api_fail".
- heartbeat.status != "ok" en la ultima corrida.

Diseñado para correr:
- En la Pi via cron matinal: `0 8 * * *`
- En GitHub Actions como step de failover.yml
"""
import os, json, sys, socket, subprocess
from datetime import datetime, timedelta
import requests
from dotenv import load_dotenv

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
BASE_DIR = os.path.dirname(SCRIPT_DIR)
STATUS_DIR = os.path.join(BASE_DIR, "status")
ENV_FILE = os.path.join(BASE_DIR, ".env")
load_dotenv(ENV_FILE, override=True)

TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID")
THRESHOLD_HOURS = 26  # tolera un dia + 2h de margen
# Fallo sostenido del proveedor:
# - api_fail (error real de codigo/parsing/creds): alertar con 3 corridas seguidas.
# - supplier_down (timeout / No route to host / HTTP 500 externo): alertar solo si
#   hay >= 4 corridas seguidas cubriendo >= 24h (evita ruido por caidas nocturnas).
SUSTAINED_FAIL_RUNS = 3
SUSTAINED_FAIL_STATES = ("api_fail", "supplier_down")
SUSTAINED_SUPPLIER_DOWN_RUNS = int(os.getenv("SUSTAINED_SUPPLIER_DOWN_RUNS", "4"))
SUSTAINED_SUPPLIER_DOWN_HOURS = float(os.getenv("SUSTAINED_SUPPLIER_DOWN_HOURS", "24"))
# Outcomes que representan un FALLO real de un nodo. Un backup que hace dup_skip
# o un nodo que no pudo contactar al proveedor externo (supplier_down) NO esta roto.
NODE_FAILURE_OUTCOMES = frozenset({
    "supplier_fail", "api_fail",
    "partial_fail", "nightly_fail", "pull_fail", "disk_low", "push_fail", "no_tenants", "venv_fail",
})

HOST = socket.gethostname()


def read_heartbeat():
    """Lee heartbeat normalizado al schema multi-nodo. None si no existe."""
    sys.path.insert(0, SCRIPT_DIR)
    try:
        import heartbeat_io
    finally:
        if SCRIPT_DIR in sys.path:
            sys.path.remove(SCRIPT_DIR)
    hb = heartbeat_io.read(STATUS_DIR)
    if not hb.get("nodes") and "last_telegram_iso" not in hb:
        return None
    return hb


def hours_since(iso_ts):
    try:
        ts = datetime.fromisoformat(iso_ts)
        return (datetime.now() - ts).total_seconds() / 3600
    except (TypeError, ValueError):
        return None


def last_n_runs(n=3):
    """Lee las ultimas N entradas con event=='log_metrics' o api status en metrics.jsonl."""
    path = os.path.join(STATUS_DIR, "metrics.jsonl")
    if not os.path.exists(path):
        return []
    try:
        with open(path, "r", encoding="utf-8") as f:
            lines = f.readlines()
    except OSError:
        return []
    parsed = []
    for line in reversed(lines):
        try:
            entry = json.loads(line)
            # Solo nos interesan las corridas de update_products (que tienen campo "api")
            if "api" in entry:
                parsed.append(entry)
                if len(parsed) >= n:
                    break
        except json.JSONDecodeError:
            continue
    return parsed


def detect_version_drift(heartbeat):
    """Compara la version de CADA nodo en el heartbeat con origin/main.

    NO alerta si el nodo simplemente todavia no corrio cron desde el ultimo
    commit (caso normal: commit a las 15:00, cron del nodo a las 20:00; en
    el medio el healthcheck no debe alarmar). Solo alerta si el nodo
    `last_pulled_iso` es POSTERIOR al commit pero la version siguio vieja
    — eso significa git pull esta roto.

    Si falla la red o git, retorna [] silenciosamente.
    """
    if not heartbeat:
        return []
    nodes = heartbeat.get("nodes", {})
    if not nodes:
        return []
    try:
        subprocess.check_call(
            ["git", "-C", BASE_DIR, "fetch", "origin", "--quiet"],
            timeout=15, stderr=subprocess.DEVNULL,
        )
        remote_ver = subprocess.check_output(
            ["git", "-C", BASE_DIR, "rev-parse", "--short", "origin/main"],
            timeout=5, stderr=subprocess.DEVNULL,
        ).decode().strip()
        # Timestamp del ultimo commit en origin/main (ISO).
        remote_commit_iso = subprocess.check_output(
            ["git", "-C", BASE_DIR, "log", "-1", "--format=%cI", "origin/main"],
            timeout=5, stderr=subprocess.DEVNULL,
        ).decode().strip()
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, FileNotFoundError, OSError):
        return []
    if not remote_ver:
        return []
    try:
        remote_dt = datetime.fromisoformat(remote_commit_iso)
        # Convertir a naive local time de Buenos Aires para comparar con los ISO
        # del heartbeat (los nodos corren forzados con TZ='America/Argentina/Buenos_Aires').
        if remote_dt.tzinfo is not None:
            try:
                import zoneinfo
                ar_tz = zoneinfo.ZoneInfo("America/Argentina/Buenos_Aires")
                remote_dt = remote_dt.astimezone(ar_tz).replace(tzinfo=None)
            except Exception:
                remote_dt = remote_dt.astimezone().replace(tzinfo=None)
    except (ValueError, TypeError):
        remote_dt = None

    drifts = []
    for name, entry in nodes.items():
        node_ver = entry.get("version", "")
        if not node_ver or node_ver == "unknown":
            continue
        if node_ver.startswith(remote_ver) or remote_ver.startswith(node_ver):
            continue  # version OK
        # Hay diferencia de version. ¿El nodo pulleo DESPUES del commit?
        last_pulled = entry.get("last_pulled_iso") or entry.get("last_run", "")
        node_pulled_after_commit = False
        if last_pulled and remote_dt:
            try:
                node_dt = datetime.fromisoformat(last_pulled.replace("Z", ""))
                if node_dt.tzinfo is not None:
                    node_dt = node_dt.astimezone().replace(tzinfo=None)
                # 1 min de tolerancia por skew de clocks
                node_pulled_after_commit = node_dt > remote_dt + timedelta(minutes=1)
            except (ValueError, TypeError):
                pass
        if node_pulled_after_commit:
            drifts.append(
                f"Drift de version: el nodo '{name}' corrio HEAD={node_ver} "
                f"pero origin/main esta en {remote_ver}. El nodo no esta pulleando."
            )
        # Si no pulleo despues del commit, NO alertamos: es normal que el nodo
        # tenga version vieja mientras espera su proximo cron.
    return drifts


def _is_ephemeral_node(name):
    """True para runners efimeros de GitHub Actions (no son nodos locales)."""
    sys.path.insert(0, SCRIPT_DIR)
    try:
        import heartbeat_io
        return heartbeat_io.is_ephemeral_runner(name)
    finally:
        if SCRIPT_DIR in sys.path:
            sys.path.remove(SCRIPT_DIR)


def _span_hours(runs):
    """Horas transcurridas entre la corrida mas vieja y la mas nueva (o ahora)."""
    dts = []
    for r in runs:
        ts = r.get("ts")
        if not ts:
            continue
        try:
            dts.append(datetime.fromisoformat(str(ts).replace("Z", "")))
        except ValueError:
            continue
    if not dts:
        return 0.0
    oldest = min(dts)
    newest = max(dts)
    return max((newest - oldest).total_seconds(), (datetime.now() - oldest).total_seconds()) / 3600


def diagnose():
    """Devuelve (status, mensaje). status='ok' o 'alert'."""
    problems = []

    hb = read_heartbeat()
    if hb is None or not hb.get("nodes"):
        problems.append("Sin heartbeat. Ningun nodo reporto aun.")
    else:
        # Multi-nodo: si TODOS los nodos locales tienen last_run > umbral, alertamos.
        # Si al menos uno corrio reciente, OK (el sistema esta vivo aunque
        # alguno del clúster este caido — eso lo cubre system_audit).
        # Ignoramos hostnames efimeros de GH Actions (github-actions, runnervm*, fv-az*).
        ages = []
        for name, entry in hb["nodes"].items():
            if _is_ephemeral_node(name):
                continue
            age = hours_since(entry.get("last_run", ""))
            if age is not None:
                # last_outcome es el signal MAS FRESCO: el pulse corre en cada
                # path (incluido dup_skip), mientras que 'status' solo lo refresca
                # un update_products real. Un backup que dup_skipea deja 'status'
                # viejo, por eso preferimos last_outcome.
                outcome = entry.get("last_outcome") or entry.get("status", "ok")
                ages.append((name, age, outcome))
        if not ages:
            problems.append("heartbeat: ningun nodo con last_run parseable.")
        else:
            min_age_node, min_age, _ = min(ages, key=lambda x: x[1])
            if min_age > THRESHOLD_HOURS:
                detail = ", ".join(f"{n}:{a:.1f}h" for n, a, _ in ages)
                problems.append(
                    f"Heartbeat viejo: nodo mas reciente ({min_age_node}) hace {min_age:.1f}h "
                    f"(umbral {THRESHOLD_HOURS}h). Detalle: {detail}."
                )
            # Fallo en la corrida mas RECIENTE de un nodo — solo si es reciente
            # y es un fallo real del nodo (no supplier_down externo).
            for name, age, outcome in ages:
                if age <= THRESHOLD_HOURS and outcome in NODE_FAILURE_OUTCOMES:
                    problems.append(
                        f"Nodo {name}: ultima corrida fallo (outcome='{outcome}', hace {age:.1f}h)."
                    )

        # Dead-man-switch: telegram global (cualquier nodo lo manda).
        # Si los nodos del cluster estan corriendo (cluster_alive), la falta de
        # Telegram comercial a clientes es NORMAL cuando no hay cambios de precio
        # (nightly_report hace quiet_skip por diseno hasta 7 dias para no spamear).
        # Solo escalamos si pasaron > 7 dias (donde weekly_deadman debio forzar envio)
        # o si el cluster entero esta caido (> THRESHOLD_HOURS).
        tg_iso = hb.get("last_telegram_iso")
        if tg_iso:
            tg_age = hours_since(tg_iso)
            cluster_alive = bool(ages and min(a[1] for a in ages) <= THRESHOLD_HOURS)
            max_allowed_age = (7 * 24) if cluster_alive else _expected_stale_hours()
            if tg_age is not None and tg_age > max_allowed_age:
                problems.append(
                    f"Telegram no se envio hace {tg_age:.1f}h "
                    f"(ultimo proveedor: {hb.get('last_telegram_provider', '?')})."
                )

    # Fallo SOSTENIDO del proveedor:
    # 1) api_fail (error interno/codigo/creds): escala con 3 corridas seguidas.
    last_api_runs = last_n_runs(SUSTAINED_FAIL_RUNS)
    if (len(last_api_runs) >= SUSTAINED_FAIL_RUNS
            and all(r.get("api") == "api_fail" for r in last_api_runs)):
        estados = ", ".join(r.get("api", "?") for r in last_api_runs)
        problems.append(
            f"Las ultimas {len(last_api_runs)} corridas fallaron contra la API Bertual "
            f"(estados: {estados}). Error de API sostenido — revisar credenciales o adapter."
        )
    else:
        # 2) supplier_down (caida externa de Bertual): escala solo si >= 4 corridas
        # seguidas Y >= 24h sin responder (evita ruido por caidas nocturnas).
        last_down_runs = last_n_runs(SUSTAINED_SUPPLIER_DOWN_RUNS)
        if (len(last_down_runs) >= SUSTAINED_SUPPLIER_DOWN_RUNS
                and all(r.get("api") in SUSTAINED_FAIL_STATES for r in last_down_runs)):
            span_h = _span_hours(last_down_runs)
            if span_h >= SUSTAINED_SUPPLIER_DOWN_HOURS:
                problems.append(
                    f"Proveedor Bertual sin respuesta sostenida ({len(last_down_runs)} corridas, "
                    f">{span_h:.0f}h). Nodos locales OK; el sitio sigue sirviendo la ultima lista valida."
                )

    problems.extend(detect_version_drift(hb))

    stale = detect_public_site_stale()
    problems.extend(stale)

    if problems:
        return "alert", problems
    return "ok", []


def _expected_stale_hours(now=None):
    """Cuanto puede tener la data publica sin que sea sospechoso, segun el
    momento de la semana. El cron es Lun-Sab → Sabado a la noche es la
    ultima corrida hasta Lunes 20:00 AR. Mientras tanto la data esta
    'fresca por diseño' aunque tenga 40+ horas.

    Default: THRESHOLD_HOURS (26h). Domingo/Lunes-temprano: hasta 50h.
    """
    now = now or datetime.now()
    wd = now.weekday()  # 0=Lun..6=Dom
    # Domingo todo el dia: ultimo cron fue Sab ~22:00, tolerancia amplia.
    if wd == 6:
        return 50
    # Lunes antes del cron de las 20:00 AR: data sigue siendo del Sabado.
    if wd == 0 and now.hour < 20:
        return 50
    return THRESHOLD_HOURS


def detect_public_site_stale():
    """Para cada tenant active en _registry.yml, fetch su pointer publico
    (https://<url>/latest-json-filename.txt) y verifica que no sea obsoleto.

    Umbral default 26h, pero Domingo y Lunes-antes-de-las-20 se relaja a 50h
    porque el cron es Lun-Sab (no actualiza Domingo).

    La edad se mide desde file_date + 20h en vez de medianoche: el Pi puede
    correr hasta las 22:00 AR, asi que el archivo mas nuevo de un dia tiene
    como minimo 20h de gracia. Sin esto, cualquier archivo con fecha de ayer
    parece 26h+ stale al amanecer aunque el deploy fue reciente.

    Tenants state=testing se saltean: su data es estatica por diseno y no
    representan un fallo de deploy (cubre el falso positivo de demo-electricidad).

    Esto cubre el bug del 27/04-17/05 donde el sitio sirvio data congelada
    porque los deploys de Netlify fallaban silenciosamente.
    """
    from datetime import timedelta
    threshold_h = _expected_stale_hours()
    problems = []
    registry = os.path.join(BASE_DIR, "tenants", "_registry.yml")
    if not os.path.exists(registry):
        return problems
    try:
        import yaml
    except ImportError:
        return problems
    try:
        with open(registry, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
    except (OSError, yaml.YAMLError):
        return problems
    for t in data.get("tenants", []):
        if t.get("state") != "active":
            continue
        url = t.get("netlify_url", "")
        if not url.startswith("http"):
            continue
        try:
            res = requests.get(url.rstrip("/") + "/latest-json-filename.txt", timeout=10)
        except Exception as e:
            problems.append(f"No se pudo consultar sitio de {t.get('slug')}: {type(e).__name__}.")
            continue
        if not res.ok:
            problems.append(f"Sitio publico de {t.get('slug')} no responde (HTTP {res.status_code}).")
            continue
        public_filename = res.text.strip()
        # Extraer la fecha del nombre del archivo: lista_precio_YY-MM-DD_...
        import re
        m = re.search(r"(\d{2}-\d{2}-\d{2})", public_filename)
        if not m:
            continue
        yy, mm, dd = m.group(1).split("-")
        try:
            file_date = datetime.strptime(f"20{yy}-{mm}-{dd}", "%Y-%m-%d")
        except ValueError:
            continue
        # +20h: el Pi corre hasta las 22:00 AR; medir desde medianoche
        # genera falsos positivos cuando GH Actions arranca tarde al dia siguiente.
        effective_deploy = file_date + timedelta(hours=20)
        age_h = max(0, (datetime.now() - effective_deploy).total_seconds() / 3600)
        if age_h > threshold_h:
            problems.append(
                f"Sitio publico {t.get('slug')} sirve data del {file_date.date()} "
                f"({age_h:.0f}h desde ultimo deploy posible, umbral hoy {threshold_h:.0f}h). "
                "El deploy a Netlify NO esta llegando."
            )
    return problems


def send_alert(problems):
    """Envia alerta SOLO a los destinatarios con role=admin habilitados.
    Las alertas tecnicas no van a los clientes pagos.
    """
    if not TELEGRAM_TOKEN:
        print("[telegram] TELEGRAM_TOKEN ausente. No se puede alertar.", file=sys.stderr)
        return False
    sys.path.insert(0, SCRIPT_DIR)
    try:
        import clients as _clients_mod
    finally:
        if SCRIPT_DIR in sys.path:
            sys.path.remove(SCRIPT_DIR)
    recipients = _clients_mod.recipients_for("alert", legacy_chat_id=TELEGRAM_CHAT_ID)
    if not recipients:
        print("[telegram] sin destinatarios admin configurados.", file=sys.stderr)
        return False

    # Rate-limit: si el mismo set de problemas se mando hace < N min, no spamear.
    try:
        sys.path.insert(0, SCRIPT_DIR)
        import alert_throttle
        send_ok, reason = alert_throttle.should_send(problems)
        if not send_ok:
            print(f"[telegram] throttled: {reason}", file=sys.stderr)
            return False
    except ImportError:
        pass  # sin throttle disponible, mandar igual

    # Diagnostico AI con contexto. Solo admin/dev, nunca cliente.
    ai_text, ai_provider = "", "skip"
    try:
        sys.path.insert(0, SCRIPT_DIR)
        import ai_diagnose
        ai_text, ai_provider = ai_diagnose.diagnose(problems)
    except Exception as e:
        ai_text = f"<i>(diagnostico AI no disponible: {type(e).__name__})</i>"

    now = datetime.now().strftime("%d/%m/%Y %H:%M")
    body = f"🔧 <b>Healthcheck — {now} AR</b> <i>(solo dev)</i>\nNodo: {HOST}\n\n"
    body += "<b>Problemas:</b>\n" + "\n".join(f"• {p}" for p in problems)
    if ai_text:
        body += f"\n\n<b>Analisis AI ({ai_provider}):</b>\n{ai_text}"
    body += "\n\nLogs: <code>reports/cron_log.txt</code> y <code>status/metrics.jsonl</code>."
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"

    sent_count = 0
    for chat_id, _name in recipients:
        try:
            res = requests.post(url, data={"chat_id": chat_id, "text": body, "parse_mode": "HTML"}, timeout=15)
            if res.ok:
                sent_count += 1
        except requests.RequestException as e:
            print(f"[telegram] fallo a {chat_id}: {e}", file=sys.stderr)
    return sent_count > 0


def _maybe_auto_fix():
    """Dispara el auto-fix de ultimo recurso si esta habilitado en este nodo y
    el problema es grave y sostenido. No-op en nodos sin AUTO_FIX_ENABLED.

    Auto-gated: auto_fix.should_run() decide (enabled + dias sin update +
    cooldown). Aca solo evitamos el costo si ni siquiera esta habilitado.
    """
    try:
        sys.path.insert(0, SCRIPT_DIR)
        import auto_fix
        if auto_fix.is_enabled():
            auto_fix.main()
    except Exception as e:
        print(f"[auto_fix] no se pudo evaluar: {type(e).__name__}: {e}", file=sys.stderr)


def main():
    status, problems = diagnose()
    _maybe_auto_fix()
    if status == "ok":
        print("OK: sistema saludable.")
        return 0
    print("ALERTA: problemas detectados:")
    for p in problems:
        print(f"  - {p}")
    if send_alert(problems):
        print("Alerta Telegram enviada.")
        return 1  # exit code != 0 para que CI lo marque como fallo
    print("ERROR: no se pudo enviar alerta Telegram.", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
