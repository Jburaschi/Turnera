"""Datos de cada sección del panel del negocio.

Antes el panel calculaba los datos de TODAS las secciones en cada visita
(unas 60-90 consultas a la base, y en "Resumen" cargaba todos los turnos
históricos de cada prestación en memoria). Ahora cada sección tiene su
función y solo se calcula la que se está mirando.

Cada función recibe la empresa y devuelve un dict con las variables que usa
su plantilla en templates/admin/sections/<sección>.html.
"""
from __future__ import annotations

import calendar
from datetime import datetime, time, timedelta

from flask import request, url_for
from sqlalchemy import func
from sqlalchemy.orm import joinedload, selectinload

from ...extensions import db
from ...models import (
    WEEKDAY_LABELS, Appointment, BlockedPeriod, Customer, Employee, PlanRequest, Service)
from ...plans import PLANS, REQUEST_CANCEL, REQUEST_CHANGE
from ...services.google_calendar import company_has_google_plan
from ...services.holidays_ar import upcoming_holidays
from ...timeutils import now_ar, parse_iso_date, today_ar
from .helpers import (
    ADMIN_SECTIONS, MONTH_LABELS, STATUS_OPTIONS, _company_categories, build_agenda_query,
    build_recent_activity, get_plan_state, month_range, pct_change,
)

CUSTOMERS_PAGE_SIZE = 10
PAYMENTS_PAGE_SIZE = 10
SERVICE_PALETTE = ['#3654f0', '#7c3aed', '#c98a1e', '#16a34a', '#ec4899', '#0891b2', '#dc2626']

# Turno con todo lo que muestran las listas (cliente, prestación y profesional),
# en la misma consulta: evita una consulta extra por cada fila.
_AP_FULL = (joinedload(Appointment.customer), joinedload(Appointment.service), joinedload(Appointment.employee))


def _day_bounds(day):
    return datetime.combine(day, time.min), datetime.combine(day, time.max)


def _employees_with_services(company):
    return (Employee.query.filter_by(company_id=company.id)
            .options(selectinload(Employee.services), selectinload(Employee.schedules))
            .order_by(Employee.id).all())


# ── Común a todas las secciones (barra lateral, barra superior y scripts) ──────
def common_context(company, section):
    employees = _employees_with_services(company)
    services = Service.query.filter_by(company_id=company.id).order_by(Service.id).all()
    employees_by_service = {
        srv.id: [{'id': e.id, 'name': e.name} for e in employees if e.active and srv in e.services]
        for srv in services
    }
    return dict(
        company=company, active_section=section, sections=ADMIN_SECTIONS,
        plan_state=get_plan_state(company), plans=PLANS,
        recent_activity=build_recent_activity(company),
        employees_by_service=employees_by_service,
        manual_employee_id=request.args.get('manual_employee_id', type=int),
        weekday_labels=WEEKDAY_LABELS, month_labels=MONTH_LABELS,
        status_options=STATUS_OPTIONS, timedelta=timedelta,
    )


