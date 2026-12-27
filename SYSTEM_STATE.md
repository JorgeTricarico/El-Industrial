# SYSTEM_STATE.md — Estado vivo del sistema

> **Para agentes (Claude/otros):** este archivo es la foto del sistema en este
> momento. Antes de meter mano, leelo. Cuando termines de trabajar, actualizá
> las secciones tocadas en la misma PR. No es opcional: si el código cambió y
> esto quedó obsoleto, la próxima sesión vuelve a chocar contra el mismo
> diagnóstico que vos ya hiciste.
>
> **No mezclar con:**
> - `CLAUDE.md` → contrato inmutable (reglas, convenciones).
> - `MASTER_PROMPT.md` → backlog priorizado de mejoras.
> - `MEMORY.md` (auto-memory, fuera del repo) → contexto cross-sesión del agente.
>
> Acá va lo que cambia: nodos vivos, gaps abiertos, último deploy verificado.

---

## Última actualización

- **Fecha:** 2026-12-27
- **Agente:** Antigravity (auto-mantenimiento diario)
- **Commit head al cierre:** (este commit)
- **Tests:** 263 tests (verificado en Pi 5 / CI con `--cov=scripts --cov-fail-under=58`).
- **Producción:** verde — `raspberrypi5` corrió 26/12 10:00 AR (`api=ok`, `updates=0`, deploy Netlify OK) y pulsó `dup_skip` a las 20:00/22:00 AR; CI verde.

---

## Nodos del cluster (estado real, no aspiracional)

| hostname           | rol                | online    | last_run AR        | last_telegram_iso       | notas |
|--------------------|--------------------|-----------|--------------------|-------------------------|-------|
| raspberrypi5       | primary            | ✅ vía TS | 2026-12-26 22:00  | 2026-12-24 (gemini)     | Nodo primario oficial (64-bit aarch64). Cron `0 10,20,22 * * 1-6`. Fetchea Bertual, deploya Netlify y pushea git. |
| iQual-Mint         | backup             | ✅ vía TS | 2026-11-11 00:50  | —                       | Nodo backup secundario always-on (cron 20:30 AR). Clón limpio en SSD, .env sincronizado, pulso probado. |
| DESKTOP-MI43BOU    | backup             | ✅ WSL    | 2026-11-10 23:00  | —                       | WSL en HP EliteBook (i7elite). Cron `0 21 * * 1-6`. Activo y probado (dup_skip OK). |
| raspberrypi        | retired            | ✅ vía TS | 2026-10-02 20:00  | —                       | Retirado formalmente en oct-2026 (hardware 32-bit 1GB RAM). Crons comentados. |
| rv420              | backup             | ✅ vía TS | nunca             | —                       | `pending_onboard`. Sin repo clonado todavía (notebook de dibujos/familia). |
| github-actions     | cloud_last_resort  | ✅        | 2026-11-03 06:10  | —                       | Solo filler. Normalizado en `node_pulse.py` para evitar hostnames efímeros huérfanos. |

**Cómo refrescar esta tabla:** `cat status/heartbeat.json | jq '.nodes'` + `tailscale status`.

---

## Salud del pipeline E2E (POV cliente)

Última verificación end-to-end producto → cliente: **2026-05-20 13:00 AR**.

- `tenants/el-industrial/data/lista_precio_26-05-20_json_compres.gz` → existe local + en Pi + en repo.
- `el-industrial.netlify.app/latest-json-filename.txt` → `data/lista_precio_26-05-20_json_compres.gz` ✅
- `el-industrial.netlify.app/latest-json-filename.json` → match ✅
- Post-deploy check Pi: ✅ (después del fix de `state=testing`)
- Telegram al admin con update real: ✅ enviado vía force-send 13:05 AR

**Cómo re-verificar:** ver "Antes de mergear" en `CLAUDE.md` punto 2 — `./scripts/post_deploy_check.py`.

---

## Gaps conocidos y workarounds

### G1 — Cloud no puede actualizar precios sin Tailscale

