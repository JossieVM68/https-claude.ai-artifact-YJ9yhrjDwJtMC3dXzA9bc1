from __future__ import annotations

import hmac
import logging
import secrets
import time
from collections import defaultdict
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

import bcrypt
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import select
from sqlalchemy.orm import selectinload
from starlette.middleware.sessions import SessionMiddleware

from . import config
from .db import (FAMILY_LABELS, FAMILY_STATUSES, PLACES, SESSION_LABELS, SESSION_STATUSES, SKILLS, SOURCES,
                 Assessment, Attendee, Child, Family, Lesson, Payment, SessionLocal, get_setting, init_db,
                 set_setting)

logging.basicConfig(level=logging.INFO)
BASE = Path(__file__).parent
TZ = ZoneInfo(config.APP_TZ)

PROGRAMS = {
    "exploradores": "Pequeños Exploradores (3–4 años)",
    "kinder": "Listos para el Kínder (4–5 años)",
    "lectores": "Primeros Lectores (5–6 años)",
}

# Plan de arranque de 30 días (del documento del plan de negocio)
PLAN = [
    ("Semana 1: preparar", [
        ("llamar", "Llamar al Small Business Center (312-744-6249) y preguntar si la tutoría en casa de las familias necesita licencia"),
        ("nombre", "Elegir el nombre del negocio"),
        ("biblioteca", "Sacar tarjeta de la Chicago Public Library y pedir libros bilingües"),
        ("modelo", "Preparar 3 sesiones modelo, una por programa"),
    ]),
    ("Semana 2: anunciar", [
        ("whatsapp", "Mandar el mensaje de WhatsApp a 20 conocidos"),
        ("facebook", "Publicar en 3 grupos de Facebook y en Nextdoor"),
        ("care", "Crear perfil gratis en Care.com"),
        ("volantes", "Poner 10 volantes en lugares permitidos"),
    ]),
    ("Semana 3: primeras evaluaciones", [
        ("evaluaciones", "Hacer 5 evaluaciones gratis de 20 minutos"),
        ("paquete", "Ofrecer el paquete mensual a cada familia"),
        ("firmas", "Firmar el formulario de inscripción y las reglas con cada familia"),
    ]),
    ("Semana 4: dar clases y medir", [
        ("primeras", "Dar las primeras sesiones pagadas"),
        ("anotar", "Anotar cada pago y guardar el 25% para impuestos"),
        ("recomendacion", "Pedir la primera recomendación escrita"),
    ]),
]


def today() -> date:
    return datetime.now(TZ).date()


@asynccontextmanager
async def lifespan(app: FastAPI):
    if config.IS_PROD and not config.SECRET_KEY:
        raise RuntimeError("SECRET_KEY es obligatoria en producción")
    init_db()
    yield


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(SessionMiddleware, secret_key=config.SECRET_KEY or "x", max_age=14 * 24 * 3600,
                   https_only=config.IS_PROD, same_site="lax", session_cookie="tut_session")
app.mount("/static", StaticFiles(directory=BASE / "static"), name="static")
templates = Jinja2Templates(directory=BASE / "templates")
DIAS = ["Lun", "Mar", "Mié", "Jue", "Vie", "Sáb", "Dom"]
templates.env.filters["dia"] = lambda d: f"{DIAS[d.weekday()]} {d:%d/%m}"
_DIAS_L = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]
_MESES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto",
          "septiembre", "octubre", "noviembre", "diciembre"]
templates.env.filters["fecha_larga"] = lambda d: f"{_DIAS_L[d.weekday()]} {d.day} de {_MESES[d.month - 1]}" if d else ""
templates.env.filters["fecha_corta"] = lambda d: f"{d.day} {_MESES[d.month - 1][:3]}" if d else ""


