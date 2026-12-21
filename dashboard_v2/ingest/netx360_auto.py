"""
netx360_auto.py
================
Layer 1 (ingest) del dashboard_v2.

Automation Playwright + OTP desde Gmail IMAP:
1. Lee credenciales del Windows Credential Manager (keyring)
2. Login NetX360+ con user+pass autofillados
3. Detecta el paso OTP -> lee ultimo email de Pershing en Gmail
4. Extrae codigo (regex "One-Time Passcode: NNNNNN")
5. Ingresa OTP en el form y submit
6. Descarga los 4 XLSX:
   - Positions
   - Transactions (last 30 days para daily, o last 2 years para bootstrap)
   - Unrealized Gain/Loss
   - Realized Gain/Loss
7. Guarda snapshots inmutables en data/raw/YYYY-MM-DD/netx360/
8. En caso de error, escribe alerta en data/_alerts/

Uso:
    # Automation daily normal
    python dashboard_v2/ingest/netx360_auto.py

    # Bootstrap (primera vez, con 2 anios de history)
    python dashboard_v2/ingest/netx360_auto.py --bootstrap
"""
import argparse
import email
import imaplib
import json
import os
import re
import sys
import time
from datetime import date, datetime, timedelta
from email.header import decode_header
from pathlib import Path

try:
    import keyring
except ImportError:
    # keyring solo requerido en local (Windows Credential Manager).
    # En CI (GitHub Actions) usamos env vars — keyring innecesario.
    keyring = None
from playwright.sync_api import sync_playwright

# ==========================================================================
#  REGLA NUMERO UNO -- SOLO LA CUENTA DEL FONDO. NUNCA CLIENTES.
#  Este robot entra a NetX360 unicamente a bajar los activos de la cuenta de
#  BIG. No abre, no descarga, no captura y no imprime nada de ninguna otra
#  cuenta. La regla completa y la unica lista de cuentas permitidas viven en
#  dashboard_v2/regla_cuenta.py. Antes de tocar este archivo, leela.
# ==========================================================================
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from dashboard_v2.regla_cuenta import (  # noqa: E402
    CUENTA_FONDO, CuentaNoPermitida, exigir_cuenta_permitida, verificar_xlsx,
)

# Se pone en True recien cuando select_account() verifico que la cuenta activa
# es la del fondo. Mientras sea False no se captura NADA de la pantalla: entre
# el login y ese momento NetX360 muestra la cuenta por defecto del usuario y la
# lista de cuentas, que son de clientes.
_CUENTA_FONDO_ACTIVA = False

# Capturas que versiones anteriores guardaban en pantallas con cuentas ajenas.
# No tienen que existir: se borran al arrancar.
_CAPTURAS_PROHIBIDAS = [
    "account_list_debug.png", "account_list_debug.html", "account_click_failed.png",
    "mega_menu_debug.png", "duplicate_page.png", "duplicate_page_debug.html",
    "post_otp_page.png", "post_otp_page_debug.html",
]


def captura_segura(page, destino: Path, html: bool = True, png: bool = True) -> bool:
    """Unica forma permitida de guardar screenshot/HTML despues del login.

    Solo captura si (a) ya se verifico que la cuenta activa es la del fondo,
    (b) no estamos en la lista de cuentas y (c) la pantalla no tiene links a
    otras cuentas. Si no, no guarda nada y lo dice. `destino` va sin extension.
    """
    motivo = None
    try:
        if not _CUENTA_FONDO_ACTIVA:
            motivo = "todavia no esta activa la cuenta del fondo"
        elif "allaccounts" in (page.url or "").lower():
            motivo = "es la lista de cuentas"
        else:
            cuerpo = page.evaluate("() => document.body.innerText || ''")
            links = page.evaluate(
                "() => Array.from(document.querySelectorAll('span.text-link'))"
                ".map(e => (e.textContent || '').trim())")
            if CUENTA_FONDO not in cuerpo:
                motivo = "la pantalla no muestra la cuenta del fondo"
            elif any(re.fullmatch(r"[A-Z0-9]{3}\d{6}", t) and t != CUENTA_FONDO for t in links):
                motivo = "la pantalla lista otras cuentas"
    except Exception as e:  # noqa: BLE001
        motivo = f"no se pudo verificar la pantalla ({type(e).__name__})"

    if motivo:
        print(f"  [REGLA 1] Captura '{Path(destino).name}' OMITIDA: {motivo}.")
        return False
    try:
        Path(destino).parent.mkdir(parents=True, exist_ok=True)
        if png:
            page.screenshot(path=str(destino) + ".png", full_page=True)
        if html:
            Path(str(destino) + ".html").write_text(page.content(), encoding="utf-8", errors="replace")
        return True
    except Exception as e:  # noqa: BLE001
        print(f"  (captura '{Path(destino).name}' fallo: {type(e).__name__})")
        return False


def purgar_capturas_prohibidas():
    for nombre in _CAPTURAS_PROHIBIDAS:
        f = SESSION_DIR / nombre
        try:
            if f.exists():
                f.unlink()
                print(f"  [REGLA 1] Borrada captura vieja: {nombre}")
        except Exception:
            pass


def _get_secret(env_var: str, keyring_service: str, keyring_key: str) -> str | None:
    """Fallback: env var (para GitHub Actions/CI) → Windows Credential Manager (local).
    Deja a Windows encriptar en local + permite CI con Secrets sin exponer nada."""
    v = os.environ.get(env_var)
    if v:
        return v
    if keyring is None:
        return None
    try:
        return keyring.get_password(keyring_service, keyring_key)
    except Exception:
        return None

# ============================================================
# CONFIG
# ============================================================
# Dinámico — dashboard_v2/ingest/netx360_auto.py → parents[2] = repo root
ROOT = Path(__file__).resolve().parents[2]
RAW_DIR = ROOT / "data" / "raw"
ALERTS_DIR = ROOT / "data" / "_alerts"
ALERTS_DIR.mkdir(parents=True, exist_ok=True)

# Session storage (cookies + Chrome profile)
SESSION_DIR = ROOT / "data" / "netx360_session"
SESSION_DIR.mkdir(parents=True, exist_ok=True)

START_URL = "https://www2.netx360.com/plus/my-practice/details/activity-transactions-account"

# Selectores de campos (validados por test manual)
LOGIN_SELECTORS_USER = [
    'input[name="user"]', 'input[name="userid"]', 'input[name="username"]',
    'input[id="user"]', 'input[id="userid"]', 'input[id="username"]',
    'input[type="text"]', 'input[autocomplete="username"]',
]
LOGIN_SELECTORS_PASS = [
    'input[name="password"]', 'input[id="password"]',
    'input[type="password"]', 'input[autocomplete="current-password"]',
]
LOGIN_SELECTORS_BUTTON = [
    'button[type="submit"]', 'input[type="submit"]',
    'button:has-text("Login")', 'button:has-text("Log In")',
    'button:has-text("Sign In")', 'button:has-text("Sign in")',
    'a:has-text("Login")', 'a:has-text("Sign In")',
    'button:has-text("Continue")', 'button:has-text("Submit")',
    'button:has-text("Enter")',
    '[role="button"]:has-text("Login")',
    '[role="button"]:has-text("Sign in")',
    'button.login', '.login-button', '#loginButton', '#login-button',
    'input[value="Login" i]', 'input[value="Sign In" i]',
    'button[name="submit"]', 'button[name="login"]',
]
OTP_SELECTORS = [
    'input[name="otp"]', 'input[name="code"]', 'input[name="passcode"]',
    'input[id="otp"]', 'input[id="passcode"]', 'input[maxlength="6"]',
]

# Selectores del flow "Use another authentication method"
OTP_CHANGE_METHOD_SELECTORS = [
    'a:has-text("Use another authentication method")',
    'button:has-text("Use another authentication method")',
    'span:has-text("Use another authentication method")',
    'div:has-text("Use another authentication method")',
    'text="Use another authentication method"',
    '[role="link"]:has-text("Use another")',
    'a:has-text("Use another")',
    'button:has-text("Use another")',
    ':text("Use another authentication method")',
]
OTP_METHOD_DROPDOWN = ['select', '[role="combobox"]', 'input[role="combobox"]']
OTP_LUCAS_OPTION_TEXT = "Lucas by Email"
OTP_SEND_BUTTON = [
    'button:has-text("Send OTP")',
    'button:has-text("Send")',
    '[role="button"]:has-text("Send OTP")',
]

# Gmail
GMAIL_SEARCH_FROM = "netexchangeproducts@pershing.com"
OTP_REGEX = re.compile(r"One-Time Passcode:\s*(\d{6})", re.IGNORECASE)


