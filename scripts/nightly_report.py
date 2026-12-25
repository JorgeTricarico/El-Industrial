#!/usr/bin/env python3
"""Reporte ejecutivo nocturno con cadena de fallback de 3 LLMs + plantilla.

Cadena: Gemini 3.1 Flash-Lite -> Cerebras gpt-oss-120b -> SambaNova Llama 3.3 70B -> Plantilla.
La plantilla garantiza que SIEMPRE llega un mensaje a Telegram aunque caigan los 3 LLMs.
"""
import os, json, requests, time, socket
from datetime import datetime, timezone, timedelta
from dotenv import load_dotenv

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
BASE_DIR = os.path.dirname(SCRIPT_DIR)
STATUS_DIR = os.path.join(BASE_DIR, "status")
ENV_FILE = os.path.join(BASE_DIR, ".env")
TENANTS_DIR = os.path.join(BASE_DIR, "tenants")
REGISTRY = os.path.join(TENANTS_DIR, "_registry.yml")

load_dotenv(ENV_FILE, override=True)

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")
CEREBRAS_API_KEY = os.getenv("CEREBRAS_API_KEY")
SAMBANOVA_API_KEY = os.getenv("SAMBANOVA_API_KEY")
TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID")

HOST = socket.gethostname()


import re as _re

# Patrones de keys conocidas que NUNCA deben aparecer en logs.
# Defense-in-depth: aunque el codigo evite poner keys en URLs, si un error
# de tercera-parte las incluye, las redactamos antes de escribir a disco.
_KEY_PATTERNS = [
    _re.compile(r"AIzaSy[A-Za-z0-9_-]{33}"),       # Google API keys (Gemini)
    _re.compile(r"csk-[A-Za-z0-9]{56,}"),           # Cerebras
    _re.compile(r"key=[A-Za-z0-9_-]{20,}"),         # querystring ?key=...
    _re.compile(r"Bearer\s+[A-Za-z0-9_.\-]{20,}"),  # Authorization headers
    _re.compile(r"\d{9,10}:AA[A-Za-z0-9_-]{20,}"),  # Telegram bot token
    _re.compile(r"nfp_[A-Za-z0-9]{20,}"),           # Netlify personal token
]


def _scrub_secrets(text):
    """Reemplaza cualquier secreto detectado por <REDACTED>."""
    s = str(text)
    for pat in _KEY_PATTERNS:
        s = pat.sub("<REDACTED>", s)
    return s