- **Síntoma:** si Pi + WSL caen, cloud manda filler pero no precios reales.
- **Por qué:** Bertual firewallea IPs de GH Actions (probado 2026-05-20: timeout 90s × 4 retries × 2 calls = 18min sin SYN-ACK).
- **Workaround actual:** Plan B en `cloud_update_resort.yml` falla rápido (30s/0 retries). Filler queda como mensaje al cliente.
- **Cierre del gap:** configurar 3 secrets de GH (`TS_OAUTH_CLIENT_ID`, `TS_OAUTH_SECRET`, `PI_SSH_KEY`) → Plan A activa SSH-Pi vía Tailscale. Pasos en MASTER_PROMPT.md / pendiente del user.

### G2 — Gemini API key expirada/rotada con frecuencia

- **Síntoma:** `llm_failed gemini: 400 API key expired`.
- **Workaround actual:** cadena LLM cae a SambaNova OK.
- **Cierre del gap:** rotar key en Google AI Studio + propagar (hay script demostrado el 2026-05-20 que sincroniza .env locales + Pi + GH secrets sin exponer la key).

### G3 — Cron de WSL solo dispara con Windows despierto

- **Síntoma:** ventanas de cron 00:00 UTC no disparan si la PC está dormida.
- **Workaround actual:** Pi cubre como primary. WSL es backup ocasional.
- **Cierre del gap:** o tarea programada de Windows que despierte WSL, o aceptarlo y depender de Pi + cloud-resort.

### G5 — Inconsistencia crontab Pi vs nodes.yml (menor)

- **Síntoma:** la entrada de las 10:00 AR en la Pi tiene weekday `1-6` (Lun-Sab), pero las de 20:00 y 22:00 corren todos los días (sin restricción). `nodes.yml` declara `1-6` para todas.
- **Workaround actual:** ninguno; las corridas de Domingo a 20:00/22:00 hacen `dup_skip` o filler-quiet si no hay accum, sin daño real.
- **Cierre del gap:** `ssh jorge@raspberrypi 'crontab -e'` y alinear las 3 entradas a `1-6`. Trivial pero requiere acción manual del user.

### G4 — `demo-electricidad` con supplier stub

- **Síntoma:** `tenants/demo-electricidad` queda con data vieja por diseño (sin supplier real).
- **Workaround actual:** `state: testing` → `post_deploy_check` y `healthcheck.detect_public_site_stale` skipean freshness (fix 2026-05-23).
- **Cierre del gap:** cuando consigamos cliente real para Electrónica Haedo, implementar el supplier de verdad y bumpear a `active`.

---

## Cambios recientes del sistema (changelog corto)

> Solo cambios que afectan operación. Detalles en git log.

- **2026-12-27** Fix precheck read-only + test dominical:
  * `scripts/maintenance_precheck.py`: cuando `HEAD` está detrás de `origin/main`, lee `origin/main:status/heartbeat.json` (y `metrics.jsonl` si aplica) en un directorio temporal sin tocar el working tree; elimina falsos positivos diarios de la automatización Orca.
  * `tests/test_healthcheck.py`: `test_deadman_alerta_si_cluster_caido_y_telegram_vencido` fija `_expected_stale_hours` a `THRESHOLD_HOURS` (26h) para no fallar los domingos/lunes temprano.
- **2026-12-25** Fix CI (`Tests Pipeline` y `E2E Post-Deploy`):
  * `tests/conftest.py`: fixture `_isolate_ci_env` elimina `GITHUB_ACTIONS` por defecto para evitar que los 6 tests de `test_node_pulse.py` y `test_heartbeat_io.py` fuercen `github-actions` en CI (fallaba desde 11/11).
  * `e2e_post_deploy.yml`: fijado `runs-on: ubuntu-24.04`, `@playwright/test@latest` (`1.66.1`), y pasos separados (`npm ci` + `npx playwright install chromium --with-deps`); fallaba en `Install deps` desde el 16/11 cuando `ubuntu-latest` rodó de versión.