# ============================================================
# ALERTS
# ============================================================
def write_alert(alert_type: str, detail: str, action: str = "Revisar netx360_auto.py"):
    """Escribe alerta en data/_alerts/ para que la skill la lea al inicio."""
    today = date.today().isoformat()
    alert = {
        "type": alert_type,
        "date": today,
        "timestamp": datetime.now().isoformat(),
        "detail": detail,
        "accion": action,
        "source": "netx360_auto",
    }
    fp = ALERTS_DIR / f"netx360_{alert_type}_{today}.json"
    fp.write_text(json.dumps(alert, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"  [ALERT] {alert_type}: {detail}")


# ============================================================
# GMAIL OTP READER
# ============================================================
def read_otp_from_gmail(max_wait_seconds: int = 60, min_timestamp: datetime = None) -> str | None:
    """Conecta a Gmail IMAP, busca ultimo email de Pershing enviado despues de
    min_timestamp (default: 3 min atras). Retry con espera."""
    email_addr = _get_secret("GMAIL_USER", "big-gmail-otp", "email")
    apppass = _get_secret("GMAIL_APP_PASSWORD", "big-gmail-otp", "apppass")
    if not email_addr or not apppass:
        write_alert("gmail_credentials_missing",
                    "Faltan credenciales Gmail: env GMAIL_USER+GMAIL_APP_PASSWORD o keyring big-gmail-otp")
        return None

    # Si no se paso min_timestamp, usar 3 minutos atras
    if min_timestamp is None:
        from datetime import timezone
        min_timestamp = datetime.now(timezone.utc) - timedelta(minutes=3)

    print(f"  Conectando a Gmail IMAP ({email_addr})...")
    print(f"  Solo aceptando OTPs enviados despues de: {min_timestamp.isoformat()}")

    deadline = time.time() + max_wait_seconds
    last_otp = None
    last_ts = None

    while time.time() < deadline:
        try:
            m = imaplib.IMAP4_SSL("imap.gmail.com", 993)
            m.login(email_addr, apppass)
            m.select("INBOX")

            # Buscar ultimos emails del sender
            typ, ids = m.search(None, "FROM", f'"{GMAIL_SEARCH_FROM}"')
            ids_list = ids[0].split()
            # Recent emails (last 10)
            recent_ids = ids_list[-10:]

            for eid in reversed(recent_ids):  # mas nuevo primero
                typ, msg_data = m.fetch(eid, "(RFC822)")
                msg = email.message_from_bytes(msg_data[0][1])

                # Fecha del email
                date_str = msg.get("Date")
                if not date_str:
                    continue
                try:
                    from email.utils import parsedate_to_datetime
                    msg_dt = parsedate_to_datetime(date_str)
                except Exception:
                    continue

                # Skip si es mas viejo que min_timestamp (evita OTPs viejos ya usados)
                if msg_dt < min_timestamp:
                    continue

                # Extraer cuerpo: probar text/plain primero, despues text/html
                body = ""
                body_html = ""
                if msg.is_multipart():
                    for part in msg.walk():
                        ct = part.get_content_type()
                        if ct == "text/plain" and not body:
                            body = part.get_payload(decode=True).decode("utf-8", errors="ignore")
                        elif ct == "text/html" and not body_html:
                            body_html = part.get_payload(decode=True).decode("utf-8", errors="ignore")
                else:
                    payload = msg.get_payload(decode=True) or b""
                    body = payload.decode("utf-8", errors="ignore")

                # Si no hay text/plain, usar el HTML (regex de "One-Time Passcode: NNNNNN")
                combined_body = body + "\n" + body_html

                # Tambien buscar en el subject
                subject = ""
                if msg.get("Subject"):
                    decoded = decode_header(msg["Subject"])
                    subject = "".join(
                        (d.decode(c or "utf-8") if isinstance(d, bytes) else d)
                        for d, c in decoded
                    )

                combined = subject + "\n" + combined_body
                match = OTP_REGEX.search(combined)
                if match:
                    otp = match.group(1)
                    if not last_ts or msg_dt > last_ts:
                        last_otp = otp
                        last_ts = msg_dt

            m.logout()

            if last_otp:
                print(f"  [OK] OTP encontrado: {last_otp} (email de {last_ts})")
                return last_otp

            # No hay OTP fresh, esperar 3s y reintentar
            print(f"  ... esperando OTP (max {int(deadline - time.time())}s)")
            time.sleep(3)
        except Exception as e:
            print(f"  [ERR IMAP] {e}")
            time.sleep(3)

    write_alert("otp_timeout", f"No se encontro OTP fresh en {max_wait_seconds}s")
    return None


# ============================================================
# PLAYWRIGHT LOGIN
# ============================================================
def fill_and_verify(page, selectors, value, label: str, timeout=3000):
    """Fill un input, verifica que el value quedo. Si esta corrupto (autocomplete),
    hace clear explicito con Ctrl+A + Delete y retype."""
    for sel in selectors:
        try:
            el = page.locator(sel).first
            if not el.is_visible(timeout=timeout):
                continue
            # Fill inicial (.fill hace clear + type)
            el.fill(value)
            time.sleep(0.3)
            # Verificar que quedo
            try:
                actual = el.input_value()
            except Exception:
                actual = None
            if actual == value:
                return sel
            # No matcheo — retry con clear explicito
            print(f"    [WARN] {label} quedo mal (esperado len={len(value)}, actual={actual!r}). Retry...")
            el.click()
            page.keyboard.press("Control+A")
            page.keyboard.press("Delete")
            time.sleep(0.3)
            el.type(value, delay=50)
            time.sleep(0.3)
            try:
                actual2 = el.input_value()
            except Exception:
                actual2 = None
            if actual2 == value:
                print(f"    [OK] {label} corregido en retry")
                return sel
            print(f"    [FAIL] {label} sigue mal despues del retry: {actual2!r}")
            return None
        except Exception:
            continue
    return None


def try_selectors(page, selectors, action, value=None, timeout=3000):
    """Intenta encontrar un elemento con lista de selectores. Ejecuta action."""
    for sel in selectors:
        try:
            el = page.locator(sel).first
            if el.is_visible(timeout=timeout):
                if action == "fill":
                    el.fill(value)
                    return sel
                elif action == "click":
                    el.click()
                    return sel
        except Exception:
            continue
    return None


def describir_inputs(page):
    """Lista los inputs visibles de la pagina. Para alertas: sin esto, cuando un
    selector deja de matchear la alerta dice "no lo encontre" y no hay forma de
    saber si Pershing cambio el markup, si la pagina expiro, o si nunca cargo."""
    try:
        datos = page.evaluate("""() => [...document.querySelectorAll('input')]
            .filter(e => e.offsetParent !== null)
            .slice(0, 12)
            .map(e => ({name: e.name, id: e.id, type: e.type, maxlength: e.maxLength,
                        placeholder: e.placeholder, aria: e.getAttribute('aria-label')}))""")
        return json.dumps(datos, ensure_ascii=False)
    except Exception as e:
        return f"(no pude leer los inputs: {e})"


def esperar_campo_otp(page, timeout_ms=20000):
    """Espera a que aparezca el campo de OTP y devuelve el selector que matcheo.

    POR QUE (2026-09-08, por la falla del 04-Sep)
    ---------------------------------------------
    Antes se probaba la lista de selectores UNA vez, apenas volvia de leer el
    mail. Pero entre que se pide el OTP y que llega el mail pueden pasar hasta
    90 segundos, y en ese rato la pagina puede seguir renderizando (Angular) o
    directamente expirar. Un solo intento sin espera convierte un problema de
    timing en "no encontre campo OTP".

    Ahora se reintenta durante 20s antes de darse por vencido. Si igual falla,
    la alerta lleva la URL y los inputs visibles para saber QUE paso.
    """
    fin = time.time() + timeout_ms / 1000
    while time.time() < fin:
        for sel in OTP_SELECTORS:
            try:
                el = page.locator(sel).first
                if el.is_visible(timeout=800):
                    return sel
            except Exception:
                continue
        time.sleep(1)
    return None


def dismiss_cookie_banner(page):
    """Cierra el banner de OneTrust cookies que bloquea clicks."""
    cookie_selectors = [
        '#onetrust-accept-btn-handler',
        '#onetrust-reject-all-handler',
        'button:has-text("Accept All Cookies")',
    ]
    for sel in cookie_selectors:
        try:
            el = page.locator(sel).first
            if el.is_visible(timeout=1500):
                el.click()
                print(f"  Cookie banner cerrado (via {sel})")
                time.sleep(1)
                return True
        except Exception:
            continue
    return False


def login_flow(page, verbose=True):
    """Ejecuta el flow completo de login: user+pass, submit, OTP, submit."""
    user = _get_secret("NETX360_USER", "big-netx360", "user")
    pw = _get_secret("NETX360_PASSWORD", "big-netx360", "pass")
    if not user or not pw:
        write_alert("credentials_missing",
                    "Faltan credenciales NetX360+: env NETX360_USER+NETX360_PASSWORD o keyring big-netx360")
        return False

    # Ir a la pagina protegida (redirige a login)
    if verbose:
        print(f"\nNavegando a {START_URL}...")
    try:
        page.goto(START_URL, timeout=30000)
    except Exception as e:
        write_alert("navigation_failed", f"No pude ir a {START_URL}: {e}")
        return False

    # Esperar carga inicial
    time.sleep(3)

    # Cerrar banner de cookies si esta (bloquea clicks al form)
    dismiss_cookie_banner(page)

    # Esperar login form
    time.sleep(2)

    # Detectar "session no longer valid" y refrescar (evita form corrupto con user cacheado)
    SESSION_EXPIRED_SELECTORS = [
        'text=/session is no longer valid/i',
        'text=/session expired/i',
        'text=/please login again/i',
    ]
    for sel in SESSION_EXPIRED_SELECTORS:
        try:
            if page.locator(sel).first.is_visible(timeout=1000):
                print("  [WARN] Session expired detected — refrescando...")
                page.goto(START_URL, timeout=30000)
                time.sleep(3)
                dismiss_cookie_banner(page)
                time.sleep(2)
                break
        except Exception:
            continue

    # Fill user (con verificacion + retry si NetX360+ auto-completa)
    sel_user = fill_and_verify(page, LOGIN_SELECTORS_USER, user, "user")
    if not sel_user:
        write_alert("login_form_not_found", "No encontre input de usuario en la pagina")
        return False
    print(f"  Usuario ingresado en {sel_user}")

    # Fill password
    sel_pass = fill_and_verify(page, LOGIN_SELECTORS_PASS, pw, "password")
    if not sel_pass:
        write_alert("login_form_not_found", "No encontre input de password")
        return False
    print(f"  Password ingresado en {sel_pass}")

    # Esperar a que Angular procese el input de password (change detection +
    # habilitacion del boton) antes de buscarlo. Fix 2026-08-04: sin esta espera,
    # find_button_in_scope() a veces no encontraba el boton "Login" (visible
    # segun un diagnostico con la misma pagina 1s despues) -- race condition
    # contra el render de Angular, causa raiz de que NetX360 dejara de
    # descargar en silencio desde el 2026-07-27 (continue-on-error en el cron).
    page.wait_for_timeout(1500)

    # Antes de intentar el botón, guardamos el HTML del form para debug offline
    try:
        html_dump = page.content()
        (SESSION_DIR / "login_page_debug.html").write_text(html_dump, encoding="utf-8")
        print(f"  [DEBUG] HTML dump: {SESSION_DIR / 'login_page_debug.html'}")
    except Exception:
        pass

    # Screenshot del form para debug visual
    try:
        page.screenshot(path=str(SESSION_DIR / "login_page.png"), full_page=True)
        print(f"  [DEBUG] Screenshot: {SESSION_DIR / 'login_page.png'}")
    except Exception:
        pass

    # Buscar el botón: primero en la page principal, después en iframes
    def find_button_in_scope(scope, scope_name="page"):
        for sel in LOGIN_SELECTORS_BUTTON:
            try:
                el = scope.locator(sel).first
                if el.is_visible(timeout=1500):
                    return sel, scope_name
            except Exception:
                continue
        return None, None

    # Click submit
    sel_btn, sel_scope = find_button_in_scope(page)
    if sel_btn:
        try:
            page.locator(sel_btn).first.click()
        except Exception:
            pass
    else:
        # Buscar dentro de iframes
        for i, frame in enumerate(page.frames):
            if frame == page.main_frame:
                continue
            sel_btn, sel_scope = find_button_in_scope(frame, f"iframe#{i}")
            if sel_btn:
                try:
                    frame.locator(sel_btn).first.click()
                    print(f"  Botón encontrado en {sel_scope}: {sel_btn}")
                    break
                except Exception:
                    pass

    if not sel_btn:
        # Fallback 1: enumerar todos los elementos clickables para debug
        print("  No hay boton visible con selectores conocidos.")
        print("  DIAGNOSTIC: enumerando elementos clickables del form...")
        try:
            clickables = page.evaluate("""() => {
                const results = [];
                const sels = ['button', 'input[type="submit"]', 'input[type="button"]',
                              'a[href]', '[role="button"]', 'div[onclick]', 'span[onclick]'];
                for (const sel of sels) {
                    document.querySelectorAll(sel).forEach(el => {
                        const rect = el.getBoundingClientRect();
                        if (rect.width > 0 && rect.height > 0) {
                            results.push({
                                tag: el.tagName.toLowerCase(),
                                type: el.type || '',
                                id: el.id || '',
                                name: el.name || '',
                                cls: el.className.toString().slice(0, 60),
                                text: (el.innerText || el.value || '').trim().slice(0, 40),
                                role: el.getAttribute('role') || '',
                            });
                        }
                    });
                }
                return results.slice(0, 20);
            }""")
            for c in clickables:
                print(f"    {c}")
        except Exception as e:
            print(f"    (error enumerando: {e})")

        # Fallback 2: apretar Enter en el campo password
        print("  Intentando Enter en password...")
        try:
            page.locator(sel_pass).press("Enter")
            print(f"  Enter apretado en {sel_pass}")
            time.sleep(2)
        except Exception:
            pass

        # NO usar form.submit() JS — riesgo de exponer credenciales en URL con GET
        # En su lugar, esperamos que el Enter haga su trabajo
    else:
        print(f"  Submit clickeado ({sel_btn}) en {sel_scope}")

    # Esperar OTP page o dashboard
    time.sleep(4)
    current_url = page.url
    print(f"  URL post-login: {current_url}")

    # Chequear si hay error de invalid password
    body_text = page.locator("body").inner_text()
    if "invalid User ID" in body_text or "invalid" in body_text.lower():
        # 2026-10-05: guardar QUE dijo Pershing. Hasta ahora la alerta solo decia
        # "rechazo user/pass" y el unico screenshot era el de ANTES del submit.
        frases = [ln.strip() for ln in body_text.splitlines() if "invalid" in ln.lower()][:3]
        try:
            page.screenshot(path=str(SESSION_DIR / "login_rejected.png"), full_page=True)
            (SESSION_DIR / "login_rejected.html").write_text(page.content(), encoding="utf-8")
        except Exception:
            pass
        print(f"  [DEBUG] Pershing dijo: {frases} (screenshot: {SESSION_DIR / 'login_rejected.png'})")
        write_alert("invalid_credentials",
                    f"Pershing rechazo user/pass. Texto en pantalla: {' | '.join(frases)}. Verificar en keyring.")
        return False

    # Si redirige a otp page, procesar
    if "otp" in current_url.lower() or try_selectors(page, OTP_SELECTORS, "fill", "test-check-only", timeout=1500):
        print("  OTP required")
        # Registrar T0 AHORA, apenas detectamos OTP required. Pershing puede
        # enviar el OTP en cualquier paso subsecuente (al cambiar de método,
        # al seleccionar destinatario, o al click Send). El OTP tiene 9 minutos
        # de validez, así que aceptar todo lo enviado desde este momento es seguro.
        # BUG previo: si el T0 se marcaba después de seleccionar destinatario,
        # Pershing ya podía haber enviado el email 5s antes → timeout falso.
        from datetime import timezone as _tz
        login_flow._otp_request_time = datetime.now(_tz.utc)
        print(f"  [T0] Marcado al detectar OTP required: {login_flow._otp_request_time.isoformat()}")
        # Limpiar el campo si lo llenamos con test
        for sel in OTP_SELECTORS:
            try:
                el = page.locator(sel).first
                if el.is_visible(timeout=1000):
                    el.fill("")
                    break
            except Exception:
                pass

        # Debug: guardar HTML y screenshot de la pagina OTP (forzado, sin try suave)
        try:
            html_content = page.content()
            (SESSION_DIR / "otp_page_debug.html").write_text(html_content, encoding="utf-8")
            print(f"  [DEBUG] HTML OTP guardado ({len(html_content)} bytes)")
        except Exception as e:
            print(f"  [DEBUG] HTML dump fallo: {e}")
        try:
            page.screenshot(path=str(SESSION_DIR / "otp_page.png"), full_page=True)
            print(f"  [DEBUG] Screenshot OTP guardado")
        except Exception as e:
            print(f"  [DEBUG] screenshot fallo: {e}")

        # PASO IMPORTANTE: por default NetX360+ envia el OTP a Sol/Jennifer,
        # no a Lucas. Necesitamos cambiar el metodo a "Lucas by Email".
        # El elemento en Pershing es un <div class="text-link"><b>Use another...</b></div>
        # Angular componente — click requiere target correcto o force=True.
        print("  Buscando 'Use another authentication method' para cambiar destinatario...")
        change_method_ok = False

        # Guardar HTML antes del click para comparar despues
        html_before = page.content()

        # Estrategia 1: click en el <b> interior
        try:
            el = page.locator('b:has-text("Use another authentication method")').first
            if el.is_visible(timeout=2000):
                el.click()
                time.sleep(2)
                html_after = page.content()
                if html_after != html_before:
                    print(f"  Click OK en <b> (DOM cambio)")
                    change_method_ok = True
        except Exception:
            pass

        # Estrategia 2: click con force=True en el div padre
        if not change_method_ok:
            try:
                el = page.locator('div.text-link:has-text("Use another authentication method")').first
                if el.is_visible(timeout=2000):
                    el.click(force=True)
                    time.sleep(2)
                    html_after = page.content()
                    if html_after != html_before:
                        print(f"  Click OK en div.text-link con force (DOM cambio)")
                        change_method_ok = True
            except Exception:
                pass

        # Estrategia 3: dispatch click event via JS al elemento
        if not change_method_ok:
            try:
                clicked = page.evaluate("""() => {
                    const bs = document.querySelectorAll('b');
                    for (const b of bs) {
                        if (b.textContent.trim() === 'Use another authentication method') {
                            // Click el div padre
                            let target = b.parentElement || b;
                            target.click();
                            return {ok: true, tag: target.tagName, cls: target.className};
                        }
                    }
                    return {ok: false};
                }""")
                print(f"  JS click result: {clicked}")
                time.sleep(2)
                html_after = page.content()
                if html_after != html_before:
                    print(f"  Click OK via JS (DOM cambio)")
                    change_method_ok = True
            except Exception as e:
                print(f"  JS click fallo: {e}")

        if change_method_ok:
            # Debug: dump del HTML DESPUES del click "Use another authentication method"
            time.sleep(2)
            try:
                (SESSION_DIR / "otp_method_page_debug.html").write_text(page.content(), encoding="utf-8")
                page.screenshot(path=str(SESSION_DIR / "otp_method_page.png"), full_page=True)
                print(f"  [DEBUG] HTML select-method guardado")
            except Exception as e:
                print(f"  [DEBUG] fallo: {e}")

            # Ahora estamos en "Select Contact Method" — elegir "Lucas by Email"
            print(f"  Seleccionando '{OTP_LUCAS_OPTION_TEXT}'...")
            selected = False
            # Intento 1: si es <select> nativo, usar select_option
            for sel in OTP_METHOD_DROPDOWN:
                try:
                    dd = page.locator(sel).first
                    if dd.is_visible(timeout=2000):
                        # abrir el dropdown
                        dd.click()
                        time.sleep(1)
                        # click en la opcion Lucas
                        try:
                            page.locator(f'text="{OTP_LUCAS_OPTION_TEXT}"').first.click(timeout=3000)
                            print(f"  '{OTP_LUCAS_OPTION_TEXT}' seleccionado")
                            selected = True
                            break
                        except Exception:
                            # Alternativa: select_option para <select>
                            try:
                                dd.select_option(label=OTP_LUCAS_OPTION_TEXT)
                                print(f"  '{OTP_LUCAS_OPTION_TEXT}' seleccionado (select_option)")
                                selected = True
                                break
                            except Exception:
                                pass
                except Exception:
                    continue

            if not selected:
                write_alert("otp_method_change_failed",
                            f"No pude seleccionar '{OTP_LUCAS_OPTION_TEXT}' en el dropdown")
                return False

            time.sleep(1)

            # T0 ya se marcó al detectar "OTP required" (más arriba). Pershing
            # puede haber enviado el email al elegir "Lucas by Email" en el
            # dropdown, ANTES del "Send OTP", así que el T0 temprano evita
            # timeout falso.

            # Click "Send OTP"
            sent = False
            for sel in OTP_SEND_BUTTON:
                try:
                    btn = page.locator(sel).first
                    if btn.is_visible(timeout=2000):
                        btn.click()
                        print(f"  'Send OTP' clickeado ({sel})")
                        sent = True
                        time.sleep(3)
                        break
                except Exception:
                    continue

            if not sent:
                write_alert("send_otp_button_failed", "No encontre boton 'Send OTP'")
                return False

            # T0 ya está seteado en login_flow._otp_request_time desde el inicio

        # Leer OTP del Gmail (ahora deberia llegar a Lucas)
        # En debug mode con --skip-otp saltamos el read para no gastar tiempo
        if getattr(main, '_skip_otp', False):
            print("  [SKIP OTP] modo debug - salteando lectura")
            return True
        otp = read_otp_from_gmail(
            max_wait_seconds=90,
            min_timestamp=getattr(login_flow, "_otp_request_time", None),
        )
        if not otp:
            return False

        # Ingresar OTP. Se espera a que el campo aparezca en vez de probar una
        # sola vez: leer el mail puede tardar 90s y la pagina sigue viva.
        sel_otp = esperar_campo_otp(page)
        if not sel_otp:
            write_alert(
                "otp_form_not_found",
                f"No encontre campo OTP despues de 20s de espera. "
                f"URL: {page.url} | inputs visibles: {describir_inputs(page)}",
                action=("Si la URL ya no es la de OTP, la sesion expiro mientras "
                        "se esperaba el mail: reintentar. Si hay inputs pero con "
                        "otro name/id, Pershing cambio el markup: agregar el "
                        "selector a OTP_SELECTORS en netx360_auto.py."),
            )
            return False
        try:
            page.locator(sel_otp).first.fill(otp)
        except Exception as e:
            write_alert("otp_fill_failed",
                        f"Encontre el campo OTP ({sel_otp}) pero no pude escribir: {e}")
            return False
        print(f"  OTP ingresado en {sel_otp}")

        # Dispatch input event para que Angular Material habilite el boton Verify
        try:
            page.locator(sel_otp).press("Tab")  # dispara blur/change events
            time.sleep(1)
        except Exception:
            pass

        # Submit OTP - buscar boton "Verify" (Pershing usa "Verify")
        OTP_VERIFY_SELECTORS = [
            'button:has-text("Verify")',
            'button[type="submit"]:not(:disabled)',
            'button[type="submit"]',
        ] + LOGIN_SELECTORS_BUTTON

        verify_clicked = False
        for sel in OTP_VERIFY_SELECTORS:
            try:
                el = page.locator(sel).first
                if el.is_visible(timeout=2000):
                    # Chequear que no este disabled
                    is_disabled = el.get_attribute("disabled")
                    if is_disabled is not None:
                        continue
                    el.click()
                    print(f"  'Verify' clickeado ({sel})")
                    verify_clicked = True
                    time.sleep(4)
                    break
            except Exception:
                continue

        if not verify_clicked:
            # Fallback: Enter en el campo OTP
            print("  Boton Verify no encontrado, intentando Enter en OTP field...")
            try:
                page.locator(sel_otp).press("Enter")
                time.sleep(4)
            except Exception:
                pass

        # POST-OTP: puede aparecer pantalla "Active session" pidiendo Continue
        # para desconectar la otra sesion (Sol, tab viejo, etc.)
        time.sleep(2)
        # REGLA 1 (2026-12-10): aca se guardaba HTML+screenshot. Se saco: si el
        # login ya paso, esta pantalla es la cuenta por defecto del usuario (un
        # cliente). Solo se anota la URL.
        print(f"  [post-OTP] URL: {page.url}")

        active_session_selectors = [
            'button:has-text("Continue")',
            'button:has-text("End Other Session")',
            'button:has-text("End Session")',
            'button:has-text("Sign Off Other")',
            'button:has-text("Log Off Other")',
            'button:has-text("Proceed")',
            'button:has-text("Yes")',
            'button[type="submit"]:not(:disabled)',
        ]

        # Verificar si estamos en una pantalla que menciona "session"
        body_text = ""
        try:
            body_text = page.locator("body").inner_text().lower()
        except Exception:
            pass

        if "active session" in body_text or "another session" in body_text or "session" in body_text:
            print("  Detectada pantalla 'Active session' — buscando Continue...")
            for sel in active_session_selectors:
                try:
                    el = page.locator(sel).first
                    if el.is_visible(timeout=2000):
                        is_disabled = el.get_attribute("disabled")
                        if is_disabled is not None:
                            continue
                        el.click()
                        print(f"  Click Continue OK ({sel})")
                        time.sleep(4)
                        break
                except Exception:
                    continue

    # POST-CONTINUE: puede aparecer una pantalla /login/duplicate con otro boton
    # Guardar HTML/screenshot para debug
    time.sleep(3)
    # REGLA 1 (2026-12-10): aca se guardaba HTML+screenshot en CADA corrida, y
    # el workflow lo subia como artifact. Verificado: esa captura traia la
    # cuenta por defecto del usuario, que es de un cliente. Se saco.
    print(f"  [post-continue] URL: {page.url}")

    # Si estamos en /login/duplicate, buscar boton para continuar
    if "/login/duplicate" in page.url:
        print(f"  En /login/duplicate — buscando boton para continuar...")
        duplicate_selectors = [
            'button:has-text("Continue")',
            'button:has-text("OK")',
            'button:has-text("Proceed")',
            'button:has-text("Go to")',
            'button:has-text("Sign On")',
            'a:has-text("Continue")',
            'button[type="submit"]',
        ]
        for sel in duplicate_selectors:
            try:
                el = page.locator(sel).first
                if el.is_visible(timeout=2000):
                    is_disabled = el.get_attribute("disabled")
                    if is_disabled is not None:
                        continue
                    el.click()
                    print(f"  Click en duplicate page ({sel})")
                    time.sleep(4)
                    break
            except Exception:
                continue

    # Verificar que estamos logueados (esperar redirect al dashboard real)
    for i in range(15):  # 15s max
        current_url = page.url
        # Si ya salio de las paginas de login/otp/duplicate → login OK
        if "/my-practice" in current_url or "/details" in current_url:
            print(f"  [OK] Login exitoso. URL: {current_url}")
            return True
        # Si sigue en /login raiz plano → fallo
        if current_url.rstrip("/").endswith("/plus/login"):
            write_alert("login_failed", f"Sigue en pagina de login: {current_url}")
            return False
        time.sleep(1)

    write_alert("login_final_check_failed",
                f"Despues de 15s sigue en URL: {page.url}")
    return False


# ============================================================
# DOWNLOAD FLOW
# ============================================================
BASE_URL = "https://www2.netx360.com/plus"

# Cuenta de BIG Fund (LSERIES DAC). Post-login la cuenta default es otra,
# hay que navegar y elegir esta explicitamente.
# REGLA 1: el numero sale de dashboard_v2/regla_cuenta.py, no se escribe aca.
BIG_ACCOUNT_ID = CUENTA_FONDO


def cuenta_en_contexto(page):
    """Numero de la cuenta ACTIVA segun el titulo de contexto de NetX360
    (<mat-label class="fw-PageTitle_Context">NOMBRE <span>CUENTA</span>).
    None si la pantalla no tiene ese titulo. REGLA 1: el valor se usa solo para
    comparar contra la cuenta del fondo; nunca se imprime ni se guarda."""
    try:
        v = page.evaluate("""() => {
            const e = document.querySelector('.fw-PageTitle_Context span');
            return e ? (e.textContent || '').trim() : null;
        }""")
        return v or None
    except Exception:
        return None


def fondo_esta_activo(page) -> bool:
    """True solo si la cuenta activa es la del fondo. Si la pantalla trae titulo
    de contexto, manda el titulo (comparacion exacta); si no lo trae, alcanza
    con que el numero del fondo este en pantalla."""
    ctx = cuenta_en_contexto(page)
    if ctx is not None:
        return ctx == CUENTA_FONDO
    try:
        return CUENTA_FONDO in page.evaluate("() => document.body.innerText || ''")
    except Exception:
        return False


def ir_a_cuenta_por_buscador(page, account_id: str) -> bool:
    """Llega a la cuenta escribiendo su numero en el buscador de arriba.

    REGLA 1 (2026-12-10): es el camino preferido porque NO abre la lista de
    cuentas (188 cuentas de clientes). El numero se pega entero de una vez
    (fill), no letra por letra: asi el buscador nunca sugiere otras cuentas.
    Devuelve True solo si el titulo de contexto queda en la cuenta pedida.
    """
    exigir_cuenta_permitida(account_id, "ir_a_cuenta_por_buscador")
    if cuenta_en_contexto(page) == account_id:
        print("    La cuenta del fondo ya estaba activa: no hace falta buscar.")
        return True
    try:
        # --- 2026-12-17: el campo para escribir no aparecia (5 corridas seguidas) ------------
        # No se sabe como es el panel que abre el Search (no hay captura de esa pantalla, y por
        # la regla 1 no se guarda ninguna). Entonces: se prueban dos formas de abrirlo, se busca
        # el campo por lo que ES (un input de texto visible y editable, idealmente el que tiene
        # el foco) y no por un selector fijo, y se deja en el log un diagnostico SOLO de
        # estructura (tags, clases, placeholders): nunca texto de la pagina.
        JS_CAMPO = """() => {
            const vis = e => e.offsetParent !== null && !e.disabled && !e.readOnly
                             && (!e.type || ['text', 'search', ''].includes(e.type));
            document.querySelectorAll('[data-robot-buscador]').forEach(e => e.removeAttribute('data-robot-buscador'));
            const padres = e => { const o = []; let x = e.parentElement;
                while (x && o.length < 4) { if (x.tagName.includes('-')) o.push(x.tagName.toLowerCase()); x = x.parentElement; }
                return o.join('<'); };
            const ins = Array.from(document.querySelectorAll('input')).filter(vis);
            const diag = ins.slice(0, 8).map(e => ({ph: e.placeholder || '', foco: e === document.activeElement,
                overlay: !!e.closest('.cdk-overlay-container'), en: padres(e)}));
            const act = document.activeElement;
            let el = (act && act.tagName === 'INPUT' && vis(act)) ? act : null;
            el = el || ins.find(e => e.closest('.cdk-overlay-container') && /search|buscar/i.test(e.placeholder || ''));
            el = el || ins.find(e => e.closest('context-search, global-search, global-searchwrapper-element'));
            el = el || ins.find(e => /search|buscar/i.test(e.placeholder || ''));
            if (el) el.setAttribute('data-robot-buscador', '1');
            return {ok: !!el, n: ins.length, diag: diag};
        }"""

        def _abrir(selectores, nombre):
            for sel in selectores:
                try:
                    el = page.locator(sel).first
                    if el.count() > 0:
                        el.click(force=True, timeout=3000)
                        return True
                except Exception:
                    continue
            print(f"    [buscador] no encontre como abrir: {nombre}")
            return False

        def _esperar_campo(nombre):
            info = {}
            for _ in range(8):                      # hasta ~8 s: el panel de Angular tarda
                time.sleep(1)
                try:
                    info = page.evaluate(JS_CAMPO)
                except Exception:
                    info = {}
                if info.get("ok"):
                    print(f"    [buscador] campo encontrado via '{nombre}' ({info.get('n')} inputs editables)")
                    return page.locator('[data-robot-buscador="1"]').first
            print(f"    [buscador] via '{nombre}' no aparecio un campo editable. Inputs visibles (solo estructura): {info.get('diag')}")
            return None

        campo = None
        if _abrir(['global-searchwrapper-element input[placeholder="Search"]', '.fw-Search_Input input',
                   '.fw-Search input', 'global-searchwrapper-element'], "Search de arriba"):
            campo = _esperar_campo("Search de arriba")
        if campo is None:
            try:
                page.keyboard.press("Escape")
            except Exception:
                pass
            # Segunda puerta: el titulo de contexto (nombre + cuenta) abre el selector de
            # cuentas, que trae su propio buscador (<context-search>).
            if _abrir(['.fw-PageTitle_Context a', 'mat-label.fw-PageTitle_Context'], "titulo de contexto"):
                campo = _esperar_campo("titulo de contexto")
        if campo is None:
            print("    [buscador] el campo para escribir no aparecio.")
            try:
                page.keyboard.press("Escape")
            except Exception:
                pass
            return False
        campo.fill(account_id)
        time.sleep(3)

        # Click en el resultado cuyo texto es EXACTAMENTE la cuenta (fuera del
        # titulo de contexto, que puede mostrar otra). Si no hay, Enter.
        click = page.evaluate("""(cuenta) => {
            const cand = Array.from(document.querySelectorAll('span, a, div, li, mat-option, td'))
                .filter(e => (e.textContent || '').trim() === cuenta
                             && !e.closest('.fw-PageTitle_Context')
                             && e.offsetParent !== null);
            if (!cand.length) return false;
            const e = cand[cand.length - 1];           // el mas interno
            const r = e.getBoundingClientRect();
            const o = {bubbles: true, cancelable: true, view: window,
                       clientX: r.left + r.width / 2, clientY: r.top + r.height / 2};
            for (const t of ['mouseover', 'mousedown', 'mouseup', 'click'])
                e.dispatchEvent(new MouseEvent(t, o));
            return true;
        }""", account_id)
        try:
            est = page.evaluate("""(cuenta) => {
                const padres = e => { const o = []; let x = e;
                    while (x && o.length < 5) { o.push(x.tagName.toLowerCase() + (x.className && typeof x.className === 'string' ? '.' + x.className.split(' ').slice(0, 2).join('.') : '')); x = x.parentElement; }
                    return o.join(' < '); };
                const c = Array.from(document.querySelectorAll('span, a, div, li, mat-option, td, button'))
                    .filter(e => (e.textContent || '').trim() === cuenta && !e.closest('.fw-PageTitle_Context') && e.offsetParent !== null);
                return {coincidencias: c.length, donde: c.slice(-2).map(padres),
                        opciones: document.querySelectorAll('mat-option, .mat-option, [role=option]').length};
            }""", account_id)
            print(f"    [buscador] resultado (solo estructura): {est}")
        except Exception:
            pass
        # 2026-12-18: el diagnostico mostro que el resultado esta en una fila
        # 'div.resultsrow' con la cuenta en 'span.Account', y que ademas hay un panel
        # ("spotlight") con la cuenta en un <h1>. El click generico de arriba elegia el
        # <h1>, que no navega. Se clickea la FILA del resultado con click nativo, y se
        # reintenta sobre la fila entera si el span no alcanza.
        for sel in ('.resultsrow span.Account', '.resultsrow .resultstext', '.resultsrow'):
            if cuenta_en_contexto(page) == account_id:
                break
            try:
                fila = page.locator(sel, has_text=account_id).first
                if fila.count() > 0:
                    fila.click(timeout=4000)
                    click = True
                    print(f"    [buscador] click nativo en el resultado ({sel})")
                    try:
                        page.wait_for_load_state("networkidle", timeout=10000)
                    except Exception:
                        pass
                    time.sleep(3)
            except Exception as e:  # noqa: BLE001
                print(f"    [buscador] click en {sel} fallo: {type(e).__name__}")
        if not click:
            campo.press("Enter")
        try:
            page.wait_for_load_state("networkidle", timeout=15000)
        except Exception:
            pass
        time.sleep(4)
        if cuenta_en_contexto(page) == account_id:
            print(f"    OK: cuenta {account_id} activa via buscador (sin abrir la lista)."
                  f" [resultado {'clickeado' if click else 'con Enter'}]")
            return True
        print("    [buscador] no dejo activa la cuenta del fondo.")
        try:
            page.keyboard.press("Escape")
        except Exception:
            pass
        return False
    except CuentaNoPermitida:
        raise
    except Exception as e:  # noqa: BLE001
        print(f"    [buscador] fallo: {type(e).__name__}")
        return False


def select_account(page, account_id: str = BIG_ACCOUNT_ID) -> bool:
    """
    Cambia la cuenta activa a account_id.
    Flow (segun Lucas):
      1. Click en "ACCOUNTS" del nav superior
      2. Click en "Accounts" del submenu
      3. Click en la cuenta (primera de la lista para BIG)

    REGLA 1: solo acepta la cuenta del fondo (si no, CuentaNoPermitida). En
    todo este tramo la pantalla muestra cuentas de clientes: no se captura ni
    se imprime contenido de la pagina.
    """
    global _CUENTA_FONDO_ACTIVA
    _CUENTA_FONDO_ACTIVA = False
    exigir_cuenta_permitida(account_id, "select_account")
    print(f"\n  Seleccionando cuenta {account_id}...")

    # Camino preferido (regla 1): el buscador, que no abre la lista de cuentas.
    if ir_a_cuenta_por_buscador(page, account_id):
        _CUENTA_FONDO_ACTIVA = True
        return True
    # Si el buscador no anduvo se cae al camino viejo (la lista). Sigue sin
    # guardarse ni imprimirse nada, pero se avisa para arreglar el buscador.
    write_alert("buscador_cuenta_no_anduvo",
                "El buscador de arriba no dejo activa la cuenta del fondo; se uso la lista de cuentas.",
                action="Regla 1: el robot deberia llegar por el buscador. Revisar ir_a_cuenta_por_buscador con --headed.")

    # Approach A: click ACCOUNTS del nav + click Accounts del mega-menu
    # Approach B (fallback): navegar directo a la URL de All Accounts
    NAV_ACCOUNTS = [
        'a.nav-item:has-text("ACCOUNTS")',
        'nav a:has-text("ACCOUNTS")',
        'button:has-text("ACCOUNTS")',
        '[role="menuitem"]:has-text("ACCOUNTS")',
        'a:has-text("ACCOUNTS")',
    ]

    # Approach A: intentar click + submenu
    submenu_ok = False
    for sel in NAV_ACCOUNTS:
        try:
            el = page.locator(sel).first
            if el.is_visible(timeout=2000):
                el.click()
                print(f"    OK: click nav ACCOUNTS ({sel})")
                break
        except Exception:
            continue
    time.sleep(2)

    # Buscar "Accounts" (exacto, sin CAPS) — con force=True bypass visibility check
    SUBMENU_ACCOUNTS_EXACT = [
        'a:text-is("Accounts")',
        'button:text-is("Accounts")',
        '[role="menuitem"]:text-is("Accounts")',
    ]
    for sel in SUBMENU_ACCOUNTS_EXACT:
        try:
            el = page.locator(sel).first
            # No requiere is_visible — usamos force click para bypass Angular hidden states
            if el.count() > 0:
                el.click(force=True, timeout=3000)
                print(f"    OK: submenu Accounts clickeado ({sel})")
                submenu_ok = True
                break
        except Exception:
            continue

    # Approach B (fallback): navegar directo a la URL de All Accounts.
    # URL confirmada por Lucas 2026-07-16.
    ALL_ACCOUNTS_URLS = [
        f"{BASE_URL}/my-practice/allaccounts/allbalances-ibdoffip",
        f"{BASE_URL}/my-practice/allaccounts/allbalances",
        f"{BASE_URL}/my-practice/allaccounts/accounts",
    ]
    if not submenu_ok:
        print("    [FALLBACK] Mega-menu no abrio — navegando URL directa a All Accounts")
        # REGLA 1: sin screenshot. La pantalla de fondo es una cuenta de cliente.
        for url in ALL_ACCOUNTS_URLS:
            try:
                page.goto(url, timeout=15000)
                # Wait more agresivo para que la tabla ag-Grid renderice
                try:
                    page.wait_for_load_state("networkidle", timeout=15000)
                except Exception:
                    pass
                time.sleep(4)
                print(f"    Navegado a {url} (URL actual: {page.url})")
                submenu_ok = True
                break
            except Exception as e:
                print(f"    Nav a {url} fallo: {e}")
                continue

    if not submenu_ok:
        write_alert("account_selector_submenu_not_found",
                    "No pude llegar a la lista de All Accounts (ni por menu ni por URL)")
        return False

    # Espera larga: la tabla All Accounts tiene 188 records y tarda en renderizar
    print("    Esperando que cargue la tabla All Accounts...")
    try:
        page.wait_for_load_state("networkidle", timeout=15000)
    except Exception:
        pass
    time.sleep(4)

    # Paso 3: click en el LINK <a> con texto exacto del account_id via JavaScript.
    # Playwright's is_visible falla con celdas de tabla Angular; JS DOM click es mas robusto.
    url_before = page.url
    link_clicked = False

    # Click con Playwright NATIVO (simula mouseover -> mousedown -> mouseup -> click,
    # que es lo que Angular/ag-Grid necesita para triggering listeners de cell renderer).
    # El elemento es <span class="label text-link"> con text_content = account_id.
    try:
        locator = page.locator('span.text-link', has_text=account_id).first
        if locator.count() > 0:
            locator.scroll_into_view_if_needed(timeout=5000)
            time.sleep(0.5)
            locator.click(timeout=5000)
            print(f"    OK: click Playwright nativo en span.text-link con '{account_id}'")
            link_clicked = True
    except Exception as e:
        print(f"    Click Playwright fallo: {e}")

    # Fallback 1: JS click con dispatchEvent MouseEvent (mas fiel que .click())
    if not link_clicked:
        try:
            result = page.evaluate(f"""() => {{
                const target = "{account_id}";
                const spans = document.querySelectorAll('span.text-link');
                for (const el of spans) {{
                    if ((el.textContent || '').trim() === target) {{
                        // Dispatch MouseEvents en cascada (mas fiel al mouse real)
                        const rect = el.getBoundingClientRect();
                        const opts = {{
                            bubbles: true, cancelable: true, view: window,
                            clientX: rect.left + rect.width/2,
                            clientY: rect.top + rect.height/2,
                        }};
                        el.dispatchEvent(new MouseEvent('mouseover', opts));
                        el.dispatchEvent(new MouseEvent('mousedown', opts));
                        el.dispatchEvent(new MouseEvent('mouseup', opts));
                        el.dispatchEvent(new MouseEvent('click', opts));
                        return {{ ok: true }};
                    }}
                }}
                return {{ ok: false }};
            }}""")
            if result.get("ok"):
                print(f"    OK (fallback JS dispatchEvent)")
                link_clicked = True
        except Exception as e:
            print(f"    Fallback JS fallo: {e}")

    # Fallback 2: buscar <a> hidden asociado (a veces ag-Grid tiene href oculto)
    if not link_clicked:
        try:
            href = page.evaluate(f"""() => {{
                const spans = document.querySelectorAll('span.text-link');
                for (const el of spans) {{
                    if ((el.textContent || '').trim() === "{account_id}") {{
                        // Buscar <a> parent o vecino
                        const a = el.closest('a') || el.parentElement.querySelector('a[href]');
                        if (a && a.href) return a.href;
                    }}
                }}
                return null;
            }}""")
            if href:
                print(f"    Fallback: navegando a href asociado: {href}")
                page.goto(href, timeout=15000)
                link_clicked = True
        except Exception as e:
            print(f"    Fallback href fallo: {e}")

    if not link_clicked:
        # REGLA 1 (2026-12-10): aca se guardaba screenshot + HTML de la LISTA DE
        # CUENTAS y se imprimian en el log hasta 25 filas con numero de cuenta.
        # Es informacion de clientes: se saco. El diagnostico que queda son solo
        # CONTEOS, sin ningun texto de la pagina.
        try:
            diag = page.evaluate(f"""() => {{
                const links = Array.from(document.querySelectorAll('span.text-link'));
                const fondo = links.filter(e => (e.textContent || '').trim() === "{account_id}").length;
                const filas = document.querySelectorAll('.ag-row, tr').length;
                return {{ links: links.length, fondo: fondo, filas: filas }};
            }}""")
            print(f"  Diagnostico (solo conteos): links={diag.get('links')} "
                  f"filas={diag.get('filas')} cuenta_del_fondo_visible={diag.get('fondo')}")
        except Exception as e:
            print(f"  Diagnostico fallo: {type(e).__name__}")
        print(f"    URL actual: {page.url}")

        write_alert("account_selector_account_not_found",
                    f"No pude encontrar {account_id} en la lista de cuentas. "
                    "Sin captura a proposito (regla 1: la lista es de clientes); "
                    "reproducir en local con --headed.")
        return False

    # Wait for account switch — la data tarda en cargar
    print(f"    Esperando navegacion + carga de data de la cuenta...")
    try:
        page.wait_for_load_state("networkidle", timeout=15000)
    except Exception:
        pass
    time.sleep(4)

    # Verificar que el chip "Account" arriba muestra el account_id (Angular SPA
    # no siempre cambia page.url, pero el chip es fuente de verdad).
    account_active = fondo_esta_activo(page)

    if not account_active:
        print(f"    [ABORT] El chip Account NO muestra {account_id}. Click no aplico.")
        print(f"    URL actual: {page.url}")
        # REGLA 1: sin screenshot. Si el click no aplico, la pantalla sigue
        # siendo la lista de cuentas o la cuenta de un cliente.
        write_alert("account_link_no_nav",
                    f"Cuenta {account_id} no quedo activa despues del click.")
        return False

    print(f"    URL final: {page.url}")
    print(f"  Cuenta {account_id} seleccionada correctamente (verificado en DOM)")
    _CUENTA_FONDO_ACTIVA = True
    return True


def try_click_first_visible(page, selectors, label: str) -> bool:
    """Helper: prueba cada selector; clickea el primero visible. Retorna True si logro clickear."""
    for sel in selectors:
        try:
            el = page.locator(sel).first
            if el.is_visible(timeout=2000):
                el.click()
                print(f"    OK: {label} clickeado ({sel})")
                return True
        except Exception:
            continue
    print(f"    FAIL: {label} no encontrado")
    return False

# URLs capturadas del test manual (2026-07-16)
# Fix 2026-08-24: Positions/Transactions fallaron 2 veces el mismo dia (icono
# download no encontrado) mientras UGL/RGL salieron bien con el mismo wait_load
# -- el screenshot de debug mostro el spinner de carga TODAVIA girando cuando
# el script busco el icono, no un cambio de layout. Positions/Transactions
# tienen mas filas de datos que UGL/RGL y tardan mas en renderizar server-side.
# Se sube el wait_load inicial de estas 2 tabs (ver tambien el retry en
# download_from_tab, subido de 2 a 3 intentos).
DOWNLOAD_TABS = [
    {
        "name": "Positions",
        "url": f"{BASE_URL}/my-practice/details/positions-account",
        "wait_load": 8,
    },
    {
        "name": "Transactions",
        "url": f"{BASE_URL}/my-practice/details/activity-transactions-account",
        "wait_load": 9,
    },
    {
        "name": "UGL",
        "url": f"{BASE_URL}/my-practice/details/ugl-account",
        "wait_load": 4,
    },
    {
        "name": "RGL",
        "url": f"{BASE_URL}/my-practice/details/rgl-account",
        "wait_load": 4,
    },
]

# Selectores del icono download (confirmados via DevTools inspect el 2026-07-16)
# HTML: <i class="mat-menu-trigger fas fa-download padding-left-5 fa-lg text-link"
#       aria-haspopup="menu"></i>
# Container padre: .grid-Controller_Download
EXPORT_ICON_SELECTORS = [
    'i.mat-menu-trigger.fa-download',
    'i.fa-download.mat-menu-trigger',
    '.grid-Controller_Download i.fa-download',
    '.grid-Controller_Download i.mat-menu-trigger',
    'i.fa-download.text-link',
]

# Opciones dentro del mat-menu que se abre al clickear el icono.
# NetX360+ tiene 2 variantes:
#  Tipo A (Positions, Transactions): items directos "Excel", "CSV", "PDF"
#  Tipo B (UGL, RGL):                items "Export all data", "Export data on this page"
# Ordenamos: Excel primero (Tipo A), despues "Export all data" (Tipo B, toda la data no solo pagina visible)
EXPORT_MENU_OPTIONS = [
    'button.mat-menu-item:has-text("Excel")',
    'button.mat-menu-item:has-text("XLSX")',
    '[role="menuitem"]:has-text("Excel")',
    '[role="menuitem"]:has-text("XLSX")',
    'button.mat-menu-item:has-text("Export all data")',
    '[role="menuitem"]:has-text("Export all data")',
    'button.mat-menu-item:has-text("Export data on this page")',  # fallback si no hay "all"
    '.mat-menu-item:has-text("Excel")',
    '.mat-menu-item:has-text("XLS")',
]


def download_from_tab(page, tab_config, out_dir: Path) -> bool:
    """Navega a un tab, click en icono download -> click en opcion Excel -> captura download."""
    name = tab_config["name"]
    url = tab_config["url"]
    wait = tab_config.get("wait_load", 4)

    print(f"\n  [{name}] Navegando a {url}")
    try:
        page.goto(url, timeout=30000)
    except Exception as e:
        print(f"  [{name}] Nav fallo: {e}")
        write_alert(f"nav_failed_{name.lower()}", str(e))
        return False

    time.sleep(wait)

    # REGLA 1: antes de pedir cualquier export, la cuenta activa tiene que ser la
    # del fondo. Si la pantalla no la muestra, no se descarga nada.
    # 2026-12-21: el 19-Dic este chequeo bloqueo RGL aunque la cuenta activa SI era la del
    # fondo (las otras tres pestanas habian bajado bien segundos antes): el titulo de
    # contexto todavia no habia terminado de dibujarse. Se espera hasta ~12 s antes de
    # concluir que la cuenta no es la del fondo. Si al final no lo es, sigue sin descargar.
    activo = False
    if _CUENTA_FONDO_ACTIVA:
        for intento in range(6):
            if fondo_esta_activo(page):
                activo = True
                break
            time.sleep(2)
        if activo and intento:
            print(f"  [{name}] cuenta del fondo confirmada tras {intento * 2}s de espera")
    if not activo:
        print(f"  [{name}] [REGLA 1] La pantalla no muestra la cuenta del fondo. NO se descarga.")
        write_alert(f"regla1_cuenta_no_activa_{name.lower()}",
                    f"Al ir a {name} la cuenta activa no era la del fondo. No se descargo nada.",
                    action="Regla 1 (dashboard_v2/regla_cuenta.py). Revisar select_account con --headed.")
        return False

    # PASO 1: click en el icono download (abre el mat-menu, no descarga aun)
    # Fix 2026-08-12: fallo intermitente en produccion (funciono perfecto al
    # reintentar a mano manutos despues, mismo codigo) -- pinta de timing
    # flaky contra el sitio en vivo, no de un cambio de layout permanente
    # (a diferencia del bug de login de 2026-08-04, que era 100% reproducible).
    # Se agrega un reintento con espera extra antes de rendirse y alertar.
    # Fix 2026-08-24: Positions/Transactions fallaron los 2 el mismo dia con
    # el spinner de carga todavia visible en el screenshot de debug -- subido
    # de 2 a 3 intentos con mas espera entre cada uno.
    icon_clicked = False
    for attempt in range(3):
        if attempt > 0:
            print(f"  [{name}] Icono no encontrado, reintentando tras espera extra...")
            time.sleep(5)
        for sel in EXPORT_ICON_SELECTORS:
            try:
                el = page.locator(sel).first
                if el.is_visible(timeout=2000):
                    el.click()
                    print(f"  [{name}] Icono download clickeado ({sel})")
                    icon_clicked = True
                    break
            except Exception:
                continue
        if icon_clicked:
            break

    if not icon_clicked:
        print(f"  [{name}] No encontre icono download.")
        # Guardar HTML + screenshot para debug post-mortem cuando Pershing
        # cambia clases o layout — sin esto quedamos ciegos en el CI.
        if captura_segura(page, SESSION_DIR / f"download_icon_missing_{name.lower()}"):
            print(f"  [{name}] Debug guardado en data/netx360_session/download_icon_missing_{name.lower()}.*")
        write_alert(f"download_icon_not_found_{name.lower()}",
                    f"No pude encontrar icono download en {url}")
        return False

    # Esperar que el mat-menu se abra
    time.sleep(1)

    # PASO 2: click en la opcion Excel/XLSX del menu (dispara el download)
    with page.expect_download(timeout=30000) as dl_info:
        opt_clicked = False
        clicked_sel = None
        for sel in EXPORT_MENU_OPTIONS:
            try:
                el = page.locator(sel).first
                if el.is_visible(timeout=2000):
                    el.click()
                    print(f"  [{name}] Opcion menu clickeada ({sel})")
                    opt_clicked = True
                    clicked_sel = sel
                    break
            except Exception:
                continue

        # Si clickeamos "Export all data" / "Export data on this page",
        # probablemente se abre un sub-menu con formato (Excel/CSV/PDF).
        # Intentamos clickear Excel del sub-menu (silencioso si no aparece).
        if opt_clicked and clicked_sel and 'Export' in clicked_sel and 'data' in clicked_sel:
            time.sleep(1)
            SUBMENU_EXCEL = [
                'button.mat-menu-item:has-text("Excel")',
                'button.mat-menu-item:has-text("XLSX")',
                '[role="menuitem"]:has-text("Excel")',
                '[role="menuitem"]:has-text("XLSX")',
            ]
            for sel in SUBMENU_EXCEL:
                try:
                    el = page.locator(sel).first
                    if el.is_visible(timeout=1500):
                        el.click()
                        print(f"  [{name}] Sub-menu Excel clickeado ({sel})")
                        break
                except Exception:
                    continue

        if not opt_clicked:
            print(f"  [{name}] No encontre opcion Excel. Items del mat-menu:")
            try:
                items = page.evaluate("""() => {
                    const items = [];
                    document.querySelectorAll(
                        '.mat-menu-item, .mat-mdc-menu-item, [role="menuitem"]'
                    ).forEach(el => {
                        const text = (el.innerText || '').trim();
                        if (text) items.push({
                            tag: el.tagName.toLowerCase(),
                            text: text.slice(0, 40),
                            cls: (el.className || '').toString().slice(0, 80),
                        });
                    });
                    return items.slice(0, 15);
                }""")
                for it in items:
                    print(f"    {it}")
            except Exception:
                pass
            write_alert(f"export_option_not_found_{name.lower()}",
                        f"El mat-menu abrio pero no encontre opcion Excel en {url}")
            return False

    try:
        download = dl_info.value
        fn = download.suggested_filename
        # REGLA 1: el archivo no se guarda con el nombre que propone Pershing
        # hasta verificarlo (ese nombre trae el numero de cuenta).
        target = out_dir / f"_sin_verificar_{name.lower()}.xlsx"
        download.save_as(str(target))
        ok_cuenta, motivo = (verificar_xlsx(target, nombre_original=fn)
                             if fn.lower().endswith(".xlsx") else (False, "no es un XLSX"))
        if ok_cuenta and not Path(fn).stem.upper().endswith("_" + CUENTA_FONDO):
            ok_cuenta, motivo = False, "el nombre del archivo no es de la cuenta del fondo"
        if not ok_cuenta:
            try:
                target.unlink()
            except Exception:
                pass
            print(f"  [{name}] [REGLA 1] Export RECHAZADO y BORRADO: {motivo}.")
            write_alert(f"regla1_export_rechazado_{name.lower()}",
                        f"El export de {name} no era de la cuenta del fondo ({motivo}). "
                        "Se borro sin leerlo y se corto la corrida.",
                        action="Regla 1 (dashboard_v2/regla_cuenta.py). NO reintentar a ciegas: "
                               "revisar con --headed que cuenta queda activa.")
            raise CuentaNoPermitida(f"export de {name}: {motivo}")
        final = out_dir / fn
        target.replace(final)
        target = final
        size = target.stat().st_size
        print(f"  [{name}] Descargado: {fn} ({size} bytes)")
        # 2026-10-05: desde el 01-Oct el XLSX de Positions viene SIN FILAS de
        # datos (los otros 3 vienen bien) y no sabemos por que: los XLSX y los
        # screenshots no se commitean. Si el export trae menos de 2 filas de
        # datos, se guarda un screenshot + HTML de la grilla tal como estaba al
        # exportar, y el workflow los sube como artifact para poder mirarlos.
        try:
            import openpyxl
            ws = openpyxl.load_workbook(target, read_only=True, data_only=True).active
            n_rows = ws.max_row or 0
            if n_rows < 12:   # ~9 filas de encabezado/metadata + header + datos
                debug_dir = SESSION_DIR / "debug"
                stamp = date.today().isoformat()
                guardo = captura_segura(page, debug_dir / f"export_vacio_{name.lower()}_{stamp}")
                print(f"  [{name}] !! El XLSX tiene solo {n_rows} filas"
                      + (f": guardado screenshot+HTML en {debug_dir}" if guardo else ""))
                write_alert(f"export_vacio_{name.lower()}",
                            f"El XLSX de {name} bajo con solo {n_rows} filas ({size} bytes). "
                            f"Screenshot y HTML de la grilla en el artifact 'netx360-debug' del workflow.")
        except Exception as e:  # noqa: BLE001
            print(f"  [{name}] (chequeo de filas fallo: {e})")
        return True
    except CuentaNoPermitida:
        raise   # regla 1: no se traga, corta toda la descarga
    except Exception as e:
        print(f"  [{name}] Download fallo: {e}")
        write_alert(f"download_failed_{name.lower()}", str(e))
        return False


def download_all(page, out_dir: Path) -> dict:
    """Descarga los 4 XLSX. Retorna dict con status por tab.

    REGLA 1: si un export no es de la cuenta del fondo, download_from_tab lo
    borra y levanta CuentaNoPermitida; aca se corta y no se sigue con los demas.
    """
    results = {}
    for tab in DOWNLOAD_TABS:
        try:
            ok = download_from_tab(page, tab, out_dir)
        except CuentaNoPermitida as e:
            print(f"  [REGLA 1] Descarga abortada: {e}")
            results[tab["name"]] = False
            results["regla1_solo_cuenta_del_fondo"] = False   # cuenta como fallo en el resumen
            break
        results[tab["name"]] = ok
    return results


# ============================================================
# MAIN
# ============================================================
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--bootstrap", action="store_true",
                    help="Descarga history completa (Last 2 Years). Sino, ultimo mes.")
    ap.add_argument("--headed", action="store_true", help="Ver Chrome (debug)")
    ap.add_argument("--skip-otp", action="store_true",
                    help="Debug: no espera OTP, solo llega hasta el form")
    ap.add_argument("--keep-open", action="store_true",
                    help="Despues del login, deja Chrome abierto y graba tus clicks")
    args = ap.parse_args()
    main._skip_otp = args.skip_otp

    today = date.today().isoformat()
    out_dir = RAW_DIR / today / "netx360"
    out_dir.mkdir(parents=True, exist_ok=True)

    purgar_capturas_prohibidas()   # regla 1
    print(f"[{datetime.now().isoformat(timespec='seconds')}] NetX360+ auto-download")
    print(f"  Output: {out_dir}")
    print(f"  Mode: {'BOOTSTRAP (2y)' if args.bootstrap else 'DAILY (30d)'}")

    with sync_playwright() as pw:
        # Usar Chromium bundled (NO Chrome del sistema) para evitar conflicto de perfil
        # con Chromes ya abiertos del usuario.
        browser = pw.chromium.launch(
            headless=not args.headed,
            args=["--start-maximized", "--disable-blink-features=AutomationControlled"],
        )
        context = browser.new_context(
            accept_downloads=True,
            viewport=None,  # usar tamano nativo de la ventana
        )
        page = context.new_page()

        # Login
        login_ok = login_flow(page)
        download_results = None

        # Modo automatico: descargar los 4 XLSX
        if login_ok and not args.keep_open:
            print()
            print("=" * 60)
            print("  LOGIN OK - Cambiando a cuenta BIG y descargando")
            print("=" * 60)

            # Cambiar a la cuenta BIG antes de descargar
            account_ok = select_account(page, BIG_ACCOUNT_ID)
            if not account_ok:
                print("  [ABORT] No pude cambiar de cuenta. No descargo nada.")
                download_results = {"account_switch": False}
            else:
                download_results = download_all(page, out_dir)

            # Filtro Transactions: en daily = Last 30 Days (default de NetX360+),
            # en bootstrap = Last 2 Years (requiere click extra).
            # NOTA: por ahora usamos default de la pagina. Si NetX360+ recuerda
            # el ultimo filtro de la sesion previa, esto funciona (test manual OK).

        # Modo captura: dejar Chrome abierto y grabar clicks
        if login_ok and args.keep_open:
            import json
            events = []
            capture_log = SESSION_DIR / "click_capture_log.json"

            print()
            print("=" * 60)
            print("  LOGIN OK - CHROME QUEDA ABIERTO PARA GRABAR TUS CLICKS")
            print("=" * 60)
            print()
            print("  Vos ahora:")
            print("  1) Positions -> Export CSV")
            print("  2) Transactions -> filtro 'Last 30 Days' -> Export")
            print("  3) Unrealized Gain/Loss -> Export")
            print("  4) Realized Gain/Loss -> Export (YTD default)")
            print("  5) Cerra Chrome cuando termines")
            print()

            # Inyectar grabador de clicks
            page.evaluate("""() => {
                document.addEventListener('click', (e) => {
                    const t = e.target;
                    const rect = t.getBoundingClientRect();
                    const info = {
                        tag: t.tagName.toLowerCase(),
                        id: t.id || '',
                        cls: (t.className || '').toString().slice(0, 120),
                        text: (t.innerText || t.textContent || '').trim().slice(0, 80),
                        href: t.href || '',
                    };
                    console.log('CAPTURED_CLICK:' + JSON.stringify(info));
                }, true);
            }""")

            def on_console(msg):
                text = msg.text
                if text.startswith("CAPTURED_CLICK:"):
                    try:
                        click = json.loads(text[len("CAPTURED_CLICK:"):])
                        ts = datetime.now().isoformat(timespec='seconds')
                        print(f"  [{ts}] CLICK tag={click['tag']} text={click['text']!r:50} cls={click['cls'][:50]!r}")
                        events.append({"time": ts, "type": "click", **click})
                    except Exception:
                        pass

            page.on("console", on_console)

            def on_nav(frame):
                if frame.parent_frame is None and frame.url and frame.url != "about:blank":
                    ts = datetime.now().isoformat(timespec='seconds')
                    print(f"  [{ts}] URL: {frame.url}")
                    events.append({"time": ts, "type": "nav", "url": frame.url})
            page.on("framenavigated", on_nav)

            def on_download(dl):
                fn = dl.suggested_filename
                path = out_dir / fn
                try:
                    dl.save_as(str(path))
                    ts = datetime.now().isoformat(timespec='seconds')
                    print(f"  [{ts}] DOWNLOAD: {fn}")
                    events.append({"time": ts, "type": "download", "filename": fn})
                except Exception as e:
                    print(f"  DOWNLOAD FAIL: {e}")
            page.on("download", on_download)

            # Esperar a que se cierre Chrome
            try:
                while context.pages:
                    page.wait_for_timeout(1000)
            except Exception:
                pass

            capture_log.write_text(
                json.dumps(events, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            print(f"\n  Log capturado: {capture_log}")
            print(f"  Downloads en: {out_dir}")

        # Cerrar limpio
        try:
            context.close()
            browser.close()
        except Exception:
            pass

    # ===================== VEREDICTO FINAL =====================
    print()
    print("=" * 60)
    if login_ok:
        if download_results is not None:
            ok_count = sum(1 for v in download_results.values() if v)
            total = len(download_results)
            print(f"  RESULTADO: {ok_count}/{total} XLSX descargados")
            print("=" * 60)
            print()
            for name, ok in download_results.items():
                status = "OK" if ok else "FAIL"
                print(f"  {name:15s} {status}")
            print()
            print(f"  Output dir: {out_dir}")
            if ok_count < total:
                print()
                print("  Revisar data/_alerts/ para detalle de los fallos.")
                sys.exit(1)
        else:
            print("  RESULTADO: LOGIN OK (sin descargas, modo keep-open)")
            print("=" * 60)
    else:
        print("  RESULTADO: FALLO EL LOGIN AUTOMATICO")
        print("=" * 60)
        print()
        print("  Revisar carpeta data/_alerts/ para detalle del error.")
        print("  El script escribio una alerta con la causa.")
        sys.exit(1)
    print("=" * 60)


if __name__ == "__main__":
    main()