def log_metric(event, detail=""):
    """Append a structured event to status/metrics.jsonl."""
    os.makedirs(STATUS_DIR, exist_ok=True)
    safe_detail = _scrub_secrets(detail)[:500]
    entry = {"ts": datetime.now().isoformat(), "node": HOST, "event": event, "detail": safe_detail}
    try:
        with open(os.path.join(STATUS_DIR, "metrics.jsonl"), "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except OSError as e:
        print(f"[log_metric] no se pudo escribir metrics.jsonl: {e}")


def resolve_latest_model(provider, default_model):
    """Resuelve dinámicamente el modelo más nuevo disponible si el default no se encuentra
    o para auto-actualizar modelos deprecados.
    
    Referencia oficial de modelos:
    - Google Gemini: https://ai.google.dev/gemini-api/docs/models?hl=es-419
    - Cerebras: https://inference-docs.cerebras.ai/llms.txt
    - SambaNova: https://sambanova-systems.mintlify.dev/docs/llms
    """
    # 1. Gemini
    if provider == "gemini":
        if not GEMINI_API_KEY:
            return default_model
        try:
            url = "https://generativelanguage.googleapis.com/v1beta/models"
            headers = {"x-goog-api-key": GEMINI_API_KEY}
            res = requests.get(url, headers=headers, timeout=10)
            if res.status_code == 200:
                models = [m["name"].split("/")[-1] for m in res.json().get("models", [])]
                if default_model in models:
                    return default_model
                # Buscar el modelo más nuevo de la familia flash-lite o flash
                flash_lite_models = [m for m in models if "flash-lite" in m and not m.endswith("-preview") and not m.endswith("-experimental")]
                if flash_lite_models:
                    flash_lite_models.sort(reverse=True)
                    return flash_lite_models[0]
                
                flash_models = [m for m in models if "flash" in m and not m.endswith("-preview")]
                if flash_models:
                    flash_models.sort(reverse=True)
                    return flash_models[0]
        except Exception as e:
            print(f"[resolve_latest_model] Error resolviendo Gemini: {e}")
            
    # 2. Cerebras
    elif provider == "cerebras":
        if not CEREBRAS_API_KEY:
            return default_model
        try:
            url = "https://api.cerebras.ai/v1/models"
            headers = {"Authorization": f"Bearer {CEREBRAS_API_KEY}"}
            res = requests.get(url, headers=headers, timeout=10)
            if res.status_code == 200:
                models = [m["id"] for m in res.json().get("data", [])]
                if default_model in models:
                    return default_model
                # Buscar alternativas
                gpt_oss = [m for m in models if "gpt-oss" in m]
                if gpt_oss:
                    gpt_oss.sort(reverse=True)
                    return gpt_oss[0]
                if models:
                    return models[0]
        except Exception as e:
            print(f"[resolve_latest_model] Error resolviendo Cerebras: {e}")
            
    # 3. SambaNova
    elif provider == "sambanova":
        if not SAMBANOVA_API_KEY:
            return default_model
        try:
            url = "https://api.sambanova.ai/v1/models"
            headers = {"Authorization": f"Bearer {SAMBANOVA_API_KEY}"}
            res = requests.get(url, headers=headers, timeout=10)
            if res.status_code == 200:
                models = [m["id"] for m in res.json().get("data", [])]
                if default_model in models:
                    return default_model
                # Buscar alternativas
                llama_models = [m for m in models if "Llama" in m and "Instruct" in m]
                if llama_models:
                    llama_models.sort(reverse=True)
                    return llama_models[0]
                deepseek_models = [m for m in models if "DeepSeek" in m]
                if deepseek_models:
                    deepseek_models.sort(reverse=True)
                    return deepseek_models[0]
                if models:
                    return models[0]
        except Exception as e:
            print(f"[resolve_latest_model] Error resolviendo SambaNova: {e}")
            
    return default_model


def call_gemini(prompt):
    if not GEMINI_API_KEY:
        raise RuntimeError("GEMINI_API_KEY ausente")
    # SEGURIDAD: la API key va por HEADER (x-goog-api-key), no en el URL.
    # Antes la metiamos en ?key=... y cuando requests lanzaba HTTPError, el
    # mensaje incluia el URL completo con la key. Eso se loggeaba en
    # metrics.jsonl y podia filtrarse. Header keeps it out of error strings.
    #
    # Pagina oficial de referencia para modelos de Gemini:
    # https://ai.google.dev/gemini-api/docs/models?hl=es-419
    model_name = resolve_latest_model("gemini", "gemini-3.1-flash-lite")
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent"
    headers = {"x-goog-api-key": GEMINI_API_KEY, "Content-Type": "application/json"}
    payload = {"contents": [{"parts": [{"text": prompt}]}]}
    last_err = None
    for attempt in range(3):
        try:
            res = requests.post(url, json=payload, headers=headers, timeout=40)
            # Fast-fail en errores no-recuperables: no tiene sentido reintentar
            # si la key es invalida (400/401) o no autorizada (403).
            if res.status_code in (400, 401, 403):
                raise RuntimeError(f"gemini error no-recuperable {res.status_code}: {res.text[:200]}")
            if res.status_code == 429:
                wait = (attempt + 1) * 10
                log_metric("llm_rate_limit", f"gemini attempt={attempt} wait={wait}s")
                time.sleep(wait)
                continue
            res.raise_for_status()
            text = res.json()["candidates"][0]["content"]["parts"][0]["text"].strip()
            if text:
                return text
            last_err = "empty response"
        except RuntimeError:
            raise  # fast-fail: propagar sin reintentar
        except (requests.RequestException, KeyError, ValueError) as e:
            last_err = f"{type(e).__name__}: {e}"
            time.sleep(2)
    raise RuntimeError(f"gemini agotado: {last_err}")


def call_cerebras(prompt):
    if not CEREBRAS_API_KEY:
        raise RuntimeError("CEREBRAS_API_KEY ausente")
    url = "https://api.cerebras.ai/v1/chat/completions"
    headers = {"Authorization": f"Bearer {CEREBRAS_API_KEY}", "Content-Type": "application/json"}
    # Pagina oficial de referencia para modelos de Cerebras:
    # https://inference-docs.cerebras.ai/llms.txt
    model_name = resolve_latest_model("cerebras", "gpt-oss-120b")
    payload = {"model": model_name, "messages": [{"role": "user", "content": prompt}]}
    res = requests.post(url, json=payload, headers=headers, timeout=30)
    res.raise_for_status()
    text = res.json()["choices"][0]["message"]["content"].strip()
    if not text:
        raise RuntimeError("cerebras: respuesta vacia")
    return text


def call_sambanova(prompt):
    if not SAMBANOVA_API_KEY:
        raise RuntimeError("SAMBANOVA_API_KEY ausente")
    url = "https://api.sambanova.ai/v1/chat/completions"
    headers = {"Authorization": f"Bearer {SAMBANOVA_API_KEY}", "Content-Type": "application/json"}
    # Pagina oficial de referencia para modelos de SambaNova:
    # https://sambanova-systems.mintlify.dev/docs/llms
    model_name = resolve_latest_model("sambanova", "Meta-Llama-3.3-70B-Instruct")
    payload = {"model": model_name, "messages": [{"role": "user", "content": prompt}]}
    res = requests.post(url, json=payload, headers=headers, timeout=30)
    res.raise_for_status()
    text = res.json()["choices"][0]["message"]["content"].strip()
    if not text:
        raise RuntimeError("sambanova: respuesta vacia")
    return text


PROVIDERS = [
    ("gemini", call_gemini),
    ("cerebras", call_cerebras),
    ("sambanova", call_sambanova),
]


def render_template_fallback(updated_items, top_brands, top_hikes, fecha, magnitude=None):
    """Mensaje plantilla cuando los 3 LLMs fallan. Garantiza entrega a Telegram.
    Respeta la misma logica de magnitud para no recomendar nada en dia tranquilo.
    """
    if magnitude is None:
        magnitude = classify_magnitude(top_hikes)
    cls = magnitude["class"]
    # Dia tranquilo: una sola linea, sin bullets.
    if cls == "negligible":
        return (
            f"<b>Lista del dia — {fecha}</b>\n"
            f"Dia tranquilo. {len(updated_items)} producto(s) con cambios infimos "
            f"(promedio {magnitude['avg_abs_pct']}%, probable redondeo). "
            f"Nada para avisar.\n"
            f"<i>(IA no disponible hoy)</i>"
        )
    # Resto: bullets en pesos, cantidad segun magnitud.
    n_bullets = {"minor": 2, "moderate": 4, "strong": 5}.get(cls, 3)
    top_changes = []
    for item in updated_items:
        try:
            old_p = float(item.get("old", 0))
            new_p = float(item.get("new", 0))
            if old_p > 0:
                top_changes.append({
                    "name": (item.get("name") or "")[:60],
                    "old": old_p, "new": new_p,
                    "diff": abs(new_p - old_p),
                })
        except (TypeError, ValueError):
            continue
    top_changes.sort(key=lambda x: x["diff"], reverse=True)
    intro = {
        "minor": "Movimiento chico hoy.",
        "moderate": "Cambios normales del dia.",
        "strong": "Hoy hubo cambios importantes.",
    }[cls]
    lines = [
        f"<b>Lista del dia — {fecha}</b>",
        f"{intro} {len(updated_items)} producto(s) actualizado(s).",
        "",
    ]
    for c in top_changes[:n_bullets]:
        lines.append(f"• {c['name']}: pasó de ${c['old']:.2f} a ${c['new']:.2f}")
        lines.append("")
    if cls == "strong":
        lines.append("")
        lines.append("<i>Conviene chequear precios pasados a clientes antes de facturar.</i>")
    lines.append("")
    lines.append("<i>(IA no disponible hoy)</i>")
    return "\n".join(lines)


def get_ai_analysis(prompt):
    """Cadena de fallback. Devuelve (texto, proveedor_usado). proveedor='template' si todos fallaron."""
    for name, fn in PROVIDERS:
        try:
            result = fn(prompt)
            log_metric("llm_used", name)
            return result, name
        except Exception as e:
            log_metric("llm_failed", f"{name}: {type(e).__name__}: {e}")
    return None, "template"


def sanitize_html(text):
    """Telegram HTML solo permite b, i, u, s, code, pre, a. 
    Convierte Markdown residual a HTML y limpia caracteres prohibidos."""
    # 1. Convertir viñetas de Markdown (* o -) al principio de línea a viñetas estándar (•) primero
    # Esto evita que los asteriscos de las viñetas interfieran con la regla de cursiva simple.
    text = _re.sub(r"^[ \t]*[*+-][ \t]+", r"• ", text, flags=_re.MULTILINE)
    
    # 2. Convertir **negrita** a <b>negrita</b>
    text = _re.sub(r"\*\*(.*?)\*\*", r"<b>\1</b>", text)
    
    # 3. Convertir *cursiva* o _cursiva_ a <i>cursiva</i>
    text = _re.sub(r"\*(.*?)\*", r"<i>\1</i>", text)
    text = _re.sub(r"_(.*?)_", r"<i>\1</i>", text)
    
    # 4. Limpiar cualquier asterisco o guión bajo residual
    text = text.replace("*", "").replace("_", "")
    
    # 5. Quitar emojis prohibidos
    for forbidden in ("⚠️", "🚨", "🔥", "💥"):
        text = text.replace(forbidden, "")
        
    return text.strip()


def _send_to_chat(chat_id, message, name=""):
    """Envia un mensaje a un solo chat_id, con fallback HTML -> plano.
    Retorna True si Telegram acepto el mensaje en alguno de los dos formatos.
    """
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
    payload = {"chat_id": chat_id, "text": message, "parse_mode": "HTML", "disable_web_page_preview": True}
    try:
        res = requests.post(url, data=payload, timeout=20)
        if res.ok:
            log_metric("telegram_sent", f"html to={name}({chat_id})")
            return True
        log_metric("telegram_html_fail", f"{name}({chat_id}) {res.status_code}: {res.text[:200]}")
    except requests.RequestException as e:
        log_metric("telegram_html_fail", f"{name}({chat_id}) {type(e).__name__}: {e}")
    plain = message.replace("<b>", "").replace("</b>", "").replace("<i>", "").replace("</i>", "")
    try:
        res = requests.post(url, data={"chat_id": chat_id, "text": plain}, timeout=20)
        if res.ok:
            log_metric("telegram_sent", f"plain to={name}({chat_id})")
            return True
        log_metric("telegram_plain_fail", f"{name}({chat_id}) {res.status_code}: {res.text[:200]}")
    except requests.RequestException as e:
        log_metric("telegram_plain_fail", f"{name}({chat_id}) {type(e).__name__}: {e}")
    return False

def _send_tech_alert(text, trigger_aiops=True):
    """Envia alerta tecnica al chat de admin/dev.

    Si trigger_aiops=False (ej. caida externa esperada de Bertual), aplica
    throttle de 12h para no spammear en cada corrida y NO dispara aiops_remediate.
    """
    if not TELEGRAM_TOKEN:
        return
    if not trigger_aiops:
        try:
            import sys
            sys.path.insert(0, SCRIPT_DIR)
            try:
                import alert_throttle
                send_ok, reason = alert_throttle.should_send(
                    [text], window_min=720, status_dir=STATUS_DIR
                )
                if not send_ok:
                    log_metric("tech_alert_throttled", reason)
                    return
            finally:
                if SCRIPT_DIR in sys.path:
                    sys.path.remove(SCRIPT_DIR)
        except Exception:
            pass
    try:
        import clients as _c
    except ImportError:
        return
    legacy = os.getenv("TELEGRAM_CHAT_ID")
    recipients = _c.recipients_for("alert", legacy_chat_id=legacy)
    if not recipients:
        return
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
    for chat_id, _name in recipients:
        try:
            requests.post(url, data={"chat_id": chat_id, "text": text, "parse_mode": "HTML"}, timeout=15)
        except requests.RequestException:
            pass

    # AIOps: solo cuando trigger_aiops=True y es una alerta tecnica real
    if trigger_aiops and ("⚠️" in text or "error" in text.lower() or "fail" in text.lower() or "falla" in text.lower()):
        try:
            import subprocess, sys
            aiops_script = os.path.join(SCRIPT_DIR, "aiops_remediate.py")
            if os.path.exists(aiops_script):
                subprocess.Popen([sys.executable, aiops_script, text], start_new_session=True)
        except Exception:
            pass


def send_telegram(message, clients_path=None):
    """Broadcast a destinatarios habilitados como report (admin + client).

    clients_path: ruta al clients.yml del tenant. Si None, usa el legacy del
                  repo raiz (config/clients.yml). Pasar
                  tenants/<slug>/config/clients.yml para multi-tenant.
    Retorna True si llego al menos a un destinatario.
    """
    if not TELEGRAM_TOKEN:
        log_metric("telegram_skip", "TELEGRAM_TOKEN ausente")
        return False
    # Import perezoso para no crear dependencia circular con tests.
    sys_path_added = False
    try:
        import clients as _clients_mod  # noqa: F401
    except ImportError:
        import sys
        sys.path.insert(0, SCRIPT_DIR)
        sys_path_added = True
        import clients as _clients_mod
    finally:
        if sys_path_added:
            import sys
            if SCRIPT_DIR in sys.path:
                sys.path.remove(SCRIPT_DIR)

    recipients = _clients_mod.recipients_for(
        "report", legacy_chat_id=TELEGRAM_CHAT_ID, path=clients_path,
    )
    if not recipients:
        log_metric("telegram_skip", "sin destinatarios configurados")
        return False

    sent_count = 0
    for chat_id, name in recipients:
        if _send_to_chat(chat_id, message, name=name):
            sent_count += 1
    log_metric("telegram_broadcast", f"sent={sent_count}/{len(recipients)}")
    return sent_count > 0


# Umbral en % por debajo del cual un cambio individual se considera "ruido"
# (redondeo del proveedor, ajuste por centavos). No amerita accion comercial.
NOISE_PCT = 0.5
# Umbral del cambio MEDIO global por debajo del cual el dia se clasifica
# como "ruidoso" (no hay movimiento real, solo recalculos).
MAGNITUDE_NEGLIGIBLE = 1.0   # < 1% promedio = dia sin novedades
MAGNITUDE_MINOR = 3.0        # < 3% promedio = movimiento chico
MAGNITUDE_MODERATE = 8.0     # < 8% promedio = movimiento normal
# >= MAGNITUDE_MODERATE -> dia "fuerte"


def classify_magnitude(top_hikes):
    """Clasifica el dia en base a magnitud de cambios.

    Devuelve dict con:
      class: 'negligible' | 'minor' | 'moderate' | 'strong'
      avg_abs_pct: promedio absoluto de % de cambio (para contexto)
      max_pct: maximo % observado (signo preservado)
      meaningful_count: cuantos items pasan NOISE_PCT
      noise_count: cuantos items estan POR DEBAJO de NOISE_PCT (redondeo)
    """
    if not top_hikes:
        return {"class": "negligible", "avg_abs_pct": 0.0, "max_pct": 0.0,
                "meaningful_count": 0, "noise_count": 0}
    abs_pcts = [abs(h["p"]) for h in top_hikes]
    avg = sum(abs_pcts) / len(abs_pcts)
    max_p = max(top_hikes, key=lambda h: abs(h["p"]))["p"]
    meaningful = sum(1 for p in abs_pcts if p >= NOISE_PCT)
    noise = len(abs_pcts) - meaningful
    if avg < MAGNITUDE_NEGLIGIBLE and abs(max_p) < MAGNITUDE_MINOR:
        cls = "negligible"
    elif avg < MAGNITUDE_MINOR:
        cls = "minor"
    elif avg < MAGNITUDE_MODERATE:
        cls = "moderate"
    else:
        cls = "strong"
    return {"class": cls, "avg_abs_pct": round(avg, 2),
            "max_pct": round(max_p, 2),
            "meaningful_count": meaningful, "noise_count": noise}


_MAGNITUDE_INSTRUCTIONS = {
    "negligible": (
        "DIA TRANQUILO. Cambios infimos (probable redondeo del mayorista). "
        "HACELO ASI: una sola linea diciendo que el dia fue tranquilo, "
        "los cambios son minimos, no hace falta tocar la lista ni avisar "
        "a clientes. SIN bullets. SIN recomendacion de re-cotizar. "
        "Ej: 'Dia tranquilo. Cambios de centavos en pocos items, no hace falta "
        "ajustar nada.' Listo."
    ),
    "minor": (
        "MOVIMIENTO CHICO. Subas/bajas chicas. "
        "HACELO ASI: 1 linea de resumen + 2-3 bullets con los items que mas "
        "cambiaron EN PESOS. Si hay UN producto puntual que cambio mas de 5%, "
        "mencionar al final 'si tenes cotizacion abierta con ese, revisalo'. "
        "Sino, sin recomendacion."
    ),
    "moderate": (
        "MOVIMIENTO NORMAL del dia. "
        "HACELO ASI: 1 linea de resumen + 3-5 bullets con los productos que mas "
        "subieron/bajaron en pesos. Si se ve algun rubro mas afectado "
        "(electrico, construccion, herramientas), mencionalo en el resumen. "
        "Linea final: 'conviene repasar cotizaciones abiertas de [rubro] antes "
        "de facturar'."
    ),
    "strong": (
        "MOVIMIENTO FUERTE del mayorista. "
        "HACELO ASI: 1 linea contundente (sin alarmismo) + top 5 bullets con "
        "los productos mas movidos (pesos viejo -> nuevo). Si hay un rubro "
        "claramente mas afectado, decirlo. Linea final concreta: 'pasa de "
        "nuevo precios a los clientes que cotizaste esta semana, varios "
        "cambiaron bastante'."
    ),
}


def build_prompt(updated_items, top_brands, top_hikes, magnitude=None):
    if magnitude is None:
        magnitude = classify_magnitude(top_hikes)
    magnitude_block = _MAGNITUDE_INSTRUCTIONS[magnitude["class"]]
    # Top 5 con pesos viejo/nuevo para que el LLM pueda mostrar montos reales.
    top_changes = []
    for item in updated_items[:30]:
        try:
            old_p = float(item.get("old", 0))
            new_p = float(item.get("new", 0))
            if old_p > 0:
                top_changes.append({
                    "name": (item.get("name") or "")[:60],
                    "marca": item.get("marca") or item.get("brand") or "",
                    "old": round(old_p, 2),
                    "new": round(new_p, 2),
                    "pct": round((new_p - old_p) / old_p * 100, 2),
                })
        except (TypeError, ValueError):
            continue
    top_changes.sort(key=lambda x: abs(x["new"] - x["old"]), reverse=True)
    top_changes = top_changes[:5]
    return f"""Sos el ayudante de un mayorista chico de electricidad y ferreteria
en Argentina. EL le compra a mayoristas mas grandes (tipo Bertual) y le vende
a ferreterias, electricistas, arquitectos y constructores que cotizan obras.

Tu Telegram nocturno le avisa que paso hoy con la lista del mayorista al que
le compra. El usa esa info para decidir si tiene que actualizar su propia lista
o repasar cotizaciones que ya paso a clientes.

Quien lo lee es un comerciante practico, no un analista. Tiene 30 segundos
para leerlo entre llamadas. No le hables como consultor.

Reglas duras (no negociables):
- TONO: coloquial argentino, directo. Como un amigo del local que sabe del
  rubro. Hablale de "vos", no de "usted".
- PROHIBIDO: "critico", "alarmante", "riesgo", "historico", "masivo",
  "sin precedentes". Sin emojis exagerados. 
- EMOJI INICIAL: Usá 🟢 para días tranquilos/leves, 🟡 para normales, y 🔴 para fuertes. Opcionalmente un 📌. Nada más.
- MOSTRAR CAMBIOS EN PESOS EN LENGUAJE NATURAL: "pasó de $1.075 a $1.082". 
  Prohibido usar flechas matemáticas como "->" o "→". El % es complemento, va
  entre parentesis si entra.
- MAXIMO 600 caracteres (mensaje breve).
- Sin "Hola" ni "Saludos". Directo al grano.
- "Cotizacion", "lista", "facturar", "rubro" son palabras ADECUADAS (es B2B,
  no kiosco). Lo que NO va es alarmismo ni jerga consultora ("recalibrar",
  "estrategico", "panorama").

Datos del dia:
- Productos actualizados: {len(updated_items)}
- Cambio promedio absoluto: {magnitude['avg_abs_pct']}%
- Cambio mas grande: {magnitude['max_pct']:+.2f}%
- Items significativos (>= {NOISE_PCT}%): {magnitude['meaningful_count']}
- Items de ruido (< {NOISE_PCT}%, redondeo): {magnitude['noise_count']}
- Top cambios en pesos: {top_changes}

{magnitude_block}

Formato: HTML simple solo con <b>negrita</b> y bullets con "• ". OBLIGATORIO: Separá CADA PÁRRAFO Y CADA BULLET con una línea en blanco (doble salto de línea) para reducir la fatiga visual al leer."""


def load_registry():
    if not os.path.exists(REGISTRY):
        return []
    try:
        import yaml
    except ImportError as e:
        print(f"[nightly_report] pyyaml no instalado: {e}", file=sys.stderr)
        return []
    try:
        with open(REGISTRY, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f)
            if not isinstance(data, dict):
                return []
            return data.get("tenants", [])
    except (OSError, Exception) as e:
        print(f"[nightly_report] Error cargando _registry.yml: {e}", file=sys.stderr)
        return []


def _compute_stats(updated_items):
    """Calcula top_brands + top_hikes a partir del set updated."""
    stats_marcas = {}
    aumentos = []
    for item in updated_items:
        brand = item.get("marca") or item.get("brand") or item.get("Familia") or "Otras"
        stats_marcas[brand] = stats_marcas.get(brand, 0) + 1
        try:
            old_p = float(item.get("old", 0))
            new_p = float(item.get("new", 0))
            if old_p > 0:
                diff = ((new_p - old_p) / old_p) * 100
                aumentos.append({"n": item.get("name", brand), "p": diff, "m": brand})
        except (TypeError, ValueError) as e:
            log_metric("price_parse_fail", f"{item.get('code', '?')}: {e}")
    top_brands = sorted(stats_marcas.items(), key=lambda x: x[1], reverse=True)[:5]
    top_hikes = sorted(aumentos, key=lambda x: x["p"], reverse=True)[:15]
    return top_brands, top_hikes


def _update_telegram_heartbeat(provider, status_dir, slug=None):
    """Dead-man-switch + dedupe per-tenant. Registra envio en heartbeat."""
    try:
        import sys as _sys
        _sys.path.insert(0, SCRIPT_DIR)
        import heartbeat_io
        heartbeat_io.update_telegram(status_dir, provider, datetime.now().isoformat(), slug=slug)
    except (OSError, ImportError) as e:
        log_metric("heartbeat_update_fail", f"{type(e).__name__}: {e}")


def _archive_accum(accum_path, status_dir):
    """Mueve accum a status_dir/archive/ con timestamp.

    Fail-safe: si rename falla (cross-fs, permisos), intenta copy+unlink.
    Si todo falla, loguea pero NO propaga: el archive es housekeeping,
    perderlo no debe romper el envio.
    """
    archive_dir = os.path.join(status_dir, "archive")
    try:
        os.makedirs(archive_dir, exist_ok=True)
    except OSError as e:
        log_metric("archive_fail", f"mkdir: {type(e).__name__}: {e}")
        return
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    dest = os.path.join(archive_dir, f"accum_{ts}.json")
    try:
        os.rename(accum_path, dest)
    except OSError as e:
        log_metric("archive_fail", f"rename: {type(e).__name__}: {e}")
        # Plan B: copy + unlink (cross-fs case)
        try:
            import shutil
            shutil.copy2(accum_path, dest)
            os.remove(accum_path)
            log_metric("archive_recovered", f"via copy+unlink {dest}")
        except OSError as e2:
            log_metric("archive_fail", f"copy_fallback: {type(e2).__name__}: {e2}")
            return  # No prune si no pudimos archivar
    try:
        prune_old_archives(archive_dir, days=90)
    except Exception as e:
        log_metric("archive_prune_fail", f"{type(e).__name__}: {e}")


# Lun=0, Mar=1, ..., Sab=5, Dom=6. Default: Lun-Sab garantizado.
# Override via env GUARANTEED_WEEKDAYS="0,1,2,3,4,5,6" para incluir domingo.
def _guaranteed_weekdays():
    raw = os.getenv("GUARANTEED_WEEKDAYS", "0,1,2,3,4,5")
    try:
        return {int(x.strip()) for x in raw.split(",") if x.strip()}
    except ValueError:
        return {0, 1, 2, 3, 4, 5}


def _is_guaranteed_day(now=None):
    """True si hoy es un dia donde DEBE llegar 1 mensaje al cliente."""
    now = now or datetime.now()
    return now.weekday() in _guaranteed_weekdays()


def _filler_body(reason, days_since=None):
    """Mensajes 'sistema OK' que respetan el tono mayorista B2B sin alarmismo."""
    if reason == "no_changes":
        return (
            "Hoy no hubo cambios en la lista del mayorista. "
            "Sistema OK, podes mantener los precios actuales en cotizaciones abiertas."
        )
    if reason == "supplier_down":
        return (
            "Hoy el mayorista no respondio o no actualizo la lista. "
            "Sistema OK, los precios que tenes vigentes siguen siendo los ultimos conocidos."
        )
    if reason == "weekly_deadman":
        days_str = str(days_since) if days_since is not None else "varios"
        return (
            f"Hace {days_str} dias que no hay cambios en la lista del mayorista. "
            "Sistema funcionando, te aviso por las dudas.\n"
            "<i>(Si lo vieras varios dias seguidos, avisame.)</i>"
        )
    return "Sistema OK."


def _get_tenant_last_api_status(slug):
    """Devuelve el ultimo 'api' status registrado para este tenant en metrics.jsonl."""
    metrics_path = os.path.join(STATUS_DIR, "metrics.jsonl")
    if not os.path.exists(metrics_path):
        return None
    try:
        with open(metrics_path, "r", encoding="utf-8") as f:
            for line in reversed(f.readlines()):
                if not line.strip():
                    continue
                try:
                    entry = json.loads(line)
                    if entry.get("tenant") == slug and "api" in entry:
                        return entry["api"]
                except Exception:
                    pass
    except Exception:
        pass
    return None


def process_tenant_report(tenant):
    """Genera y envia el reporte nocturno de UN tenant.

    Lee tenants/<slug>/status/daily_accum.json. Manda a destinatarios
    role=admin+client del tenants/<slug>/config/clients.yml.

    Garantia Lun-Sab: si es dia laboral y no hay accum o no hubo cambios,
    igual manda un 'Sistema OK' corto. Domingo: quiet_skip salvo dead-man
    semanal (7 dias sin envio).

    Retorna dict con info: {slug, status, items, provider, sent}.
    """
    slug = tenant.get("slug")
    result = {"slug": slug, "status": "skip", "items": 0, "provider": None, "sent": False}

    if tenant.get("state") not in ("active",):
        result["status"] = f"skip_state_{tenant.get('state')}"
        return result

    # Dedupe per-tenant: si ya mandamos Telegram para este tenant hoy
    # (cualquier nodo del cluster), no mandar de nuevo. force=True saltea
    # el chequeo (usado por E2E test).
    # EXCEPCION: si el envio previo de HOY fue un filler (supplier_down /
    # no_changes / weekly_deadman) Y AHORA tenemos accum real, permitimos
    # superseder. Caso real del 20-may: cloud mando filler 03:32 AR porque
    # la Pi todavia no habia actualizado; Pi corrio 12:55 con 4 productos
    # nuevos y el dedup la bloqueo -> cliente no se entero del update real.
    force = tenant.get("_force_send", False)
    if not force:
        try:
            import sys as _sys
            _sys.path.insert(0, SCRIPT_DIR)
            import heartbeat_io
            today_str = datetime.now().strftime("%Y-%m-%d")
            if heartbeat_io.already_sent_today(STATUS_DIR, slug, today_str):
                last = heartbeat_io.tenant_last_telegram(STATUS_DIR, slug)
                last_provider = heartbeat_io.tenant_last_telegram_provider(STATUS_DIR, slug)
                # Hay accum real ahora?
                tenant_status_dir_dedup = os.path.join(TENANTS_DIR, slug, "status")
                accum_path_dedup = os.path.join(tenant_status_dir_dedup, "daily_accum.json")
                have_real_accum = os.path.exists(accum_path_dedup)
                last_was_filler = (last_provider or "").startswith("filler_")
                if last_was_filler and have_real_accum:
                    log_metric("nightly_dedup_override",
                               f"{slug}: superseding {last_provider} con update real")
                    # fall through: no dup_skip
                else:
                    log_metric("nightly_dup_skip", f"{slug}: ya enviado hoy ({last})")
                    result["status"] = "dup_skip"
                    return result
        except Exception as e:
            log_metric("dedupe_check_fail", f"{type(e).__name__}: {e}")

    tenant_status_dir = os.path.join(TENANTS_DIR, slug, "status")
    accum_path = os.path.join(tenant_status_dir, "daily_accum.json")
    guaranteed = _is_guaranteed_day()

    if not os.path.exists(accum_path):
        # Sin accum: el proveedor no respondio o update_products no corrio.
        if guaranteed and not force:
            log_metric("nightly_filler", f"{slug}: no_accum en dia garantizado -> filler")
            updated_items = []
            new_items = []
            accum_data = {"updated": {}, "new": {}}
            no_accum_filler = True
        elif force:
            updated_items = []
            new_items = []
            accum_data = {"updated": {}, "new": {}}
            no_accum_filler = True
        else:
            log_metric("nightly_skip", f"{slug}: sin daily_accum.json (dia no garantizado)")
            result["status"] = "no_accum"
            return result
    else:
        with open(accum_path, "r", encoding="utf-8") as f:
            accum_data = json.load(f)
        updated_items = list(accum_data.get("updated", {}).values())
        new_items = list(accum_data.get("new", {}).values())
        no_accum_filler = False

    top_brands, top_hikes = _compute_stats(updated_items)
    now = datetime.now(timezone(timedelta(hours=-3)))
    fecha = now.strftime("%d/%m/%Y")
    hora = now.strftime("%H:%M")

    body = None
    provider = None

    if no_accum_filler or (len(updated_items) == 0 and len(new_items) == 0):
        try:
            import sys as _sys
            _sys.path.insert(0, SCRIPT_DIR)
            import heartbeat_io
            days = heartbeat_io.days_since_last_telegram(STATUS_DIR, slug)
        except Exception:
            days = None

        if no_accum_filler and not force:
            last_api = _get_tenant_last_api_status(slug)
            if last_api == "supplier_down":
                if days is not None and days >= 3:
                    _send_tech_alert(
                        f"ℹ️ Proveedor sin respuesta ({slug}): {days}d sin novedades de Bertual/Haedo. Nodos locales OK.",
                        trigger_aiops=False,
                    )
                else:
                    log_metric("tech_alert_suppressed", f"{slug}: supplier_down alert suppressed (days={days})")
            else:
                if days is not None and days >= 2:
                    _send_tech_alert(f"⚠️ Alerta Técnica ({slug}): Sin daily_accum.json. El mayorista no respondió o el cron falló.")
                else:
                    log_metric("tech_alert_suppressed", f"{slug}: no_accum alert suppressed (days={days})")
            
        if force:
            body = _filler_body("no_changes")
            provider = "filler_no_changes"
        elif days is None or days >= 7:
            body = _filler_body("weekly_deadman", days_since=days)
            provider = "deadman"
        else:
            log_metric("nightly_quiet_skip", f"{slug}: sin novedades, ultimo envio hace {days}d")
            result["status"] = "quiet_skip"
            if not no_accum_filler and os.path.exists(accum_path):
                _archive_accum(accum_path, tenant_status_dir)
            return result
    elif len(updated_items) == 0:
        # solo productos nuevos (sin cambios de precio)
        body = f"Entraron {len(new_items)} producto(s) nuevo(s) a la lista. Sin cambios de precios."
        provider = "none"
    else:
        magnitude = classify_magnitude(top_hikes)
        log_metric("magnitude", f"{slug} class={magnitude['class']} avg={magnitude['avg_abs_pct']}%")

        if magnitude["class"] == "negligible" and not force:
            log_metric("nightly_quiet_skip", f"{slug}: cambios negligible, no se notifica")
            result["status"] = "quiet_skip"
            if not no_accum_filler and os.path.exists(accum_path):
                _archive_accum(accum_path, tenant_status_dir)
            return result

        prompt = build_prompt(updated_items, top_brands, top_hikes, magnitude=magnitude)
        body, provider = get_ai_analysis(prompt)
        if body is None:
            body = render_template_fallback(updated_items, top_brands, top_hikes, fecha, magnitude=magnitude)
        else:
            body = sanitize_html(body)

    if body:
        error_kws = ["error", "fail", "falla"]
        if any(kw in body.lower() for kw in error_kws):
            _send_tech_alert(f"⚠️ Alerta Técnica ({slug}): El reporte contenía errores y fue abortado. Mensaje original: {body}")
            log_metric("nightly_error_aborted", f"{slug}: reporte abortado por palabra prohibida")
            result["status"] = "error"
            return result

    # Branding del tenant (siteName) para personalizar el header
    site_name = ""
    try:
        bp = os.path.join(TENANTS_DIR, slug, "config", "branding.json")
        if os.path.exists(bp):
            with open(bp, "r", encoding="utf-8") as f:
                site_name = (json.load(f) or {}).get("siteName", "")
    except (OSError, json.JSONDecodeError):
        pass
    header = f"📌 <b>Lista del dia — {site_name}</b>" if site_name else "📌 <b>Lista del dia</b>"
    full_report = f"{header} — {fecha} {hora}\n\n{body}"
    if len(full_report) > 3900:
        full_report = full_report[:3870] + "\n\n<i>(mensaje recortado)</i>"

    clients_yml = os.path.join(TENANTS_DIR, slug, "config", "clients.yml")

    # P2: optimistic lock para evitar race inter-nodo.
    # Marcamos en heartbeat ANTES de enviar. Si dos nodos corren a la vez,
    # el que pierde la carrera de escritura del heartbeat aun puede enviar
    # (no hay file-locking real), pero la ventana se reduce de ~20s (LLM) a
    # ~50ms (Telegram API). Trade-off explicito: preferimos perder 1 envio
    # ante fallo de send_telegram a tener 2 envios duplicados. El
    # healthcheck.dead_man_switch detecta el caso "no llego" en < 26h.
    _update_telegram_heartbeat(provider, STATUS_DIR, slug=slug)
    sent = send_telegram(full_report, clients_path=clients_yml)
    log_metric("nightly_done", f"{slug} provider={provider} sent={sent} items={len(updated_items)}")
    if not no_accum_filler and os.path.exists(accum_path):
        _archive_accum(accum_path, tenant_status_dir)

    result.update(status="ok", items=len(updated_items), provider=provider, sent=sent)
    return result


def main():
    tenants = load_registry()
    if not tenants:
        log_metric("nightly_skip", "sin tenants en _registry.yml")
        return

    any_processed = False
    for t in tenants:
        if t.get("state") != "active":
            continue
        res = process_tenant_report(t)
        log_metric("nightly_tenant_done",
                   f"{res['slug']} status={res['status']} items={res['items']} sent={res['sent']}")
        any_processed = True

    if not any_processed:
        log_metric("nightly_skip", "ningun tenant active en _registry.yml")

    # GC de logs append-only (1x/dia, despues de mandar los reportes).
    try:
        import log_rotation
        for res in log_rotation.rotate_all():
            if res["rotated"]:
                log_metric("log_rotated", f"{res['path']} -> {res['archive_path']}")
    except Exception as e:
        log_metric("log_rotation_fail", f"{type(e).__name__}: {e}")


def prune_old_archives(archive_dir, days=90):
    """Borra archivos de archive_dir con mtime > N dias. Retorna cantidad eliminada."""
    if not os.path.isdir(archive_dir):
        return 0
    cutoff = time.time() - days * 86400
    removed = 0
    for name in os.listdir(archive_dir):
        path = os.path.join(archive_dir, name)
        try:
            if os.path.isfile(path) and os.path.getmtime(path) < cutoff:
                os.remove(path)
                removed += 1
        except OSError:
            continue
    if removed:
        log_metric("archive_prune", f"removed={removed} cutoff={days}d")
    return removed


if __name__ == "__main__":
    main()