# ── Resumen ───────────────────────────────────────────────────────────────────
def overview_context(company):
    today = today_ar()
    cid = company.id
    live = ['BOOKED', 'DONE']

    def count_appointments(start, end, statuses):
        return Appointment.query.filter(
            Appointment.company_id == cid, Appointment.status.in_(statuses),
            Appointment.start_dt >= start, Appointment.start_dt < end).count()

    def count_new_customers(start, end):
        return Customer.query.filter(Customer.company_id == cid,
                                     Customer.created_at >= start, Customer.created_at < end).count()

    def revenue(start, end):
        total = (db.session.query(func.coalesce(func.sum(Service.price), 0))
                 .join(Appointment, Appointment.service_id == Service.id)
                 .filter(Appointment.company_id == cid, Appointment.status.in_(live),
                         Appointment.start_dt >= start, Appointment.start_dt < end).scalar())
        return float(total or 0)

    day_start, day_end = _day_bounds(today)
    today_count = Appointment.query.filter(
        Appointment.company_id == cid, Appointment.status == 'BOOKED',
        Appointment.start_dt >= day_start, Appointment.start_dt <= day_end).count()

    week_start = datetime.combine(today - timedelta(days=today.weekday()), time.min)
    week_end, prev_week_start = week_start + timedelta(days=7), week_start - timedelta(days=7)
    week_count = count_appointments(week_start, week_end, live)
    prev_week_count = count_appointments(prev_week_start, week_start, live)
    new_customers_week = count_new_customers(week_start, week_end)
    prev_new_customers_week = count_new_customers(prev_week_start, week_start)

    ms, nm = month_range(today)
    ms_dt, nm_dt = datetime.combine(ms, time.min), datetime.combine(nm, time.min)
    prev_ms_dt = datetime.combine((ms - timedelta(days=1)).replace(day=1), time.min)
    revenue_month = revenue(ms_dt, nm_dt)
    revenue_prev_month = revenue(prev_ms_dt, ms_dt)

    upcoming = (Appointment.query.options(*_AP_FULL)
                .filter(Appointment.company_id == cid, Appointment.start_dt >= now_ar(),
                        Appointment.status == 'BOOKED')
                .order_by(Appointment.start_dt.asc()).limit(8).all())

    # Prestaciones más reservadas: se cuentan en la base (antes se cargaban en
    # memoria todos los turnos de cada prestación).
    services = Service.query.filter_by(company_id=cid).options(selectinload(Service.employees)).order_by(Service.id).all()
    booked_by_service = dict(
        db.session.query(Appointment.service_id, func.count(Appointment.id))
        .filter(Appointment.company_id == cid, Appointment.status == 'BOOKED')
        .group_by(Appointment.service_id).all())
    services_rank = sorted(services, key=lambda s: booked_by_service.get(s.id, 0), reverse=True)[:3]

    employees = _employees_with_services(company)
    active_professionals = sum(1 for e in employees if e.active)
    svcs_sin_prof = [s for s in services if not s.employees]
    profs_sin_hora = [e for e in employees if not e.schedules]
    has_services = len(services) > 0
    has_employees = active_professionals > 0
    setup_checklist = [
        dict(id='profile', title='Completá el perfil del negocio',
             desc='Descripción y dirección — aparecen en tu página pública.',
             ok=bool(company.description and company.address),
             url=url_for('admin.dashboard', slug=company.slug, section='company'), cta='Completar perfil'),
        dict(id='services', title='Creá al menos una prestación',
             desc='Las prestaciones son lo que tus clientes van a poder reservar.',
             ok=has_services,
             url=url_for('admin.dashboard', slug=company.slug, section='services'), cta='Agregar prestación'),
        dict(id='employees', title='Agregá un profesional',
             desc='Definí quién va a atender cada prestación.',
             ok=has_employees,
             url=url_for('admin.dashboard', slug=company.slug, section='professionals'), cta='Agregar profesional'),
        dict(id='link', title='Asigná prestaciones al profesional',
             desc='Cada profesional necesita tener al menos una prestación asignada.',
             ok=len(svcs_sin_prof) == 0 and has_services,
             url=url_for('admin.dashboard', slug=company.slug, section='professionals'), cta='Revisar asignaciones'),
        dict(id='schedule', title='Configurá los horarios de atención',
             desc='Sin horarios no se generan turnos disponibles.',
             ok=len(profs_sin_hora) == 0 and has_employees,
             url=url_for('admin.dashboard', slug=company.slug, section='professionals'), cta='Cargar horarios'),
    ]
    setup_progress = int(sum(1 for s in setup_checklist if s['ok']) / len(setup_checklist) * 100)

    return dict(
        stats=dict(today_appointments=today_count,
                   week_appointments=week_count, week_delta=pct_change(prev_week_count, week_count),
                   new_customers_week=new_customers_week,
                   customers_delta=pct_change(prev_new_customers_week, new_customers_week),
                   revenue_month=revenue_month, revenue_delta=pct_change(revenue_prev_month, revenue_month)),
        upcoming=upcoming,
        services_rank=services_rank, services_rank_counts=booked_by_service,
        setup_checklist=setup_checklist, setup_progress=setup_progress,
        setup_complete=setup_progress == 100,
        services_without_professionals=svcs_sin_prof,
        professionals_without_services=[e for e in employees if not e.services],
        professionals_without_schedules=profs_sin_hora,
    )


