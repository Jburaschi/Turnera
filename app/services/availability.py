"""Horarios libres para reservar.

Cómo se calcula: para cada profesional que hace la prestación se recorren sus
franjas de trabajo del día en pasos de SLOT_STEP_MIN y se descartan los
horarios que se superponen con un turno reservado, un bloqueo de agenda o una
reserva temporal (hold) de otra persona.

Rendimiento: los turnos, bloqueos y holds de todos los profesionales se traen
de la base en TRES consultas para todo el rango pedido (un día o un mes) y
después se cruzan en memoria. Antes se hacían tres consultas por franja, por
profesional y por día: un mes con 6 profesionales eran unas 400 consultas.
"""
from __future__ import annotations

from bisect import bisect_left
from calendar import monthrange
from collections import defaultdict
from datetime import date, datetime, timedelta

from sqlalchemy.orm import selectinload

from ..extensions import db
from ..timeutils import now_ar
from ..models import Appointment, BlockedPeriod, Employee, EmployeeSchedule, SlotHold
from .holidays_ar import is_closed_for_holiday

SLOT_STEP_MIN = 15
HOLD_MINUTES = 10


def overlaps(s1, e1, s2, e2):
    return s1 < e2 and e1 > s2


def lock_employee_for_booking(employee_id) -> None:
    """Toma un lock de fila (SELECT ... FOR UPDATE) sobre el profesional hasta el
    commit/rollback de la transacción actual. Así, dos reservas simultáneas para
    el mismo profesional se procesan de a una: la segunda espera, vuelve a
    calcular la disponibilidad y ve el turno que confirmó la primera.
    Llamarlo ANTES de verificar disponibilidad y crear/mover el turno.
    En SQLite no hay FOR UPDATE (SQLAlchemy lo omite); ahí el respaldo es el
    índice único uq_appointment_employee_start_booked."""
    Employee.query.filter_by(id=employee_id).with_for_update().first()


def has_booking_conflict(employee_id, start, end, exclude_appointment_id=None) -> bool:
    """True si el profesional ya tiene un turno BOOKED que se superpone con [start, end)."""
    q = Appointment.query.filter(
        Appointment.employee_id == employee_id,
        Appointment.status == 'BOOKED',
        Appointment.start_dt < end,
        Appointment.end_dt > start,
    )
    if exclude_appointment_id:
        q = q.filter(Appointment.id != exclude_appointment_id)
    return db.session.query(q.exists()).scalar()


# ── Ocupación: turnos, bloqueos y holds cargados de una vez ──────────────────
class Busy:
    """Intervalos ocupados de varios profesionales en un rango de fechas.

    Se arma con una consulta por tipo (turnos, holds, bloqueos) y después
    responde en memoria si un horario está libre.
    """

    def __init__(self):
        self._by_emp = defaultdict(list)   # employee_id -> [(inicio, fin)] ordenado por inicio
        self._starts = {}

    @classmethod
    def load(cls, company_id, employee_ids, start, end, exclude_session_key=None, ignore_blocks=False,
             exclude_appointment_id=None):
        busy = cls()
        ids = list(employee_ids)
        if not ids:
            return busy
        appts = (db.session.query(Appointment.employee_id, Appointment.start_dt, Appointment.end_dt)
                 .filter(Appointment.employee_id.in_(ids), Appointment.status == 'BOOKED',
                         Appointment.start_dt < end, Appointment.end_dt > start))
        if exclude_appointment_id:
            # Al mover un turno, su propio horario cuenta como libre.
            appts = appts.filter(Appointment.id != exclude_appointment_id)
        for ap in appts:
            busy._by_emp[ap.employee_id].append((ap.start_dt, ap.end_dt))

        holds = (db.session.query(SlotHold.employee_id, SlotHold.start_dt, SlotHold.end_dt)
                 .filter(SlotHold.employee_id.in_(ids), SlotHold.expires_at > datetime.utcnow(),
                         SlotHold.start_dt < end, SlotHold.end_dt > start))
        if exclude_session_key:
            holds = holds.filter(SlotHold.session_key != exclude_session_key)
        for h in holds:
            busy._by_emp[h.employee_id].append((h.start_dt, h.end_dt))

        if not ignore_blocks:
            blocks = (db.session.query(BlockedPeriod.employee_id, BlockedPeriod.start_dt, BlockedPeriod.end_dt)
                      .filter(BlockedPeriod.company_id == company_id,
                              BlockedPeriod.start_dt < end, BlockedPeriod.end_dt > start,
                              BlockedPeriod.employee_id.in_(ids) | BlockedPeriod.employee_id.is_(None)))
            for b in blocks:
                # Un bloqueo sin profesional es de todo el negocio: ocupa a todos.
                for eid in ([b.employee_id] if b.employee_id else ids):
                    busy._by_emp[eid].append((b.start_dt, b.end_dt))

        for eid, items in busy._by_emp.items():
            items.sort()
            busy._starts[eid] = [s for s, _ in items]
        return busy

    def is_free(self, employee_id, start, end) -> bool:
        items = self._by_emp.get(employee_id)
        if not items:
            return True
        # Solo pueden superponerse los intervalos que empiezan antes de `end`.
        hi = bisect_left(self._starts[employee_id], end)
        return not any(e > start for _, e in items[:hi])