- **2026-12-25** Auto-mantenimiento autónomo con Antigravity (Orca Automations):
  * `scripts/maintenance_precheck.py`: precheck read-only (workflows críticos GH Actions, `healthcheck.diagnose()`, sitio Netlify); exit 0 despierta agente, exit 1 saltea (0 tokens).
  * `scripts/posthog_summary.py`: resumen semanal/bajo demanda vía HogQL (visitas, dispositivos recurrentes, top búsquedas, sin resultados, features y `ref_source`). Lee `POSTHOG_PERSONAL_API_KEY` de `.env` local (gitignored).
  * 2 Orca Automations creadas (`provider=antigravity`, `workspaceMode=existing`, `timezone=America/Argentina/Buenos_Aires`):
    - **Diaria 09:30 AR** (`2589253c-626e-47c6-8107-cf0576faea97`, con `--precheck "python scripts/maintenance_precheck.py"`): solo se ejecuta si hay un fallo real.
    - **Semanal Lunes 10:00 AR** (`6f3a5bd3-3ac3-46d7-ac9e-8a53a2bd1d80`): salud integral + resumen de métricas PostHog al admin Telegram.
  * Complementa `scripts/auto_fix.py` (break-glass ≥72h sin update), ya activo en crontab de WSL (`0 13,20 * * *`).
- **2026-12-25** Analytics frontend (PostHog Cloud, multi-tenant, opt-in vía `config/branding.json`) + eliminación integral de falsas alertas/spam en Telegram:
  * Nuevo módulo `js/modules/analytics.js` (no bloqueante, ignora `navigator.webdriver`, `localhost` y `?notrack=1`; eventos `catalog_loaded`, `product_search`, `currency_toggle`, `price_tooltip_view`, `theme_toggle`, `catalog_scroll_depth`, `text_copied`, `frontend_error`). Sin key en `branding.json` opera como no-op seguro.
  * `e2e_post_deploy.yml`: Node 20 → 22, `npm ci || npm install`, y alerta Telegram atada estrictamente a `steps.e2e.outcome == 'failure'` (antes un fallo de `Install deps` enviaba 2 alertas falsas/día).
  * `failover.yml` y `fallback_sync.yml`: verifican commit real del día (`Actualizacion automatica ... [run:YY-MM-DD]`) y pulso de nodos locales `<26h` antes de alertar offline; eliminado `notify_pi_offline.py` duplicado en `fallback_sync.yml`.
  * `run_daily.sh`, `healthcheck.py`, `nightly_report.py`: `supplier_down` (exit 3) ya no dispara `aiops_remediate.py` ni marca nodo roto; solo escala en `healthcheck.py` tras `>=4` corridas seguidas y `>=24h`, y en `nightly_report.py` tras `>=3` días con throttle 12h y `trigger_aiops=False`. Eliminado tech-alert en días `negligible`.
  * `heartbeat_io.py`, `update_products.py`, `system_audit.py`, `infra/nodes.yml`: normalización e ignorado de runners efímeros `runnervm*`/`fv-az*`; `demo-electricidad` (`state=testing`) omitido en `check_tenants_deploys`; backups marcados `optional: true` (`DESKTOP-MI43BOU`, `iQual-Mint`) silenciosos mientras el `primary` esté sano; `system_audit.main()` no envía Telegram cuando `total == 0`.
  * `post_deploy_check.py`: freshness check weekend-aware con gracia de +20h (igual que `healthcheck.py`).
- **2026-11-11** `868beaf` Eliminación integral de falsos positivos y hardening de alertas:
  * Dead-man switch (`healthcheck.py`): alineado con la política de `quiet_skip` de `nightly_report` (hasta 7 días sin Telegram si no hay cambios de precio y los nodos corren a diario; solo escala de inmediato si el cluster entero está caído).
  * Rate-limiting en `post_deploy_check.py`: integrado con `alert_throttle` (ventana 30m) para evitar alertas duplicadas repetitivas.
  * Anti-alucinación en diagnóstico SRE (`ai_diagnose.py`): prompt refinado con reglas estrictas para no confundir caídas de proveedor con latencias o 404/ConnectionError de Netlify Edge.
  * Optimización de suite de pruebas: tests de post-deploy acelerados 100x (de 45s a 0.4s). Suite completa 96/96 verde.
