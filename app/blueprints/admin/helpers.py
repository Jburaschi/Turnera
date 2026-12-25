"""Constantes, permisos y funciones compartidas del panel del negocio."""
from __future__ import annotations
from sqlalchemy.orm import joinedload
import os
import re
from datetime import datetime, time, timedelta
from functools import wraps
from flask import abort, flash, redirect, request, url_for
from flask_login import current_user
from ...extensions import db
from ...models import (
    AdminUser, Appointment, AppointmentLog, Company, Customer, Employee, EmployeeSchedule, Service)
from ...plans import (
    FEATURE_LABELS, minimum_plan_for, plan_code, plan_limit,
)
from ...services.email_service import send_trial_warning
from ...services.storage import save_image
from ...timeutils import now_ar

from . import admin_bp


ADMIN_SECTIONS = {
    'overview': 'Resumen', 'agenda': 'Agenda', 'customers': 'Clientes',
    'professionals': 'Profesionales', 'services': 'Prestaciones', 'blocked': 'Bloqueos',
    'company': 'Perfil del negocio', 'payments': 'Pagos',
    'settings': 'Reglas de reserva', 'integrations': 'Integraciones',
    'plan': 'Mi plan',
}
STATUS_OPTIONS = ['BOOKED', 'CANCELED', 'DONE', 'NO_SHOW']
TEAM_ROLES = ('admin', 'staff')
PAGE_SIZE = 50
MONTH_LABELS = ['Enero','Febrero','Marzo','Abril','Mayo','Junio','Julio','Agosto','Septiembre','Octubre','Noviembre','Diciembre']
TRIAL_WARNING_DAYS = 7  # mostrar banner cuando faltan ≤7 días


# ── Helpers de plan ────────────────────────────────────────────────────────────

def get_plan_state(company) -> dict:
    """
    Devuelve un dict con el estado de plan de la empresa.
    Keys: blocked (bool), trial_active (bool), trial_days_left (int|None),
          trial_warning (bool), status_label (str)
    """
    now = datetime.utcnow()
    status = (company.plan_status or '').upper()

    if status == 'SUSPENDED':
        return dict(blocked=True, trial_active=False, trial_days_left=None,
                    trial_warning=False, status_label='Suspendida')

    if status == 'TRIAL':
        expires = company.trial_expires_at
        if not expires:
            # Trial sin fecha — asumimos activo (datos viejos)
            return dict(blocked=False, trial_active=True, trial_days_left=None,
                        trial_warning=False, status_label='Período de prueba')
        days_left = (expires.date() - now.date()).days
        if days_left < 0:
            return dict(blocked=True, trial_active=False, trial_days_left=0,
                        trial_warning=False, status_label='Período de prueba vencido')
        warning = days_left <= TRIAL_WARNING_DAYS
        return dict(blocked=False, trial_active=True, trial_days_left=days_left,
                    trial_warning=warning, status_label=f'Prueba — {days_left} día{"s" if days_left != 1 else ""} restante{"s" if days_left != 1 else ""}')

    # ACTIVE u otro
    return dict(blocked=False, trial_active=False, trial_days_left=None,
                trial_warning=False, status_label=company.plan_name)

def admin_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not current_user.is_authenticated or not getattr(current_user, 'is_admin', False):
            return redirect(url_for('auth.admin_login'))
        return fn(*args, **kwargs)
    return wrapper


def owner_required(fn):
    """Como admin_required, pero además exige role == 'admin' (no 'staff').
    Usar en acciones sensibles: perfil del negocio, prestaciones, profesionales,
    bloqueos, pagos, integraciones, reglas de reserva."""
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not current_user.is_authenticated or not getattr(current_user, 'is_admin', False):
            return redirect(url_for('auth.admin_login'))
        if getattr(current_user, 'role', 'admin') != 'admin':
            flash('No tenés permisos para realizar esta acción.', 'warning')
            slug = kwargs.get('slug') or (current_user.company.slug if current_user.company else None)
            return redirect(url_for('admin.dashboard', slug=slug)) if slug else abort(403)
        return fn(*args, **kwargs)
    return wrapper


def _plan_redirect(company, feature):
    """Respuesta cuando se intenta usar algo que el plan no incluye."""
    flash(f'{FEATURE_LABELS[feature]} está incluido desde el plan {minimum_plan_for(feature)}. '
          'Podés pedir el cambio desde "Mi plan".', 'warning')
    return redirect(url_for('admin.dashboard', slug=company.slug, section='plan'))


def _active_professionals(company) -> int:
    return Employee.query.filter_by(company_id=company.id, active=True).count()


def _active_users(company) -> int:
    return AdminUser.query.filter_by(company_id=company.id, active=True).count()


def _limit_reached(company, key: str, current: int) -> bool:
    limit = plan_limit(company, key)
    return limit is not None and current >= limit


def _limit_message(company, key: str) -> str:
    limit = plan_limit(company, key)
    what = ('profesional' if limit == 1 else 'profesionales') if key == 'professionals' else ('usuario' if limit == 1 else 'usuarios')
    return (f'Tu plan {plan_code(company)} incluye {limit} {what} activo{"s" if limit != 1 else ""}. '
            'Para sumar más, pedí el cambio de plan desde "Mi plan".')