def _load_employees(company, service, employee_id=None):
    """Profesionales activos que hacen la prestación, con horarios y servicios
    ya cargados (evita una consulta por profesional y por franja)."""
    q = (Employee.query.filter_by(company_id=company.id, active=True)
         .options(selectinload(Employee.services),
                  selectinload(Employee.schedules).selectinload(EmployeeSchedule.limited_services))
         .order_by(Employee.id))
    if employee_id:
        q = q.filter(Employee.id == employee_id)
    return [e for e in q.all() if service in e.services]


def get_candidate_employees(company, service, employee_id=None):
    return _load_employees(company, service, employee_id)


def _schedule_accepts_service(employee, schedule, service):
    if not schedule.limited_services:
        return True
    return service in schedule.limited_services


def booking_window(company, now=None):
    """(desde, hasta_dia) para la reserva ONLINE según las reglas del negocio:
    el primer horario que se puede reservar y el último día (None = sin límite)."""
    now = now or now_ar()
    cfg = company.config
    minutes = max(0, int(getattr(cfg, 'min_notice_minutes', 0) or 0)) if cfg else 0
    days = getattr(cfg, 'max_days_ahead', None) if cfg else None
    last_day = (now.date() + timedelta(days=int(days))) if days else None
    return now + timedelta(minutes=minutes), last_day


def _slots_for(employee, service, day, busy, now, ignore_past):
    results = []
    duration = timedelta(minutes=service.duration_min)
    step = timedelta(minutes=SLOT_STEP_MIN)
    weekday = day.weekday()
    for schedule in employee.schedules:
        if schedule.weekday != weekday or not _schedule_accepts_service(employee, schedule, service):
            continue
        current = datetime.combine(day, schedule.start_time)
        end_boundary = datetime.combine(day, schedule.end_time)
        while current + duration <= end_boundary:
            candidate_end = current + duration
            if (ignore_past or current >= now) and busy.is_free(employee.id, current, candidate_end):
                results.append({
                    'employee_id':   employee.id,
                    'employee_name': employee.name,
                    'start':         current,
                    'end':           candidate_end,
                })
            current += step
    return results


def _day_window(day):
    start = datetime.combine(day, datetime.min.time())
    return start, start + timedelta(days=1)