- **2026-11-11** `f05aba4` / `7af5f22` Onboarding y saneamiento de nodo `iQual-Mint` como backup secundario activo (cron 20:30 AR).
- **2026-07-01** Nodo nuevo `raspberrypi5` (backup, 20:15 AR) onboardeado vía Tailscale. Deploy key propia read-write (id 156106959, título "raspberrypi5-node"). `.env` copiado del primary. auto_fix (break-glass) desplegado en el WSL vía cron `0 13,20` (self-gated) — corre solo cuando la PC está prendida; agy no está en los Pi (aarch64). **Pendiente user**: `AUTO_FIX_ENABLED=1` en el `.env` del WSL para prenderlo (hoy queda no-op por gate).
- **2026-07-01** `healthcheck.diagnose()` falso positivo: alertaba por CUALQUIER nodo con `status != ok`, aunque fuera viejo. Un backup con `supplier_down` viejo (o que ahora dup_skipea, dejando `status` viejo porque dup_skip no corre update_products) alertaba perpetuamente. Fix: usar `last_outcome` (signal fresco) + solo si la corrida es RECIENTE (≤26h). Cubre el falso positivo real que llegó por Telegram el 01/07.
- **2026-07-01** CI `test_pipeline.yml`: ahora corre la **suite COMPLETA** (`pytest tests/`) con piso de coverage `--cov-fail-under=58`. Antes solo corría 2 archivos (`test_nightly_report` + `test_healthcheck`) → el resto de los tests nunca se ejercitaban en CI. `pytest-cov` sumado a requirements.
- **2026-07-01** `scripts/auto_fix.py` (break-glass, P15): auto-fix multi-agente para outage de ≥3 días sin update. Cadena `agy`: diagnóstico → fix → verificación adversarial → gate pytest (wrapper) → push. Clon aislado (agente no pushea a prod), opt-in `AUTO_FIX_ENABLED` (default OFF), cooldown 24h. **NO activado aún** — requiere `AUTO_FIX_ENABLED=1` en `.env` de la Pi. Depende de P14 (tests robustos).
- **2026-07-01** `healthcheck.diagnose()` (P13 parcial): escala si las últimas 3 corridas fallaron con `supplier_down` o `api_fail`. Antes solo miraba `api_fail` → un outage sostenido de `supplier_down` era invisible hasta el stale-check de 26h. Un `supplier_down` aislado sigue sin alertar (lo cubre el filler).
- **2026-07-01** Crontab de DESKTOP-MI43BOU: `0 0` → `0 21 * * 1-6` (drift de TZ: se computó para UTC y el reloj de WSL pasó a AR). Ahora corre después del run de las 20:00 de la Pi → `dup_skip`, sin ruido nocturno.
- **2026-07-01** `run_daily.sh` + `node_pulse.effective_role`: el rol operativo ahora se resuelve desde `infra/nodes.yml` (via `--resolve-role`), con override env y fallback legacy. Antes cualquier host que no dijera "mint" se auto-elegía `primary` — DESKTOP-MI43BOU (backup) se creía primary y pegaba a Bertual de madrugada. `supplier_down` (exit 3) ahora loguea `AVISO` en vez de `CRITICO` (era ruido sobre condición esperada/manejada).
- **2026-07-01** `run_daily.sh:53` bug latente: el `git pull ... | tee` enmascaraba el exit de git (el `if` veía el exit de `tee`=0). Un pull fallido seguía con código stale en vez de abortar (exit 2) — la protección anti-data-vieja del bug 19-may estaba rota. Fix: redirigir al log sin pipe. Test `test_pull_fail_aborts_with_exit_2` vuelve a verde.
- **2026-08-31** Diagnóstico `raspberrypi5`: el pull del 26/08 falló por `No space left on device`; el cron del nodo volvió a funcionar el 27–29. `run_daily.sh` y `run_frequent.sh` ahora verifican espacio antes del pull, y `run_frequent.sh` aborta ante cualquier pull fallido en lugar de ejecutar código stale. `healthcheck` reconoce `disk_low`.
- **2026-05-23** `healthcheck.detect_public_site_stale`: skip tenants testing + edad medida desde `file_date+20h` en vez de medianoche. Elimina falso positivo diario donde el runner de GH Actions (2-3h tarde) reportaba "deploy no llegando" aunque el deploy era reciente.
- **2026-05-21** Pi crontab: agregado `0 10 * * 1-6` (10:00 AR Lun-Sab). Cierra gap G5: cliente abre temprano y ve precios del día. Antes solo corría 20:00 + 22:00 AR.
- **2026-05-20** `3f85890` Plan B (Bertual desde runner) fail-fast 30s — probado que no funciona, IPs GH bloqueadas.
- **2026-05-20** `3c526c4` Dedup nightly_report permite update real supersede filler. Fix post_deploy_check testing-tenant. Cloud-resort checkout depth=0.
- **2026-05-20** `5e4da6c` Workflow nuevo `cloud_update_resort.yml`. Bertual API timeout/retries configurables. Tests retries + dedup discriminado.
- **2026-05-20** `a744862` Dedup discriminado: solo "Actualizacion automatica" cuenta. run_daily.sh aborta si pull falla. Cerebras model `qwen-3-235b-a22b-instruct-2507`.