@admin_bp.before_request
def check_plan_access():
    """Bloquea el panel si el plan está vencido o suspendido.
    También dispara el email de aviso cuando quedan ≤7 días de trial."""
    if not current_user.is_authenticated or not getattr(current_user, 'is_admin', False):
        return
    if request.endpoint in ('admin.plan_blocked', 'admin.static', 'admin.plan_request'):
        return
    # "Mi plan" sigue accesible con el panel bloqueado: es donde se pide activar un plan.
    if request.endpoint == 'admin.dashboard' and request.args.get('section') == 'plan':
        return
    company = Company.query.get(current_user.company_id)
    if not company:
        return
    state = get_plan_state(company)

    # Email de aviso (solo una vez, solo en requests GET para no spamear)
    if (state['trial_warning'] and
            state['trial_days_left'] is not None and
            not company.trial_warning_sent and
            request.method == 'GET'):
        try:
            admin = current_user._get_current_object()
            send_trial_warning(admin, company, state['trial_days_left'])
            company.trial_warning_sent = True
            db.session.commit()
        except Exception:
            pass

    if state['blocked']:
        return redirect(url_for('admin.plan_blocked', slug=company.slug))

def get_owned_company_or_404(slug):
    company = Company.query.filter_by(slug=slug).first()
    if not company or current_user.company_id != company.id:
        abort(404)
    return company

def _company_categories():
    from ..onboarding import CATEGORIES
    return CATEGORIES

def _calendar_email(raw):
    """Valida el mail de calendario del profesional. Devuelve (email|None, error|None)."""
    v = (raw or '').strip().lower()
    if not v:
        return None, None
    if len(v) > 160 or not re.fullmatch(r'[^@\s]+@[^@\s]+\.[^@\s]+', v):
        return None, 'El email del calendario del profesional no es válido.'
    return v, None

def _form_flag(key):
    """Checkbox ('on') o selector ('1'/'0') → bool."""
    return (request.form.get(key) or '').strip().lower() in ('on', '1', 'true', 'yes')

def parse_time_or_none(raw):
    raw = (raw or '').strip()
    try:
        return datetime.strptime(raw, '%H:%M').time() if raw else None
    except ValueError:
        return None

def parse_datetime_or_none(raw_date, raw_time):
    if not raw_date or not raw_time:
        return None
    try:
        return datetime.strptime(f'{raw_date} {raw_time}', '%Y-%m-%d %H:%M')
    except ValueError:
        return None

def parse_employee_schedule_blocks(company):
    blocks, i = [], 0
    while True:
        wd_raw = request.form.get(f'block_{i}_weekday')
        if wd_raw is None or str(wd_raw).strip() == '':
            break
        try:
            wd = int(wd_raw)
        except ValueError:
            wd = -1
        if not 0 <= wd <= 6:
            i += 1
            continue
        st   = parse_time_or_none(request.form.get(f'block_{i}_start'))
        et   = parse_time_or_none(request.form.get(f'block_{i}_end'))
        sids = {int(x) for x in request.form.getlist(f'block_{i}_service_ids') if str(x).isdigit()}
        if st and et and st < et:
            valid = {s for s in sids if Service.query.filter_by(company_id=company.id, id=s).first()}
            blocks.append((wd, st, et, valid))
        i += 1
    return blocks

def replace_employee_schedules(employee, company, blocks):
    for sch in list(employee.schedules):
        sch.limited_services.clear()
        db.session.delete(sch)
    db.session.flush()
    own = {s.id for s in employee.services}
    for wd, st, et, sids in blocks:
        sch = EmployeeSchedule(employee_id=employee.id, weekday=wd, start_time=st, end_time=et)
        db.session.add(sch)
        db.session.flush()
        # Si la franja incluye todas sus prestaciones, no se limita (así una
        # prestación que se le agregue después también vale en esta franja).
        if own and own <= set(sids):
            continue
        for sid in sids:
            svc = Service.query.filter_by(company_id=company.id, id=sid).first()
            if svc and svc in employee.services:
                sch.limited_services.append(svc)

def find_appointments_outside_schedule(employee, blocks):
    """Turnos futuros ya reservados que, con el horario NUEVO que se está por
    guardar, quedarían fuera de cualquier franja (el dueño cambió el horario
    y ese turno viejo ya no entra). No se tocan ni se cancelan solos —
    solo se devuelven para avisarle al dueño."""
    now = now_ar()
    future = Appointment.query.filter(
        Appointment.employee_id == employee.id,
        Appointment.status == 'BOOKED',
        Appointment.start_dt >= now,
    ).order_by(Appointment.start_dt).all()

    orphaned = []
    for ap in future:
        wd = ap.start_dt.weekday()
        ap_start_t = ap.start_dt.time()
        ap_end_t = ap.end_dt.time()
        covered = any(
            b_wd == wd and b_start <= ap_start_t and ap_end_t <= b_end
            for b_wd, b_start, b_end, _sids in blocks
        )
        if not covered:
            orphaned.append(ap)
    return orphaned