def get_employee_slots_for_day(company, employee, service, day, ignore_past=False, exclude_session_key=None,
                               ignore_blocks=False, busy=None):
    """
    ignore_past=True -> muestra todos los slots sin filtrar por hora actual.
    Usar para turnos manuales y reprogramaciones desde el panel admin.
    ignore_past=False -> comportamiento publico (filtra horarios ya pasados).
    exclude_session_key -> si se pasa, los horarios reservados temporalmente (hold)
    por esa misma sesión NO se excluyen (le siguen apareciendo a quien los está
    reservando); los hold de otras sesiones sí bloquean el horario.
    ignore_blocks=True -> ignora los bloqueos de agenda (vacaciones, capacitaciones,
    manuales). SOLO debe usarse desde el panel admin para forzar un turno de
    excepción — nunca desde la reserva pública. Los turnos ya reservados
    (Appointment) siempre siguen respetándose, eso no se puede forzar.
    busy -> ocupación ya cargada (Busy.load) para no volver a consultar la base.
    """
    # Feriado nacional: el negocio cierra, salvo que lo haya abierto desde Bloqueos.
    # Forzar desde el panel (ignore_blocks) también permite cargar turnos ese día.
    if not ignore_blocks and is_closed_for_holiday(company, day):
        return []
    earliest, last_day = booking_window(company)
    if not ignore_past and last_day and day > last_day:
        return []
    if busy is None:
        start, end = _day_window(day)
        busy = Busy.load(company.id, [employee.id], start, end, exclude_session_key, ignore_blocks)
    return _slots_for(employee, service, day, busy, earliest, ignore_past)


def get_availability_for_day(company, service, day, employee_id=None, ignore_past=False, exclude_session_key=None,
                             ignore_blocks=False, exclude_appointment_id=None):
    """exclude_appointment_id: el turno que se está moviendo (su horario cuenta como libre)."""
    if not ignore_blocks and is_closed_for_holiday(company, day):
        return []
    # Reserva online: respeta la anticipación mínima y los días máximos del negocio.
    # Desde el panel (ignore_past) no se limita.
    now, last_day = booking_window(company)
    if not ignore_past and last_day and day > last_day:
        return []
    employees = _load_employees(company, service, employee_id)
    start, end = _day_window(day)
    busy = Busy.load(company.id, [e.id for e in employees], start, end, exclude_session_key, ignore_blocks,
                     exclude_appointment_id=exclude_appointment_id)
    slots = []
    for employee in employees:
        slots.extend(_slots_for(employee, service, day, busy, now, ignore_past))
    slots.sort(key=lambda s: (s['start'], s['employee_name']))
    return slots


def availability_by_day(company, service, days, employee_id=None, ignore_past=False, ignore_blocks=False):
    """{fecha: [horarios libres]} para varios días, con una sola carga de la base
    (la misma lógica que get_availability_for_day, día por día)."""
    days = sorted(set(days))
    if not days:
        return {}
    employees = _load_employees(company, service, employee_id)
    start = datetime.combine(days[0], datetime.min.time())
    end = datetime.combine(days[-1], datetime.min.time()) + timedelta(days=1)
    busy = Busy.load(company.id, [e.id for e in employees], start, end, ignore_blocks=ignore_blocks)
    now, last_day = booking_window(company)
    out = {}
    for d in days:
        if (not ignore_past and last_day and d > last_day) or (not ignore_blocks and is_closed_for_holiday(company, d)):
            out[d] = []
            continue
        slots = []
        for e in employees:
            slots.extend(_slots_for(e, service, d, busy, now, ignore_past))
        slots.sort(key=lambda s: (s['start'], s['employee_name']))
        out[d] = slots
    return out


def get_month_summary(company, service, year, month, employee_id=None):
    """{'2026-12-01': True/False, ...}: si cada día tiene al menos un horario libre.
    Una sola carga de la base para todo el mes."""
    _, days_in_month = monthrange(year, month)
    first = date(year, month, 1)
    employees = _load_employees(company, service, employee_id)
    month_start = datetime.combine(first, datetime.min.time())
    busy = Busy.load(company.id, [e.id for e in employees], month_start,
                     month_start + timedelta(days=days_in_month))
    now, last_day = booking_window(company)
    result = {}
    for day_num in range(1, days_in_month + 1):
        d = date(year, month, day_num)
        open_day = not (last_day and d > last_day) and not is_closed_for_holiday(company, d)
        result[d.isoformat()] = open_day and any(
            _slots_for(e, service, d, busy, now, ignore_past=False) for e in employees)
    return result
