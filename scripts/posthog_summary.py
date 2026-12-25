#!/usr/bin/env python3
"""Resumen de metricas de uso de El Industrial desde PostHog (read-only).

Consulta la API HogQL de PostHog para los ultimos N dias y reporta:
  - Resumen general (pageviews, dispositivos unicos, dias activos promedio).
  - Top 5 dispositivos recurrentes (distinct_id truncado a 8 chars).
  - Top 10 busquedas y top 5 busquedas sin resultados.
  - Uso de features/botones (currency_toggle, theme_toggle, etc.).
  - Origen de visitas (ref_source).

No carga .env al importarse (Regla #1 de CLAUDE.md): solo dentro de main().
Si falta POSTHOG_PERSONAL_API_KEY, imprime aviso y sale con codigo 0.
"""
import argparse
import json
import os
import sys

import requests

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
BASE_DIR = os.path.dirname(SCRIPT_DIR)
ENV_FILE = os.path.join(BASE_DIR, ".env")
DEFAULT_HOST = "https://us.posthog.com"
DEFAULT_PROJECT_ID = "845133"
FEATURE_EVENTS = (
    "currency_toggle",
    "theme_toggle",
    "price_tooltip_view",
    "text_copied",
    "catalog_scroll_depth",
    "frontend_error",
)


def _run_hogql(host, project_id, api_key, query, timeout=15):
    url = f"{host.rstrip('/')}/api/projects/{project_id}/query/"
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    res = requests.post(
        url,
        headers=headers,
        json={"query": {"kind": "HogQLQuery", "query": query}},
        timeout=timeout,
    )
    if not res.ok:
        raise RuntimeError(f"PostHog HTTP {res.status_code}: {res.text[:200]}")
    return (res.json() or {}).get("results") or []


def fetch_summary(host, project_id, api_key, days=7):
    d = max(1, int(days))
    summary = {
        "days": d,
        "pageviews": 0,
        "unique_devices": 0,
        "avg_active_days": 0.0,
        "top_devices": [],
        "top_searches": [],
        "zero_result_searches": [],
        "feature_events": {ev: 0 for ev in FEATURE_EVENTS},
        "ref_sources": [],
    }

    overview_rows = _run_hogql(
        host,
        project_id,
        api_key,
        f"""
        SELECT
            count() AS pv,
            count(DISTINCT distinct_id) AS devices
        FROM events
        WHERE event = '$pageview'
          AND timestamp >= now() - INTERVAL {d} DAY
        """,
    )
    if overview_rows:
        summary["pageviews"] = int(overview_rows[0][0] or 0)
        summary["unique_devices"] = int(overview_rows[0][1] or 0)

    active_rows = _run_hogql(
        host,
        project_id,
        api_key,
        f"""
        SELECT avg(active_days)
        FROM (
            SELECT distinct_id, count(DISTINCT toDate(timestamp)) AS active_days
            FROM events
            WHERE event = '$pageview'
              AND timestamp >= now() - INTERVAL {d} DAY
            GROUP BY distinct_id
        )
        """,
    )
    if active_rows and active_rows[0][0] is not None:
        summary["avg_active_days"] = round(float(active_rows[0][0]), 2)

    device_rows = _run_hogql(
        host,
        project_id,
        api_key,
        f"""
        SELECT
            substring(distinct_id, 1, 8) AS dev,
            count() AS visits,
            count(DISTINCT toDate(timestamp)) AS days_active
        FROM events
        WHERE event = '$pageview'
          AND timestamp >= now() - INTERVAL {d} DAY
        GROUP BY distinct_id
        ORDER BY visits DESC
        LIMIT 5
        """,
    )
    summary["top_devices"] = [
        {"device": str(r[0]), "visits": int(r[1] or 0), "days_active": int(r[2] or 0)}
        for r in device_rows
    ]

    search_rows = _run_hogql(
        host,
        project_id,
        api_key,
        f"""
        SELECT
            coalesce(toString(properties.query), '') AS q,
            count() AS cnt
        FROM events
        WHERE event = 'product_search'
          AND timestamp >= now() - INTERVAL {d} DAY
          AND q != ''
        GROUP BY q
        ORDER BY cnt DESC
        LIMIT 10
        """,
    )
    summary["top_searches"] = [
        {"query": str(r[0]), "count": int(r[1] or 0)} for r in search_rows
    ]

    zero_rows = _run_hogql(
        host,
        project_id,
        api_key,
        f"""
        SELECT
            coalesce(toString(properties.query), '') AS q,
            count() AS cnt
        FROM events
        WHERE event = 'product_search'
          AND timestamp >= now() - INTERVAL {d} DAY
          AND properties.zero_results = true
          AND q != ''
        GROUP BY q
        ORDER BY cnt DESC
        LIMIT 5
        """,
    )
    summary["zero_result_searches"] = [
        {"query": str(r[0]), "count": int(r[1] or 0)} for r in zero_rows
    ]

    events_in = ", ".join(f"'{ev}'" for ev in FEATURE_EVENTS)
    feat_rows = _run_hogql(
        host,
        project_id,
        api_key,
        f"""
        SELECT event, count() AS cnt
        FROM events
        WHERE event IN ({events_in})
          AND timestamp >= now() - INTERVAL {d} DAY
        GROUP BY event
        ORDER BY cnt DESC
        """,
    )
    for r in feat_rows:
        summary["feature_events"][str(r[0])] = int(r[1] or 0)

    ref_rows = _run_hogql(
        host,
        project_id,
        api_key,
        f"""
        SELECT
            coalesce(toString(properties.ref_source), 'direct') AS src,
            count() AS cnt
        FROM events
        WHERE event = 'catalog_loaded'
          AND timestamp >= now() - INTERVAL {d} DAY
        GROUP BY src
        ORDER BY cnt DESC
        LIMIT 10
        """,
    )
    summary["ref_sources"] = [
        {"source": str(r[0]), "count": int(r[1] or 0)} for r in ref_rows
    ]

    return summary