# ── Agenda ────────────────────────────────────────────────────────────────────
def agenda_context(company):
    selected_day = parse_iso_date(request.args.get('day'), today_ar())
    professional_id = request.args.get('professional_id', type=int)
    service_id = request.args.get('service_id', type=int)
    status = request.args.get('status', '').strip().upper()
    search = (request.args.get('q') or request.args.get('search_customer') or '').strip().lower()
    time_range = request.args.get('time_range', '').strip().lower()

    appointments = build_agenda_query(company, selected_day, professional_id, service_id, status, search)
    # Franja horaria: mañana < 13, tarde 13-19, noche >= 19
    if time_range == 'morning':
        appointments = [a for a in appointments if a.start_dt.hour < 13]
    elif time_range == 'afternoon':
        appointments = [a for a in appointments if 13 <= a.start_dt.hour < 19]
    elif time_range == 'evening':
        appointments = [a for a in appointments if a.start_dt.hour >= 19]

    agenda_sorted = sorted(appointments, key=lambda a: a.start_dt)
    # Si es HOY, se separan los turnos ya pasados (se ven con un botón).
    is_today = selected_day == today_ar()
    if is_today:
        now_dt = now_ar()
        agenda_past = [a for a in agenda_sorted if a.end_dt <= now_dt]
        agenda_upcoming = [a for a in agenda_sorted if a.end_dt > now_dt]
    else:
        agenda_past, agenda_upcoming = [], agenda_sorted

    first = selected_day.replace(day=1)
    return dict(
        selected_day=selected_day, selected_professional_id=professional_id,
        selected_service_id=service_id, selected_status=status,
        search_customer=search, selected_time_range=time_range,
        agenda_sorted=agenda_sorted, agenda_past=agenda_past, agenda_upcoming=agenda_upcoming,
        agenda_past_count=len(agenda_past), agenda_is_today=is_today,
        agenda_day_counts={s: sum(1 for a in appointments if a.status == s)
                           for s in ('BOOKED', 'DONE', 'NO_SHOW', 'CANCELED')},
        mini_cal_weeks=calendar.Calendar(firstweekday=0).monthdayscalendar(selected_day.year, selected_day.month),
        mini_cal_month_label=f'{MONTH_LABELS[selected_day.month - 1]} {selected_day.year}',
        prev_month_date=first - timedelta(days=1),
        next_month_date=(selected_day.replace(day=28) + timedelta(days=7)).replace(day=1),
    )