def month_range(day):
    ms = day.replace(day=1)
    return ms, ms.replace(year=ms.year+1, month=1) if ms.month == 12 else ms.replace(month=ms.month+1)

def pct_change(old, new):
    """None si no hay dato previo para comparar (evita mostrar variaciones inventadas)."""
    if old in (None, 0):
        return None
    return round(((new - old) / old) * 100)

def build_agenda_query(company, selected_day, professional_id, service_id, status, search_customer):
    q = Appointment.query.filter(
        Appointment.company_id == company.id,
        Appointment.start_dt >= datetime.combine(selected_day, time.min),
        Appointment.start_dt <= datetime.combine(selected_day, time.max),
    )
    if professional_id: q = q.filter(Appointment.employee_id == professional_id)
    if service_id:      q = q.filter(Appointment.service_id == service_id)
    if status:          q = q.filter(Appointment.status == status)
    apps = (q.options(joinedload(Appointment.customer), joinedload(Appointment.service),
                      joinedload(Appointment.employee))
             .order_by(Appointment.start_dt.asc()).all())
    if search_customer:
        apps = [a for a in apps if search_customer in (a.customer_display_name or '').lower()]
    return apps

def build_recent_activity(company, limit=6):
    """Combina altas de turnos, cancelaciones y clientes nuevos en una sola
    línea de tiempo real, ordenada por fecha, con texto en español."""
    items = []

    logs = (AppointmentLog.query.join(Appointment, AppointmentLog.appointment_id == Appointment.id)
            .options(joinedload(AppointmentLog.appointment).joinedload(Appointment.customer))
            .filter(Appointment.company_id == company.id,
                    AppointmentLog.action.in_(['CREATED', 'STATUS_CHANGED']))
            .order_by(AppointmentLog.created_at.desc()).limit(limit * 2).all())
    for log in logs:
        ap = log.appointment
        if not ap:
            continue
        name = ap.customer_display_name or 'Un cliente'
        if log.action == 'CREATED':
            items.append(dict(icon='calendar', ts=log.created_at,
                               title='Nuevo turno reservado',
                               sub=f'{name} · {ap.start_dt.strftime("%d/%m %H:%M")}'))
        elif log.action == 'STATUS_CHANGED' and (log.new_value or '').upper() == 'CANCELED':
            items.append(dict(icon='calendar-off', ts=log.created_at,
                               title=f'{name} canceló su turno',
                               sub=f'Turno del {ap.start_dt.strftime("%d/%m %H:%M")}'))

    new_customers = (Customer.query.filter_by(company_id=company.id)
                      .order_by(Customer.created_at.desc()).limit(limit).all())
    for c in new_customers:
        items.append(dict(icon='user-plus', ts=c.created_at,
                           title='Nuevo cliente registrado', sub=c.full_name))

    items.sort(key=lambda x: x['ts'] or datetime.min, reverse=True)
    now = datetime.utcnow()  # los ts de actividad son marcas del sistema (UTC)
    for it in items[:limit]:
        it['relative'] = humanize_delta(now - it['ts']) if it['ts'] else ''
    return items[:limit]


def humanize_delta(delta: timedelta) -> str:
    secs = int(delta.total_seconds())
    if secs < 60:
        return 'Recién'
    mins = secs // 60
    if mins < 60:
        return f'Hace {mins} min'
    hours = mins // 60
    if hours < 24:
        return f'Hace {hours} hora{"s" if hours != 1 else ""}'
    days = hours // 24
    if days < 7:
        return f'Hace {days} día{"s" if days != 1 else ""}'
    weeks = days // 7
    return f'Hace {weeks} semana{"s" if weeks != 1 else ""}'

def _save_uploaded_image(file_storage, company_id):
    """Guarda una imagen subida (png/jpg, máx 2MB) en la base o en el bucket
    (ver services/storage.py) y devuelve
    la URL pública para servirla, o None. Valida la firma real del archivo
    (magic bytes), no solo la extensión del nombre."""
    if not file_storage or not file_storage.filename:
        return None
    ext = file_storage.filename.rsplit('.', 1)[-1].lower() if '.' in file_storage.filename else ''
    if ext not in ('png', 'jpg', 'jpeg'):
        return None
    file_storage.seek(0, os.SEEK_END); size = file_storage.tell(); file_storage.seek(0)
    if size > 2 * 1024 * 1024:
        flash('La imagen supera los 2MB permitidos.', 'warning')
        return None
    header = file_storage.read(12); file_storage.seek(0)
    is_png  = header.startswith(b'\x89PNG\r\n\x1a\n')
    is_jpeg = header.startswith(b'\xff\xd8\xff')
    if not (is_png or is_jpeg):
        flash('El archivo no parece ser una imagen PNG o JPG válida.', 'warning')
        return None
    mime_type = 'image/png' if is_png else 'image/jpeg'
    # En la base o en el bucket S3/R2, según la configuración (services/storage.py).
    return save_image(company_id, mime_type, file_storage.read())