---

## Cosas a NO romper (heurísticas frágiles)

- El dedup `[run:YY-MM-DD]` ahora requiere subject `^Actualizacion automatica`. Si renombrás el commit message del cron, **todos los nodos van a actualizar duplicado**.
- `run_daily.sh` aborta con exit 2 en pull fail. Si volvés a continuar-con-código-stale, vuelve el bug del 19-may.
- `post_deploy_check.py` salta freshness check si `state == "testing"`. Si cambiás el state machine, revisar.
- `nightly_report.process_tenant_report` permite supersede solo si `last_telegram_provider.startswith("filler_")`. Si renombrás los providers filler (ej. `filler_supplier_down` → `no_supplier`), el supersede deja de disparar.
- `run_daily.sh` pull principal (línea ~53) NO debe volver a usar `| tee`: enmascara el exit de git y rompe el abort en pull-fail (vuelve el bug de data vieja). Si necesitás ver el output en vivo, agregá `set -o pipefail` con cuidado (hay otros pipes con `grep` que saldrían 1 sin match).
- Los nodos requieren espacio libre suficiente para que Git pueda desempaquetar objetos. `GIT_PULL_MIN_FREE_KB` permite ajustar el umbral; no bajar el umbral sin revisar el tamaño del repo y la SD.
- Rol operativo del nodo lo decide `node_pulse.effective_role` desde `nodes.yml`. Si sumás un nodo y no lo registrás ahí, cae al fallback legacy (no-"mint" ⇒ primary) y podría pushear duplicado. Registralo en `nodes.yml`.
- `auto_fix.py` es un ARMA CARGADA (agente autónomo que pushea a prod si pytest pasa). Guardrails que NO se tocan: gate de pytest lo corre el WRAPPER (no el agente), clon con origin local (el agente no llega a GitHub), opt-in por `.env`, cooldown. Su seguridad depende de la fuerza de los tests (P14).
- CI (`test_pipeline.yml`) DEBE correr la suite completa con `--cov-fail-under`. Si alguien lo vuelve a acotar a 2 archivos, se pierde la red (los tests dejan de enforcearse en cada push, incluido el push del auto_fix). El piso de coverage solo debe SUBIR, nunca bajar.

---

## Cómo actualizar este archivo (instructivo para futuros agentes)

Al cerrar una sesión:

1. Actualizá la línea **"Última actualización"** (fecha + commit head + tests).
2. Si tocaste algún nodo, refrescá la tabla **Nodos**.
3. Si abriste un gap nuevo, agregalo a **Gaps** con: síntoma, causa, workaround, plan de cierre.
4. Si cerraste un gap, **eliminalo** (no dejar histórico — el git log ya lo tiene).
5. Agregá 1 línea al **changelog corto** con el SHA + cambio en lenguaje operacional (no "fix(x)", sino "qué cambió de cara al sistema").
6. Si tu cambio introdujo una invariante frágil, sumala a **Cosas a NO romper**.

Reglas:
- Máximo ~200 líneas. Si crece, comprimí gaps cerrados y changelog viejo.
- No documentar lo que el código documenta solo (esto NO reemplaza CLAUDE.md ni a los docstrings).
- Si una línea no es accionable o verificable, no va.