# ── Clientes ──────────────────────────────────────────────────────────────────
def customers_context(company):
    cid = company.id
    today = today_ar()
    page = request.args.get('customers_page', 1, type=int)
    search = request.args.get('q', '').strip()

    q = Customer.query.filter_by(company_id=cid)
    if search:
        like = f'%{search}%'
        q = q.filter(db.or_(Customer.full_name.ilike(like), Customer.email.ilike(like), Customer.phone.ilike(like)))
    total = q.count()
    # El historial de cada cliente de la página se trae junto (antes, una consulta por cliente y por turno).
    customers = (q.order_by(Customer.full_name.asc())
                 .options(selectinload(Customer.appointments).joinedload(Appointment.service),
                          selectinload(Customer.appointments).joinedload(Appointment.employee))
                 .offset((page - 1) * CUSTOMERS_PAGE_SIZE).limit(CUSTOMERS_PAGE_SIZE).all())

    all_total = Customer.query.filter_by(company_id=cid).count()
    ms, nm = month_range(today)
    ms_dt, nm_dt = datetime.combine(ms, time.min), datetime.combine(nm, time.min)
    prev_ms_dt = datetime.combine((ms - timedelta(days=1)).replace(day=1), time.min)

    def new_between(start, end):
        return Customer.query.filter(Customer.company_id == cid,
                                     Customer.created_at >= start, Customer.created_at < end).count()

    new_month, new_prev_month = new_between(ms_dt, nm_dt), new_between(prev_ms_dt, ms_dt)
    cutoff_30d = datetime.combine(today, time.min) - timedelta(days=30)
    with_appts = (db.session.query(func.count(func.distinct(Appointment.customer_id)))
                  .filter(Appointment.company_id == cid, Appointment.customer_id.isnot(None),
                          Appointment.start_dt >= cutoff_30d).scalar()) or 0
    with_pct = round((with_appts / all_total) * 100) if all_total else 0
    return dict(
        customers=customers, customers_page=page, customers_total=total, customers_search=search,
        customers_pages=max(1, (total + CUSTOMERS_PAGE_SIZE - 1) // CUSTOMERS_PAGE_SIZE),
        customers_all_total=all_total, customers_new_month=new_month,
        customers_new_month_delta=pct_change(new_prev_month, new_month),
        customers_with_appts_30d=with_appts, customers_without_appts_30d=max(0, all_total - with_appts),
        with_appts_pct=with_pct, without_appts_pct=(100 - with_pct) if all_total else 0,
    )


# ── Pagos de turnos (lo que cobra el negocio a sus clientes) ───────────────────
def payments_context(company):
    cid = company.id
    ms, nm = month_range(today_ar())
    ms_dt, nm_dt = datetime.combine(ms, time.min), datetime.combine(nm, time.min)
    prev_ms_dt = datetime.combine((ms - timedelta(days=1)).replace(day=1), time.min)

    def sum_paid(status, start=None, end=None):
        q = db.session.query(func.coalesce(func.sum(Appointment.paid_amount), 0)).filter(
            Appointment.company_id == cid, Appointment.payment_status == status)
        if start: q = q.filter(Appointment.start_dt >= start)
        if end:   q = q.filter(Appointment.start_dt < end)
        return float(q.scalar() or 0)

    paid_month = sum_paid('PAID', ms_dt, nm_dt)
    page = request.args.get('payments_page', 1, type=int)
    rows_q = (Appointment.query.filter(Appointment.company_id == cid, Appointment.payment_status.isnot(None))
              .order_by(Appointment.start_dt.desc()))
    total_rows = rows_q.count()
    return dict(
        payments_paid_month=paid_month,
        payments_paid_delta=pct_change(sum_paid('PAID', prev_ms_dt, ms_dt), paid_month),
        payments_pending_total=sum_paid('PENDING'),
        payments_pending_count=Appointment.query.filter_by(company_id=cid, payment_status='PENDING').count(),
        payments_month_count=Appointment.query.filter(
            Appointment.company_id == cid, Appointment.payment_status == 'PAID',
            Appointment.start_dt >= ms_dt, Appointment.start_dt < nm_dt).count(),
        payments_total_historic=sum_paid('PAID'),
        payments_list=rows_q.options(*_AP_FULL).offset((page - 1) * PAYMENTS_PAGE_SIZE).limit(PAYMENTS_PAGE_SIZE).all(),
        payments_page=page, payments_total_rows=total_rows,
        payments_pages=max(1, (total_rows + PAYMENTS_PAGE_SIZE - 1) // PAYMENTS_PAGE_SIZE),
        unpaid_appointments=(Appointment.query.options(*_AP_FULL)
                             .filter(Appointment.company_id == cid, Appointment.payment_status.is_(None),
                                     Appointment.status.in_(['BOOKED', 'DONE']))
                             .order_by(Appointment.start_dt.desc()).limit(30).all()),
    )


# ── Bloqueos y feriados ───────────────────────────────────────────────────────
def blocked_context(company):
    block_type = request.args.get('block_type', '')
    q = BlockedPeriod.query.filter_by(company_id=company.id).options(joinedload(BlockedPeriod.employee))
    if block_type in ('vacation', 'training', 'manual', 'holiday'):
        q = q.filter_by(block_type=block_type)
    return dict(blocked_periods=q.order_by(BlockedPeriod.start_dt.desc()).all(),
                blocked_type_filter=block_type,
                upcoming_holidays=upcoming_holidays(company, today_ar()))


# ── Prestaciones ──────────────────────────────────────────────────────────────
def services_context(company):
    services = sorted(company.services, key=lambda s: s.id)
    return dict(service_color_map={s.id: s.color or SERVICE_PALETTE[i % len(SERVICE_PALETTE)]
                                   for i, s in enumerate(services)})


def company_context(company):
    return dict(company_categories=_company_categories())


def integrations_context(company):
    return dict(google_plan_enabled=company_has_google_plan(company))


def plan_context(company):
    pending = (PlanRequest.query.filter_by(company_id=company.id, status='PENDING')
               .order_by(PlanRequest.created_at.desc()).all())
    return dict(pending_plan_requests=pending,
                pending_change=next((r for r in pending if r.kind == REQUEST_CHANGE), None),
                pending_cancel=next((r for r in pending if r.kind == REQUEST_CANCEL), None))


SECTION_CONTEXT = {
    'overview': overview_context,
    'agenda': agenda_context,
    'customers': customers_context,
    'payments': payments_context,
    'blocked': blocked_context,
    'services': services_context,
    'company': company_context,
    'integrations': integrations_context,
    'plan': plan_context,
}