@app.middleware("http")
async def security_headers(request: Request, call_next):
    resp = await call_next(request)
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Referrer-Policy"] = "same-origin"
    resp.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    resp.headers["Content-Security-Policy"] = (
        "default-src 'self'; img-src 'self' data:; script-src 'self'; "
        "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; font-src https://fonts.gstatic.com; "
        "frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
    if config.IS_PROD:
        resp.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
    if not request.url.path.startswith("/static/"):
        resp.headers["Cache-Control"] = "no-store"
    return resp


# ---------------- Sesión, CSRF, login ----------------

class Redirect(Exception):
    def __init__(self, url: str):
        self.url = url


@app.exception_handler(Redirect)
async def _redir(_: Request, exc: Redirect):
    return RedirectResponse(exc.url, status_code=303)


def csrf_token(request: Request) -> str:
    tok = request.session.get("csrf")
    if not tok:
        tok = secrets.token_urlsafe(32)
        request.session["csrf"] = tok
    return tok


async def form_checked(request: Request):
    form = await request.form()
    sent = form.get("csrf") or request.headers.get("x-csrf", "")
    if not sent or not hmac.compare_digest(str(sent), request.session.get("csrf", "")):
        raise HTTPException(403, "Sesión vencida. Recarga la página.")
    return form


def require_login(request: Request) -> None:
    if not request.session.get("uid"):
        raise Redirect("/login")
    db = SessionLocal()
    try:
        auth = get_setting(db, "auth") or {}
    finally:
        db.close()
    if request.session.get("pv") != auth.get("version"):
        request.session.clear()
        raise Redirect("/login")


def flash(request: Request, msg: str, kind: str = "ok") -> None:
    request.session.setdefault("flash", []).append([kind, msg])


def render(request: Request, name: str, **ctx) -> HTMLResponse:
    msgs = request.session.pop("flash", [])
    ctx.update(request=request, csrf=csrf_token(request), flashes=msgs, path=request.url.path,
               FAMILY_LABELS=FAMILY_LABELS, SESSION_LABELS=SESSION_LABELS, PLACES=PLACES, PROGRAMS=PROGRAMS,
               today=today(), money=money)
    return templates.TemplateResponse(request, name, ctx)


def money(v) -> str:
    v = float(v or 0)
    s = f"${abs(v):,.2f}".replace(".00", "")
    return "-" + s if v < 0 else s


_fails: dict[str, list[float]] = defaultdict(list)


def client_ip(request: Request) -> str:
    fwd = request.headers.get("x-forwarded-for", "")
    return fwd.split(",")[0].strip() if fwd else (request.client.host if request.client else "?")


def _blocked(ip: str) -> bool:
    now = time.time()
    _fails[ip] = [t for t in _fails[ip] if now - t < 900]
    return len(_fails[ip]) >= 5


@app.get("/sw.js", include_in_schema=False)
def service_worker():
    # Se sirve desde la raíz para que controle toda la app (instalable en el celular).
    return FileResponse(BASE / "static" / "sw.js", media_type="text/javascript",
                        headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": "/"})


@app.get("/healthz")
def healthz():
    return {"ok": True}


@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request):
    db = SessionLocal()
    try:
        has_pw = bool((get_setting(db, "auth") or {}).get("hash"))
    finally:
        db.close()
    if not has_pw:
        return RedirectResponse("/setup", 303)
    if request.session.get("uid"):
        return RedirectResponse("/", 303)
    return render(request, "login.html")


@app.post("/login")
async def login(request: Request):
    form = await form_checked(request)
    ip = client_ip(request)
    if _blocked(ip):
        flash(request, "Demasiados intentos. Espera 15 minutos.", "error")
        return RedirectResponse("/login", 303)
    db = SessionLocal()
    try:
        auth = get_setting(db, "auth") or {}
    finally:
        db.close()
    pw = str(form.get("password", "")).encode()
    if auth.get("hash") and bcrypt.checkpw(pw, auth["hash"].encode()):
        _fails.pop(ip, None)
        request.session.clear()
        request.session["uid"] = "josefina"
        request.session["pv"] = auth.get("version")
        return RedirectResponse("/", 303)
    _fails[ip].append(time.time())
    time.sleep(1)
    flash(request, "Contraseña incorrecta.", "error")
    return RedirectResponse("/login", 303)


@app.post("/logout")
async def logout(request: Request):
    await form_checked(request)
    request.session.clear()
    return RedirectResponse("/login", 303)


@app.get("/setup", response_class=HTMLResponse)
def setup_page(request: Request):
    db = SessionLocal()
    try:
        if (get_setting(db, "auth") or {}).get("hash"):
            return RedirectResponse("/login", 303)
    finally:
        db.close()
    return render(request, "setup.html", need_code=bool(config.SETUP_CODE) or config.IS_PROD)


@app.post("/setup")
async def setup(request: Request):
    form = await form_checked(request)
    ip = client_ip(request)
    if _blocked(ip):
        flash(request, "Demasiados intentos. Espera 15 minutos.", "error")
        return RedirectResponse("/setup", 303)
    db = SessionLocal()
    try:
        if (get_setting(db, "auth") or {}).get("hash"):
            return RedirectResponse("/login", 303)
        if config.IS_PROD or config.SETUP_CODE:
            code = str(form.get("code", ""))
            if not config.SETUP_CODE or not hmac.compare_digest(code, config.SETUP_CODE):
                _fails[ip].append(time.time())
                flash(request, "El código de activación no es correcto.", "error")
                return RedirectResponse("/setup", 303)
        p1, p2 = str(form.get("password", "")), str(form.get("password2", ""))
        if len(p1) < 10 or p1 != p2:
            flash(request, "La contraseña debe tener al menos 10 caracteres y coincidir.", "error")
            return RedirectResponse("/setup", 303)
        version = secrets.token_hex(8)
        set_setting(db, "auth", {"hash": bcrypt.hashpw(p1.encode(), bcrypt.gensalt(12)).decode(), "version": version})
    finally:
        db.close()
    request.session.clear()
    request.session["uid"] = "josefina"
    request.session["pv"] = version
    flash(request, "¡Listo! Ya puedes registrar tu primera familia.")
    return RedirectResponse("/", 303)


# ---------------- Utilidades de formularios ----------------

def s(form, key: str, n: int = 300) -> str:
    return str(form.get(key, "") or "").strip()[:n]


def d(form, key: str):
    v = s(form, key, 10)
    try:
        return date.fromisoformat(v) if v else None
    except ValueError:
        return None


def num(form, key: str, default=None):
    v = s(form, key, 20).replace("$", "").replace(",", "")
    try:
        return float(v) if v else default
    except ValueError:
        return default


def week_start(day: date) -> date:
    return day - timedelta(days=day.weekday())


def to_min(hhmm: str) -> int:
    h, m = hhmm.split(":")
    return int(h) * 60 + int(m)


def fam_balance(db, fam: Family) -> float:
    """Saldo = lo cobrado por clases dadas (o canceladas tarde) menos lo pagado. Positivo = te deben."""
    child_ids = [c.id for c in fam.children]
    charged = 0.0
    if child_ids:
        rows = db.scalars(select(Attendee).join(Lesson).where(
            Attendee.child_id.in_(child_ids), Lesson.status.in_(["dada", "tarde"]))).all()
        charged = sum(float(a.charge or 0) for a in rows)
    paid = sum(float(p.amount or 0) for p in fam.payments)
    return round(charged - paid, 2)


# ---------------- Reglas legales y de horario ----------------

def check_lesson(db, day: date, start: str, minutes: int, place: str, child_ids: list[int],
                 lesson_id: int | None = None) -> tuple[list[str], list[str]]:
    """Devuelve (errores, avisos). Los errores impiden guardar la clase."""
    errors, warns = [], []
    prefs = get_setting(db, "tut_prefs")
    if not child_ids:
        errors.append("Elige al menos un niño.")
    if len(child_ids) > 2:
        errors.append("Máximo 2 niños por clase (individual o en pareja).")
    try:
        st = to_min(start)
    except Exception:
        errors.append("La hora no es válida.")
        return errors, warns
    end = st + minutes
    if minutes < 15 or minutes > 180:
        errors.append("La clase debe durar entre 15 y 180 minutos.")

    same_day = db.scalars(select(Lesson).options(selectinload(Lesson.attendees))
                          .where(Lesson.day == day, Lesson.status.in_(["programada", "dada"]))).all()
    others = [l for l in same_day if l.id != lesson_id]

    # Tú no puedes estar en dos clases a la vez
    for l in others:
        ls = to_min(l.start)
        if ls < end and st < ls + l.minutes:
            errors.append(f"Ya tienes una clase de {l.start} ({l.minutes} min) ese día.")

    kids = db.scalars(select(Child).where(Child.id.in_(child_ids))).all() if child_ids else []
    for k in kids:
        age = k.age(day)
        if age is None:
            warns.append(f"Falta la fecha de nacimiento de {k.name}: no puedo revisar la regla de edad.")
            continue
        if age < 3:
            errors.append(f"{k.name} tiene {age} años. La exención de tutoría de Illinois es solo para niños de 3 años o más.")
        elif age <= 4:
            total = minutes + sum(l.minutes for l in others if any(a.child_id == k.id for a in l.attendees))
            if total > 60:
                errors.append(f"{k.name} tiene {age} años: máximo 1 hora de tutoría al día (ley de Illinois). "
                              f"Con esta clase serían {total} minutos.")
        elif age > 6:
            warns.append(f"{k.name} tiene {age} años (tu programa es de 3 a 6).")

    if place == "mi_casa":
        if not prefs.get("home_license"):
            errors.append("Para dar clases en tu casa necesitas la licencia Home Occupation de Chicago ($1,000). "
                          "Cuando la tengas, márcala en Ajustes.")
        else:
            at_home = [l for l in others if l.place == "mi_casa"]
            overlap = [l for l in at_home if to_min(l.start) < end and st < to_min(l.start) + l.minutes]
            if len(child_ids) + sum(len(l.attendees) for l in overlap) > 2:
                errors.append("La licencia de Chicago permite máximo 2 clientes en tu casa a la vez.")
            day_kids = {a.child_id for l in at_home for a in l.attendees} | set(child_ids)
            if len(day_kids) > 10:
                errors.append("La licencia de Chicago permite máximo 10 clientes en tu casa por día.")
            own = int(prefs.get("own_kids_under12") or 0)
            if own and own + len(child_ids) > 3:
                warns.append("Con tus propios niños menores de 12 en casa son más de 3 niños: "
                             "asegúrate de que sea solo tutoría (no cuidado) y de cumplir la regla de 1 hora.")
    return errors, warns


def default_charge(prefs: dict, fam: Family | None, minutes: int, n_kids: int) -> float:
    if n_kids >= 2:
        return round(float(prefs.get("rate_pair_child", 20)) * minutes / 60, 2)
    if fam is not None and fam.rate:
        return round(float(fam.rate) * minutes / 60, 2)
    if minutes == 45:
        return float(prefs.get("rate_45", 25))
    return round(float(prefs.get("rate_hour", 30)) * minutes / 60, 2)


# ---------------- Inicio ----------------

@app.get("/", response_class=HTMLResponse)
def dashboard(request: Request, lang: str = "", app: str = ""):
    if app and not lang and not request.session.get("uid"):
        return RedirectResponse("/login", 303)  # la app instalada abre directo en «Entrar»
    if not request.session.get("uid") or lang:
        return public_home(request, lang)
    require_login(request)
    db = SessionLocal()
    try:
        prefs = get_setting(db, "tut_prefs")
        t = today()
        month0 = t.replace(day=1)
        fams = db.scalars(select(Family).options(selectinload(Family.children), selectinload(Family.payments))).all()
        active = [f for f in fams if f.status == "activa"]
        upcoming = db.scalars(select(Lesson).options(selectinload(Lesson.attendees).selectinload(Attendee.child))
                              .where(Lesson.day >= t, Lesson.day <= t + timedelta(days=7),
                                     Lesson.status == "programada")
                              .order_by(Lesson.day, Lesson.start)).all()
        overdue = db.scalars(select(Lesson).options(selectinload(Lesson.attendees).selectinload(Attendee.child))
                             .where(Lesson.day < t, Lesson.status == "programada")
                             .order_by(Lesson.day, Lesson.start)).all()
        paid_month = sum(float(p.amount) for f in fams for p in f.payments if p.paid_on >= month0)
        owed = [(f, fam_balance(db, f)) for f in fams]
        owed = [(f, b) for f, b in owed if b > 0]
        due_eval = []
        for f in active:
            for c in f.children:
                if not c.active:
                    continue
                last = c.assessments[0].done_on if c.assessments else None
                if not last or (t - last).days >= 42:
                    due_eval.append((c, last))
        followups = [f for f in fams if f.status in ("interesada", "evaluacion")]
        requests_new = [f for f in fams if f.is_new]
        checklist = get_setting(db, "tut_checklist")
        n_items = sum(len(items) for _, items in PLAN)
        n_done = sum(1 for _, items in PLAN for k, _ in items if checklist.get(k))
        return render(request, "dashboard.html", prefs=prefs, active=active, fams=fams, upcoming=upcoming,
                      overdue=overdue, paid_month=paid_month, tax=paid_month * float(prefs["tax_pct"]) / 100,
                      owed=owed, due_eval=due_eval, followups=followups, plan=PLAN, checklist=checklist,
                      n_items=n_items, n_done=n_done, requests_new=requests_new)
    finally:
        db.close()


@app.post("/plan/{key}")
async def plan_toggle(request: Request, key: str):
    require_login(request)
    await form_checked(request)
    valid = {k for _, items in PLAN for k, _ in items}
    if key in valid:
        db = SessionLocal()
        try:
            c = get_setting(db, "tut_checklist")
            c[key] = not c.get(key)
            set_setting(db, "tut_checklist", c)
        finally:
            db.close()
    return RedirectResponse("/#plan", 303)


# ---------------- Familias ----------------

@app.get("/familias", response_class=HTMLResponse)
def families(request: Request, estado: str = ""):
    require_login(request)
    db = SessionLocal()
    try:
        q = select(Family).options(selectinload(Family.children), selectinload(Family.payments)) \
            .order_by(Family.created_at.desc())
        if estado in FAMILY_STATUSES:
            q = q.where(Family.status == estado)
        fams = db.scalars(q).all()
        rows = [(f, fam_balance(db, f)) for f in fams]
        return render(request, "families.html", rows=rows, estado=estado, statuses=FAMILY_STATUSES,
                      sources=SOURCES)
    finally:
        db.close()


def _family_fields(f: Family, form) -> None:
    f.parent_name = s(form, "parent_name", 200) or f.parent_name or "Sin nombre"
    f.phone = s(form, "phone", 60)
    f.email = s(form, "email", 200)
    f.address = s(form, "address", 300)
    f.language = s(form, "language", 40)
    f.source = s(form, "source", 40)
    f.referred_by = s(form, "referred_by", 200)
    st = s(form, "status", 20)
    if st in FAMILY_STATUSES:
        f.status = st
    f.rate = num(form, "rate")
    f.rules_signed = d(form, "rules_signed")
    f.notes = s(form, "notes", 5000)


@app.post("/familias/nueva")
async def family_new(request: Request):
    require_login(request)
    form = await form_checked(request)
    db = SessionLocal()
    try:
        f = Family(parent_name="")
        _family_fields(f, form)
        db.add(f)
        db.flush()
        name = s(form, "child_name", 200)
        if name:
            db.add(Child(family_id=f.id, name=name, birthdate=d(form, "child_birthdate")))
        db.commit()
        flash(request, f"Familia de {f.parent_name} registrada.")
        return RedirectResponse(f"/familias/{f.id}", 303)
    finally:
        db.close()


def _get_family(db, fid: int) -> Family:
    f = db.scalar(select(Family).options(selectinload(Family.children).selectinload(Child.assessments),
                                         selectinload(Family.payments)).where(Family.id == fid))
    if not f:
        raise HTTPException(404, "No encontré esa familia.")
    return f


@app.get("/familias/{fid}", response_class=HTMLResponse)
def family_page(request: Request, fid: int):
    require_login(request)
    db = SessionLocal()
    try:
        f = _get_family(db, fid)
        if f.is_new:
            f.is_new = False
            db.commit()
        child_ids = [c.id for c in f.children]
        lessons = []
        if child_ids:
            lessons = db.scalars(select(Lesson).options(selectinload(Lesson.attendees).selectinload(Attendee.child))
                                 .join(Attendee).where(Attendee.child_id.in_(child_ids))
                                 .order_by(Lesson.day.desc(), Lesson.start.desc()).limit(40)).unique().all()
        prefs = get_setting(db, "tut_prefs")
        portal_url = (base_url(request) + "/p/" + f.portal_token) if f.portal_token else ""
        share = ""
        if portal_url:
            share = wa_link(f.phone, f"Hola {f.parent_name}, aquí puede ver las clases, el progreso y los pagos de su "
                                     f"niño: {portal_url}  (Es privado, por favor no lo comparta.) — Josefina")
        return render(request, "family.html", f=f, lessons=lessons, balance=fam_balance(db, f),
                      statuses=FAMILY_STATUSES, sources=SOURCES, child_ids=child_ids, portal_url=portal_url,
                      share=share, prefs=prefs)
    finally:
        db.close()


@app.post("/familias/{fid}")
async def family_edit(request: Request, fid: int):
    require_login(request)
    form = await form_checked(request)
    db = SessionLocal()
    try:
        f = _get_family(db, fid)
        _family_fields(f, form)
        db.commit()
        flash(request, "Datos guardados.")
        return RedirectResponse(f"/familias/{fid}", 303)
    finally:
        db.close()


@app.post("/familias/{fid}/estado")
async def family_status(request: Request, fid: int):
    require_login(request)
    form = await form_checked(request)
    db = SessionLocal()
    try:
        f = _get_family(db, fid)
        st = s(form, "status", 20)
        if st in FAMILY_STATUSES:
            f.status = st
            db.commit()
        return RedirectResponse(f"/familias/{fid}", 303)
    finally:
        db.close()


@app.post("/familias/{fid}/borrar")
async def family_delete(request: Request, fid: int):
    require_login(request)
    await form_checked(request)
    db = SessionLocal()
    try:
        f = _get_family(db, fid)
        db.delete(f)
        db.commit()
        flash(request, "Familia borrada.")
        return RedirectResponse("/familias", 303)
    finally:
        db.close()


@app.post("/familias/{fid}/pagos")
async def payment_new(request: Request, fid: int):
    require_login(request)
    form = await form_checked(request)
    db = SessionLocal()
    try:
        _get_family(db, fid)
        amount = num(form, "amount")
        if not amount or amount <= 0:
            flash(request, "Escribe la cantidad que te pagaron.", "error")
        else:
            db.add(Payment(family_id=fid, amount=amount, paid_on=d(form, "paid_on") or today(),
                           method=s(form, "method", 30) or "Zelle", note=s(form, "note", 300)))
            db.commit()
            prefs = get_setting(db, "tut_prefs")
            flash(request, f"Pago de {money(amount)} anotado. Guarda {money(amount * float(prefs['tax_pct']) / 100)} "
                           f"para impuestos.")
        back = s(form, "back", 100)
        return RedirectResponse(back if back.startswith("/") else f"/familias/{fid}", 303)
    finally:
        db.close()


@app.post("/pagos/{pid}/borrar")
async def payment_delete(request: Request, pid: int):
    require_login(request)
    await form_checked(request)
    db = SessionLocal()
    try:
        p = db.get(Payment, pid)
        if not p:
            raise HTTPException(404)
        fid = p.family_id
        db.delete(p)
        db.commit()
        flash(request, "Pago borrado.")
        return RedirectResponse(f"/familias/{fid}", 303)
    finally:
        db.close()


# ---------------- Niños ----------------

def _child_fields(c: Child, form) -> None:
    c.name = s(form, "name", 200) or c.name or "Sin nombre"
    c.birthdate = d(form, "birthdate")
    c.school = s(form, "school", 200)
    prog = s(form, "program", 40)
    c.program = prog if prog in PROGRAMS else ""
    c.allergies = s(form, "allergies", 300)
    c.emergency = s(form, "emergency", 300)
    c.pickup = s(form, "pickup", 300)
    c.photos_ok = bool(form.get("photos_ok"))
    c.goals = s(form, "goals", 3000)
    c.active = not form.get("inactive")


def suggest_program(c: Child) -> str:
    age = c.age()
    if age is None:
        return ""
    return "exploradores" if age <= 3 else ("kinder" if age == 4 else "lectores")


@app.post("/familias/{fid}/ninos")
async def child_new(request: Request, fid: int):
    require_login(request)
    form = await form_checked(request)
    db = SessionLocal()
    try:
        _get_family(db, fid)
        c = Child(family_id=fid, name="")
        _child_fields(c, form)
        if not c.program:
            c.program = suggest_program(c)
        db.add(c)
        db.commit()
        flash(request, f"{c.name} agregado.")
        return RedirectResponse(f"/ninos/{c.id}", 303)
    finally:
        db.close()


def _get_child(db, cid: int) -> Child:
    c = db.scalar(select(Child).options(selectinload(Child.assessments), selectinload(Child.family))
                  .where(Child.id == cid))
    if not c:
        raise HTTPException(404, "No encontré a ese niño.")
    return c


@app.get("/ninos/{cid}", response_class=HTMLResponse)
def child_page(request: Request, cid: int):
    require_login(request)
    db = SessionLocal()
    try:
        c = _get_child(db, cid)
        lessons = db.scalars(select(Lesson).join(Attendee).where(Attendee.child_id == cid)
                             .order_by(Lesson.day.desc(), Lesson.start.desc()).limit(60)).unique().all()
        given = [l for l in lessons if l.status == "dada"]
        return render(request, "child.html", c=c, lessons=lessons, given=given, skills=SKILLS)
    finally:
        db.close()


@app.post("/ninos/{cid}")
async def child_edit(request: Request, cid: int):
    require_login(request)
    form = await form_checked(request)
    db = SessionLocal()
    try:
        c = _get_child(db, cid)
        _child_fields(c, form)
        db.commit()
        flash(request, "Datos guardados.")
        return RedirectResponse(f"/ninos/{cid}", 303)
    finally:
        db.close()


@app.post("/ninos/{cid}/borrar")
async def child_delete(request: Request, cid: int):
    require_login(request)
    await form_checked(request)
    db = SessionLocal()
    try:
        c = _get_child(db, cid)
        fid = c.family_id
        db.delete(c)
        db.commit()
        flash(request, "Niño borrado.")
        return RedirectResponse(f"/familias/{fid}", 303)
    finally:
        db.close()


@app.post("/ninos/{cid}/evaluacion")
async def assessment_new(request: Request, cid: int):
    require_login(request)
    form = await form_checked(request)
    db = SessionLocal()
    try:
        _get_child(db, cid)
        skills = {}
        for key, _ in SKILLS:
            v = s(form, "sk_" + key, 2)
            if v in ("0", "1", "2"):
                skills[key] = int(v)
        db.add(Assessment(child_id=cid, done_on=d(form, "done_on") or today(), skills=skills,
                          notes=s(form, "notes", 3000)))
        db.commit()
        flash(request, "Evaluación guardada. La próxima toca en 6 semanas.")
        return RedirectResponse(f"/ninos/{cid}#progreso", 303)
    finally:
        db.close()


@app.post("/evaluaciones/{aid}/borrar")
async def assessment_delete(request: Request, aid: int):
    require_login(request)
    await form_checked(request)
    db = SessionLocal()
    try:
        a = db.get(Assessment, aid)
        if not a:
            raise HTTPException(404)
        cid = a.child_id
        db.delete(a)
        db.commit()
        return RedirectResponse(f"/ninos/{cid}#progreso", 303)
    finally:
        db.close()


# ---------------- Clases ----------------

def _kids_for_select(db):
    return db.scalars(select(Child).join(Family).options(selectinload(Child.family))
                      .where(Child.active.is_(True), Family.status.in_(["interesada", "evaluacion", "activa"]))
                      .order_by(Child.name)).all()


@app.get("/clases", response_class=HTMLResponse)
def lessons_page(request: Request, semana: str = "", nino: int = 0):
    require_login(request)
    db = SessionLocal()
    try:
        try:
            ws = week_start(date.fromisoformat(semana)) if semana else week_start(today())
        except ValueError:
            ws = week_start(today())
        lessons = db.scalars(select(Lesson).options(selectinload(Lesson.attendees).selectinload(Attendee.child))
                             .where(Lesson.day >= ws, Lesson.day < ws + timedelta(days=7))
                             .order_by(Lesson.day, Lesson.start)).all()
        days = [(ws + timedelta(days=i), [l for l in lessons if l.day == ws + timedelta(days=i)]) for i in range(7)]
        week_total = sum(float(a.charge or 0) for l in lessons if l.status in ("programada", "dada", "tarde")
                         for a in l.attendees)
        hours = sum(l.minutes for l in lessons if l.status in ("programada", "dada")) / 60
        return render(request, "lessons.html", days=days, ws=ws, prev=ws - timedelta(days=7),
                      next=ws + timedelta(days=7), kids=_kids_for_select(db), week_total=week_total, hours=hours,
                      pre_child=nino)
    finally:
        db.close()


def _lesson_from_form(form):
    day = d(form, "day")
    start = s(form, "start", 5)
    minutes = int(num(form, "minutes", 60) or 60)
    place = s(form, "place", 20)
    place = place if place in PLACES else "familia"
    kid_ids = []
    for k in ("child1", "child2"):
        v = s(form, k, 10)
        if v.isdigit() and int(v) not in kid_ids:
            kid_ids.append(int(v))
    return day, start, minutes, place, kid_ids


def _apply_lesson(db, l: Lesson, form, day, start, minutes, place, kid_ids) -> None:
    prefs = get_setting(db, "tut_prefs")
    l.day, l.start, l.minutes, l.place = day, start, minutes, place
    prog = s(form, "program", 40)
    l.topic = s(form, "topic", 300)
    kids = db.scalars(select(Child).options(selectinload(Child.family)).where(Child.id.in_(kid_ids))).all()
    by_id = {k.id: k for k in kids}
    if prog in PROGRAMS:
        l.program = prog
    elif kids and kids[0].program:
        l.program = kids[0].program
    custom = num(form, "charge")
    old = {a.child_id: a for a in l.attendees}
    l.attendees = []
    db.flush()
    total = 0.0
    for kid in kid_ids:
        k = by_id.get(kid)
        if not k:
            continue
        if custom is not None:
            ch = custom
        elif kid in old and form.get("keep_charge") and len(old) == len(kid_ids):
            ch = float(old[kid].charge)
        else:
            ch = default_charge(prefs, k.family, minutes, len(kid_ids))
        l.attendees.append(Attendee(child_id=kid, charge=ch))
        total += ch
    l.price = total


@app.post("/clases/nueva")
async def lesson_new(request: Request):
    require_login(request)
    form = await form_checked(request)
    db = SessionLocal()
    try:
        day, start, minutes, place, kid_ids = _lesson_from_form(form)
        if not day or not start:
            flash(request, "Elige el día y la hora.", "error")
            return RedirectResponse("/clases", 303)
        repeat = int(num(form, "repeat", 1) or 1)
        repeat = max(1, min(repeat, 12))
        made, skipped = 0, []
        for i in range(repeat):
            dd = day + timedelta(days=7 * i)
            errors, warns = check_lesson(db, dd, start, minutes, place, kid_ids)
            if errors:
                skipped.append(f"{dd.strftime('%d/%m')}: " + " ".join(errors))
                continue
            l = Lesson(day=dd, start=start, minutes=minutes, place=place, status="programada")
            db.add(l)
            db.flush()
            _apply_lesson(db, l, form, dd, start, minutes, place, kid_ids)
            db.commit()
            made += 1
            for w in warns if i == 0 else []:
                flash(request, w, "warn")
        if made:
            flash(request, f"{made} clase(s) agregada(s)." if made > 1 else "Clase agregada.")
        for sk in skipped:
            flash(request, "No se guardó " + sk, "error")
        return RedirectResponse(f"/clases?semana={day.isoformat()}", 303)
    finally:
        db.close()


def _get_lesson(db, lid: int) -> Lesson:
    l = db.scalar(select(Lesson).options(selectinload(Lesson.attendees).selectinload(Attendee.child)
                                         .selectinload(Child.family)).where(Lesson.id == lid))
    if not l:
        raise HTTPException(404, "No encontré esa clase.")
    return l


@app.get("/clases/{lid}", response_class=HTMLResponse)
def lesson_page(request: Request, lid: int):
    require_login(request)
    db = SessionLocal()
    try:
        l = _get_lesson(db, lid)
        return render(request, "lesson.html", l=l, kids=_kids_for_select(db), statuses=SESSION_STATUSES)
    finally:
        db.close()


@app.post("/clases/{lid}")
async def lesson_edit(request: Request, lid: int):
    require_login(request)
    form = await form_checked(request)
    db = SessionLocal()
    try:
        l = _get_lesson(db, lid)
        day, start, minutes, place, kid_ids = _lesson_from_form(form)
        if not day or not start:
            flash(request, "Elige el día y la hora.", "error")
            return RedirectResponse(f"/clases/{lid}", 303)
        new_status = s(form, "status", 20)
        errors, warns = check_lesson(db, day, start, minutes, place, kid_ids, lesson_id=lid)
        if errors and new_status in ("programada", "dada"):
            for e in errors:
                flash(request, e, "error")
            return RedirectResponse(f"/clases/{lid}", 303)
        _apply_lesson(db, l, form, day, start, minutes, place, kid_ids)
        if new_status in SESSION_STATUSES:
            l.status = new_status
        l.notes = s(form, "notes", 5000)
        db.commit()
        for w in warns:
            flash(request, w, "warn")
        flash(request, "Clase guardada.")
        return RedirectResponse(f"/clases?semana={day.isoformat()}", 303)
    finally:
        db.close()


@app.post("/clases/{lid}/estado")
async def lesson_status(request: Request, lid: int):
    require_login(request)
    form = await form_checked(request)
    db = SessionLocal()
    try:
        l = _get_lesson(db, lid)
        st = s(form, "status", 20)
        if st in SESSION_STATUSES:
            l.status = st
            db.commit()
            flash(request, f"Clase marcada: {SESSION_LABELS[st]}.")
        back = s(form, "back", 100)
        return RedirectResponse(back if back.startswith("/") else "/clases", 303)
    finally:
        db.close()


@app.post("/clases/{lid}/borrar")
async def lesson_delete(request: Request, lid: int):
    require_login(request)
    await form_checked(request)
    db = SessionLocal()
    try:
        l = _get_lesson(db, lid)
        day = l.day
        db.delete(l)
        db.commit()
        flash(request, "Clase borrada.")
        return RedirectResponse(f"/clases?semana={day.isoformat()}", 303)
    finally:
        db.close()


# ---------------- Dinero ----------------

@app.get("/dinero", response_class=HTMLResponse)
def money_page(request: Request, mes: str = ""):
    require_login(request)
    db = SessionLocal()
    try:
        prefs = get_setting(db, "tut_prefs")
        t = today()
        try:
            m0 = date.fromisoformat(mes + "-01") if mes else t.replace(day=1)
        except ValueError:
            m0 = t.replace(day=1)
        m1 = (m0 + timedelta(days=32)).replace(day=1)
        prev = (m0 - timedelta(days=1)).replace(day=1)
        pays = db.scalars(select(Payment).options(selectinload(Payment.family))
                          .where(Payment.paid_on >= m0, Payment.paid_on < m1)
                          .order_by(Payment.paid_on.desc())).all()
        received = sum(float(p.amount) for p in pays)
        lessons = db.scalars(select(Lesson).options(selectinload(Lesson.attendees))
                             .where(Lesson.day >= m0, Lesson.day < m1)).all()
        earned = sum(float(a.charge) for l in lessons if l.status in ("dada", "tarde") for a in l.attendees)
        hours = sum(l.minutes for l in lessons if l.status == "dada") / 60
        y0 = date(m0.year, 1, 1)
        year_received = sum(float(p.amount) for p in db.scalars(
            select(Payment).where(Payment.paid_on >= y0, Payment.paid_on < date(m0.year + 1, 1, 1))).all())
        fams = db.scalars(select(Family).options(selectinload(Family.children), selectinload(Family.payments))).all()
        balances = sorted([(f, fam_balance(db, f)) for f in fams], key=lambda x: -x[1])
        balances = [(f, b) for f, b in balances if abs(b) > 0.005]
        tax = float(prefs["tax_pct"]) / 100
        return render(request, "money.html", pays=pays, received=received, earned=earned, hours=hours,
                      tax_amt=received * tax, year_received=year_received, year_tax=year_received * tax,
                      balances=balances, m0=m0, prev=prev, next=m1, prefs=prefs, fams=fams,
                      per_hour=(earned / hours) if hours else 0)
    finally:
        db.close()


# ---------------- Materiales ----------------

@app.get("/materiales", response_class=HTMLResponse)
def materials(request: Request):
    require_login(request)
    db = SessionLocal()
    try:
        return render(request, "materials.html", prefs=get_setting(db, "tut_prefs"), site=base_url(request))
    finally:
        db.close()


@app.get("/materiales/volante", response_class=HTMLResponse)
def flyer(request: Request):
    require_login(request)
    db = SessionLocal()
    try:
        return render(request, "flyer.html", prefs=get_setting(db, "tut_prefs"))
    finally:
        db.close()


@app.get("/materiales/inscripcion", response_class=HTMLResponse)
def enrollment(request: Request, nino: int = 0):
    require_login(request)
    db = SessionLocal()
    try:
        c = _get_child(db, nino) if nino else None
        return render(request, "enroll.html", prefs=get_setting(db, "tut_prefs"), c=c)
    finally:
        db.close()


@app.get("/clases/{lid}/nota", response_class=HTMLResponse)
def parent_note(request: Request, lid: int):
    require_login(request)
    db = SessionLocal()
    try:
        l = _get_lesson(db, lid)
        return render(request, "note.html", l=l, prefs=get_setting(db, "tut_prefs"))
    finally:
        db.close()


# ---------------- Ajustes ----------------

@app.get("/ajustes", response_class=HTMLResponse)
def settings_page(request: Request):
    require_login(request)
    db = SessionLocal()
    try:
        return render(request, "settings.html", prefs=get_setting(db, "tut_prefs"))
    finally:
        db.close()


@app.post("/ajustes")
async def settings_save(request: Request):
    require_login(request)
    form = await form_checked(request)
    db = SessionLocal()
    try:
        p = get_setting(db, "tut_prefs")
        for k in ("rate_hour", "rate_45", "rate_pair_child", "package_8", "tax_pct", "goal_families",
                  "own_kids_under12"):
            v = num(form, k)
            if v is not None and v >= 0:
                p[k] = int(v) if float(v).is_integer() else v
        p["business_name"] = s(form, "business_name", 120) or p["business_name"]
        p["phone"] = s(form, "phone", 60)
        p["email"] = s(form, "email", 200)
        p["home_license"] = bool(form.get("home_license"))
        set_setting(db, "tut_prefs", p)
        flash(request, "Ajustes guardados.")
        return RedirectResponse("/ajustes", 303)
    finally:
        db.close()


@app.post("/ajustes/password")
async def change_password(request: Request):
    require_login(request)
    form = await form_checked(request)
    db = SessionLocal()
    try:
        auth = get_setting(db, "auth") or {}
        cur = str(form.get("current", "")).encode()
        if not auth.get("hash") or not bcrypt.checkpw(cur, auth["hash"].encode()):
            flash(request, "La contraseña actual no es correcta.", "error")
            return RedirectResponse("/ajustes", 303)
        p1, p2 = str(form.get("password", "")), str(form.get("password2", ""))
        if len(p1) < 10 or p1 != p2:
            flash(request, "La nueva contraseña debe tener al menos 10 caracteres y coincidir.", "error")
            return RedirectResponse("/ajustes", 303)
        version = secrets.token_hex(8)
        set_setting(db, "auth", {**auth, "hash": bcrypt.hashpw(p1.encode(), bcrypt.gensalt(12)).decode(),
                                 "version": version})
        request.session["pv"] = version
        flash(request, "Contraseña cambiada (también cambia en Mi Búsqueda).")
        return RedirectResponse("/ajustes", 303)
    finally:
        db.close()


# ================= Parte pública (lo que ven los padres) =================

from urllib.parse import quote  # noqa: E402

from .public_text import RULES, SKILLS_EN, T  # noqa: E402

_requests: dict[str, list[float]] = defaultdict(list)


def base_url(request: Request) -> str:
    return (config.APP_URL or str(request.base_url)).rstrip("/")


def wa_link(phone: str, text: str) -> str:
    digits = "".join(ch for ch in (phone or "") if ch.isdigit())
    if len(digits) == 10:
        digits = "1" + digits
    return f"https://wa.me/{digits}?text={quote(text)}" if digits else f"https://wa.me/?text={quote(text)}"


def pick_lang(request: Request, lang: str) -> str:
    if lang in T:
        request.session["lang"] = lang
        return lang
    saved = request.session.get("lang")
    if saved in T:
        return saved
    accept = request.headers.get("accept-language", "").lower()
    return "en" if accept.startswith("en") else "es"


def render_public(request: Request, name: str, lang: str, **ctx) -> HTMLResponse:
    db = SessionLocal()
    try:
        prefs = get_setting(db, "tut_prefs")
    finally:
        db.close()
    t = T[lang]
    ctx.update(request=request, csrf=csrf_token(request), lang=lang, t=t, prefs=prefs, rules=RULES[lang],
               wa=wa_link(prefs.get("phone", ""), t["wa_hello"]) if prefs.get("phone") else "",
               money=money, today=today(), flashes=request.session.pop("flash", []))
    resp = templates.TemplateResponse(request, name, ctx)
    return resp


def public_home(request: Request, lang: str = "") -> HTMLResponse:
    lang = pick_lang(request, lang)
    form = request.session.pop("form", {})
    return render_public(request, "public/home.html", lang, form=form)


@app.post("/solicitud")
async def public_request(request: Request):
    form = await form_checked(request)
    lang = pick_lang(request, "")
    t = T[lang]
    if s(form, "website", 100):  # trampa para robots: las personas no ven este campo
        return RedirectResponse("/gracias", 303)
    ip = client_ip(request)
    now = time.time()
    _requests[ip] = [x for x in _requests[ip] if now - x < 3600]
    keep = {k: s(form, k, 500) for k in ("parent_name", "phone", "email", "child_name", "birthdate", "language",
                                         "place", "when", "message")}
    if len(_requests[ip]) >= 5:
        flash(request, t["err_many"], "error")
        return RedirectResponse("/#pedir", 303)
    if not keep["parent_name"] or not keep["phone"] or not keep["child_name"]:
        request.session["form"] = keep
        flash(request, t["err_fields"], "error")
        return RedirectResponse("/#pedir", 303)
    if not form.get("consent"):
        request.session["form"] = keep
        flash(request, t["err_consent"], "error")
        return RedirectResponse("/#pedir", 303)
    _requests[ip].append(now)
    bd = d(form, "birthdate")
    if bd and not (today().year - 12 <= bd.year <= today().year):
        bd = None
    notes = "\n".join(x for x in [
        "Solicitud desde la página web (" + ("inglés" if lang == "en" else "español") + ").",
        f"Idioma de las clases: {keep['language']}" if keep["language"] else "",
        f"Lugar preferido: {keep['place']}" if keep["place"] else "",
        f"Días y horas: {keep['when']}" if keep["when"] else "",
        f"Mensaje: {keep['message']}" if keep["message"] else "",
    ] if x)
    db = SessionLocal()
    try:
        f = Family(parent_name=keep["parent_name"][:200], phone=keep["phone"][:60], email=keep["email"][:200],
                   language="Inglés" if lang == "en" else "Español", source="Página web", status="interesada",
                   notes=notes, is_new=True)
        db.add(f)
        db.flush()
        c = Child(family_id=f.id, name=keep["child_name"][:200], birthdate=bd)
        c.program = suggest_program(c)
        db.add(c)
        db.commit()
    finally:
        db.close()
    return RedirectResponse("/gracias", 303)


@app.get("/gracias", response_class=HTMLResponse)
def public_thanks(request: Request):
    return render_public(request, "public/thanks.html", pick_lang(request, ""))


@app.get("/p/{token}", response_class=HTMLResponse)
def portal(request: Request, token: str, lang: str = ""):
    if len(token) < 20:
        raise HTTPException(404, "Enlace no válido.")
    db = SessionLocal()
    try:
        f = db.scalar(select(Family).options(selectinload(Family.children).selectinload(Child.assessments),
                                             selectinload(Family.payments)).where(Family.portal_token == token))
        if not f or not hmac.compare_digest(f.portal_token or "", token):
            raise HTTPException(404, "Este enlace ya no funciona. Pídele uno nuevo a Josefina.")
        if not lang:
            lang = "en" if f.language.lower().startswith(("ingl", "engl")) else "es"
        lang = pick_lang(request, lang)
        ids = [c.id for c in f.children]
        t0 = today()
        upcoming, given = [], []
        if ids:
            q = select(Lesson).options(selectinload(Lesson.attendees).selectinload(Attendee.child)).join(Attendee) \
                .where(Attendee.child_id.in_(ids))
            upcoming = db.scalars(q.where(Lesson.day >= t0, Lesson.status == "programada")
                                  .order_by(Lesson.day, Lesson.start).limit(12)).unique().all()
            given = db.scalars(q.where(Lesson.status == "dada").order_by(Lesson.day.desc()).limit(12)).unique().all()
        skill_names = SKILLS_EN if lang == "en" else dict(SKILLS)
        return render_public(request, "public/portal.html", lang, f=f, upcoming=upcoming, given=given, ids=ids,
                             balance=fam_balance(db, f), skill_names=skill_names, token=token)
    finally:
        db.close()


@app.post("/familias/{fid}/portal")
async def portal_make(request: Request, fid: int):
    require_login(request)
    form = await form_checked(request)
    db = SessionLocal()
    try:
        f = _get_family(db, fid)
        f.portal_token = None if form.get("off") else secrets.token_urlsafe(24)
        db.commit()
        flash(request, "Enlace del portal apagado." if form.get("off") else
              "Enlace nuevo listo. Si había uno anterior, ya no funciona.")
        return RedirectResponse(f"/familias/{fid}#portal", 303)
    finally:
        db.close()