def format_text(summary):
    lines = [
        f"PostHog — Resumen ultimos {summary['days']} dia(s)",
        f"Visitas ($pageview): {summary['pageviews']}",
        f"Dispositivos unicos: {summary['unique_devices']}",
        f"Dias activos promedio por dispositivo: {summary['avg_active_days']}",
        "",
        "Top dispositivos recurrentes:",
    ]
    if summary["top_devices"]:
        for dev in summary["top_devices"]:
            lines.append(f"  - {dev['device']}*: {dev['visits']} visita(s) en {dev['days_active']} dia(s)")
    else:
        lines.append("  - Sin datos aun")

    lines.append("")
    lines.append("Top busquedas:")
    if summary["top_searches"]:
        for item in summary["top_searches"]:
            lines.append(f"  - '{item['query']}': {item['count']}")
    else:
        lines.append("  - Sin datos aun")

    lines.append("")
    lines.append("Busquedas sin resultados:")
    if summary["zero_result_searches"]:
        for item in summary["zero_result_searches"]:
            lines.append(f"  - '{item['query']}': {item['count']}")
    else:
        lines.append("  - Ninguna")

    lines.append("")
    lines.append("Uso de features / botones:")
    for ev, cnt in summary["feature_events"].items():
        lines.append(f"  - {ev}: {cnt}")

    lines.append("")
    lines.append("Origen de visitas (ref_source):")
    if summary["ref_sources"]:
        for item in summary["ref_sources"]:
            lines.append(f"  - {item['source']}: {item['count']}")
    else:
        lines.append("  - Sin datos aun")

    return "\n".join(lines)


def main(argv=None):
    try:
        from dotenv import load_dotenv
        load_dotenv(ENV_FILE, override=False)
    except Exception:
        pass

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--days", type=int, default=7, help="Ventana de dias a consultar (default 7)")
    parser.add_argument("--json", action="store_true", help="Imprimir salida en JSON")
    args = parser.parse_args(argv)

    api_key = (os.getenv("POSTHOG_PERSONAL_API_KEY") or "").strip()
    if not api_key:
        msg = "POSTHOG_PERSONAL_API_KEY no configurada; omitiendo resumen de PostHog."
        if args.json:
            print(json.dumps({"ok": False, "reason": "missing_api_key", "message": msg}, ensure_ascii=False))
        else:
            print(msg)
        return 0

    host = (os.getenv("POSTHOG_API_HOST") or DEFAULT_HOST).strip()
    project_id = (os.getenv("POSTHOG_PROJECT_ID") or DEFAULT_PROJECT_ID).strip()

    try:
        summary = fetch_summary(host, project_id, api_key, days=args.days)
    except Exception as e:
        msg = f"No se pudo consultar PostHog: {type(e).__name__}: {e}"
        if args.json:
            print(json.dumps({"ok": False, "reason": "query_error", "message": msg}, ensure_ascii=False))
        else:
            print(msg, file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps({"ok": True, **summary}, ensure_ascii=False, indent=2))
    else:
        print(format_text(summary))
    return 0


if __name__ == "__main__":
    sys.exit(main())
