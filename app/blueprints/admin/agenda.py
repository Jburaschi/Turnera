"""Turnos: agenda en CSV, horarios libres, turnos manuales, estados, pagos, reprogramación e historial."""
from __future__ import annotations
import calendar
import csv
import io
import secrets
from datetime import date, datetime
from flask import Response, flash, jsonify, redirect, render_template, request, url_for
from ...extensions import db
from ...models import (
    Appointment, Customer, Employee, Service)
from ...plans import (
    APPOINTMENT_PAYMENTS, AUDIT_LOG, EXPORT_CSV, plan_has,
)
from sqlalchemy.exc import IntegrityError
from ...services.availability import availability_by_day, get_availability_for_day, has_booking_conflict, lock_employee_for_booking
from ...services.email_service import send_booking_canceled, send_booking_confirmed, send_booking_rescheduled
from ...services import audit as audit_log
from ...timeutils import parse_iso_date, today_ar
from ...services.google_calendar import (
    delete_google_event_for_appointment, ensure_google_event_for_appointment,
)

from . import admin_bp
from .helpers import (
    ADMIN_SECTIONS,
    STATUS_OPTIONS,
    admin_required,
    owner_required,
    _plan_redirect,
    get_owned_company_or_404,
    build_agenda_query,
)


@admin_bp.route('/<slug>/agenda.csv')
@admin_required
def export_agenda_csv(slug):
    company      = get_owned_company_or_404(slug)
    if not plan_has(company, EXPORT_CSV):
        return _plan_redirect(company, EXPORT_CSV)
    day          = request.args.get('day')
    selected_day = parse_iso_date(day, today_ar())
    apps         = build_agenda_query(company, selected_day, request.args.get('professional_id',type=int), request.args.get('service_id',type=int), request.args.get('status','').strip().upper(), request.args.get('q','').strip().lower())
    buf = io.StringIO()
    w   = csv.writer(buf)
    w.writerow(['fecha','hora_inicio','hora_fin','cliente','telefono','servicio','profesional','estado','notas'])
    for ap in apps:
        w.writerow([ap.start_dt.strftime('%Y-%m-%d'), ap.start_dt.strftime('%H:%M'), ap.end_dt.strftime('%H:%M'),
                    ap.customer_display_name, ap.customer_display_phone,
                    ap.service.name if ap.service else '', ap.employee.name if ap.employee else '',
                    ap.status, ap.notes or ''])
    return Response(buf.getvalue(), mimetype='text/csv; charset=utf-8',
                    headers={'Content-Disposition': f'attachment; filename="agenda_{company.slug}_{selected_day.isoformat()}.csv"'})

@admin_bp.route('/<slug>/api/slots')
@admin_required
def admin_slots_api(slug):
    """JSON endpoint: devuelve horarios disponibles para alta manual de turno."""
    company = get_owned_company_or_404(slug)
    service_id  = request.args.get('service_id', type=int)
    employee_id = request.args.get('employee_id', type=int)
    day_str     = request.args.get('day', '')
    try:
        day = datetime.fromisoformat(day_str).date() if day_str else today_ar()
    except ValueError:
        day = today_ar()
    if not service_id or not employee_id:
        return jsonify([])
    service  = Service.query.filter_by(company_id=company.id, id=service_id,  active=True).first()
    employee = Employee.query.filter_by(company_id=company.id, id=employee_id, active=True).first()
    if not service or not employee or service not in employee.services:
        return jsonify([])
    ignore_blocks = request.args.get('ignore_blocks') == '1'
    # Al reprogramar: el turno que se mueve no ocupa su propio horario.
    moving_id = request.args.get('exclude_appointment_id', type=int)
    if moving_id and not Appointment.query.filter_by(company_id=company.id, id=moving_id).first():
        moving_id = None
    raw_slots = get_availability_for_day(company, service, day, employee.id, ignore_past=True,
                                         ignore_blocks=ignore_blocks, exclude_appointment_id=moving_id)
    seen, slots = set(), []
    for s in raw_slots:
        key = s['start'].isoformat()
        if key not in seen:
            seen.add(key)
            slots.append({'value': key, 'label': s['start'].strftime('%H:%M')})
    return jsonify(slots)


@admin_bp.route('/<slug>/api/slots/month')
@admin_required
def admin_month_slots_api(slug):
    """JSON: cantidad de horarios libres por día del mes, para pintar el
    calendario del alta manual de turno. {"2026-10-13": 12, ...}"""
    company = get_owned_company_or_404(slug)
    service_id  = request.args.get('service_id', type=int)
    employee_id = request.args.get('employee_id', type=int)
    year  = request.args.get('year', type=int)
    month = request.args.get('month', type=int)
    if not service_id or not employee_id or not year or not month or not (1 <= month <= 12 and 2000 <= year <= 2100):
        return jsonify({})
    service  = Service.query.filter_by(company_id=company.id, id=service_id,  active=True).first()
    employee = Employee.query.filter_by(company_id=company.id, id=employee_id, active=True).first()
    if not service or not employee or service not in employee.services:
        return jsonify({})
    ignore_blocks = request.args.get('ignore_blocks') == '1'
    today = today_ar()
    _, days_in_month = calendar.monthrange(year, month)
    worked = {sch.weekday for sch in employee.schedules}
    result, to_check = {}, []
    for n in range(1, days_in_month + 1):
        d = date(year, month, n)
        if d < today or d.weekday() not in worked:
            result[d.isoformat()] = 0     # pasado o día que no trabaja: no hace falta calcular
        else:
            to_check.append(d)
    # Todos los días del mes con una sola carga de la base (antes, una por día).
    for d, slots in availability_by_day(company, service, to_check, employee.id,
                                        ignore_past=True, ignore_blocks=ignore_blocks).items():
        result[d.isoformat()] = len({s['start'] for s in slots})
    result = dict(sorted(result.items()))
    return jsonify(result)


@admin_bp.route('/<slug>/appointments/manual', methods=['POST'])
@admin_required
def create_manual_appointment(slug):
    company=get_owned_company_or_404(slug)
    service=Service.query.filter_by(company_id=company.id,id=request.form.get('service_id',type=int),active=True).first_or_404()
    employee=Employee.query.filter_by(company_id=company.id,id=request.form.get('employee_id',type=int),active=True).first_or_404()
    if service not in employee.services:
        flash('Ese profesional no realiza la prestación elegida.','danger'); return redirect(url_for('admin.dashboard',slug=slug,section='agenda'))
    raw=request.form.get('start_dt','').strip()
    if not raw:
        flash('Seleccioná un horario válido.','danger'); return redirect(url_for('admin.dashboard',slug=slug,section='agenda'))
    try:
        start_dt=datetime.fromisoformat(raw)
    except ValueError:
        flash('Seleccioná un horario válido.','danger'); return redirect(url_for('admin.dashboard',slug=slug,section='agenda'))
    ignore_blocks = request.form.get('ignore_blocks') == '1'
    lock_employee_for_booking(employee.id)
    slots=get_availability_for_day(company,service,start_dt.date(),employee.id,ignore_past=True,ignore_blocks=ignore_blocks)
    selected=next((s for s in slots if s['start']==start_dt),None)
    if not selected:
        flash('Ese horario no está disponible.','danger')
        return redirect(url_for('admin.dashboard',slug=slug,section='agenda',day=start_dt.date().isoformat(),manual_service_id=service.id,manual_employee_id=employee.id))
    customer_id=request.form.get('customer_id',type=int); guest_name=request.form.get('guest_name','').strip()
    if not customer_id and not guest_name:
        flash('Elegí un cliente existente o completá el nombre del invitado.','danger'); return redirect(url_for('admin.dashboard',slug=slug,section='agenda'))
    override_note = ' (turno forzado, ignorando un bloqueo de agenda)' if ignore_blocks else ''
    appointment=Appointment(company=company,service=service,employee=employee,start_dt=selected['start'],end_dt=selected['end'],status='BOOKED',notes=(request.form.get('notes','').strip() or None),manage_token=secrets.token_urlsafe(24))
    if customer_id:
        appointment.customer=Customer.query.filter_by(company_id=company.id,id=customer_id).first_or_404()
    else:
        appointment.guest_name=guest_name; appointment.guest_phone=request.form.get('guest_phone','').strip() or None
        appointment.guest_email=request.form.get('guest_email','').strip() or None; appointment.guest_dni=request.form.get('guest_dni','').strip() or None
    db.session.add(appointment); db.session.flush()
    audit_log.log_created(appointment, notes=f'Alta manual desde panel{override_note}')
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        flash('Ese horario acaba de ser reservado por otra persona.','danger')
        return redirect(url_for('admin.dashboard',slug=slug,section='agenda',day=start_dt.date().isoformat()))
    ensure_google_event_for_appointment(appointment)
    send_booking_confirmed(appointment,manage_url=url_for('public.manage_appointment',slug=slug,token=appointment.manage_token,_external=True),company_url=url_for('public.company_page',slug=slug,_external=True))
    flash('Turno creado manualmente.','success')
    return redirect(url_for('admin.dashboard',slug=slug,section='agenda',day=start_dt.date().isoformat()))

@admin_bp.route('/<slug>/appointments/<int:appointment_id>/status', methods=['POST'])
@admin_required
def update_appointment_status(slug, appointment_id):
    company=get_owned_company_or_404(slug); appointment=Appointment.query.filter_by(company_id=company.id,id=appointment_id).first_or_404()
    status=request.form.get('status','').strip().upper()
    if status not in STATUS_OPTIONS:
        flash('Estado inválido.','danger'); return redirect(url_for('admin.dashboard',slug=slug,section='agenda',day=appointment.start_dt.date().isoformat()))
    old_status = appointment.status
    if status == 'BOOKED' and old_status != 'BOOKED':
        # Reactivar un turno cancelado no puede pisar otro que se reservó en ese horario.
        lock_employee_for_booking(appointment.employee_id)
        if has_booking_conflict(appointment.employee_id, appointment.start_dt, appointment.end_dt, exclude_appointment_id=appointment.id):
            flash('No se puede reactivar: ese horario ya lo ocupa otro turno.','danger')
            return redirect(url_for('admin.dashboard',slug=slug,section='agenda',day=appointment.start_dt.date().isoformat()))
    appointment.status = status
    if request.form.get('notes','').strip(): appointment.notes=request.form['notes'].strip()
    audit_log.log_status_changed(appointment, old_status, status,
                                 notes=request.form.get('notes','').strip())
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        flash('No se puede reactivar: ese horario ya lo ocupa otro turno.','danger')
        return redirect(url_for('admin.dashboard',slug=slug,section='agenda',day=appointment.start_dt.date().isoformat()))
    if status=='CANCELED':
        delete_google_event_for_appointment(appointment)
        send_booking_canceled(appointment,company_url=url_for('public.company_page',slug=slug,_external=True))
    elif status=='BOOKED':
        ensure_google_event_for_appointment(appointment)
    flash('Estado del turno actualizado.','success')
    return redirect(url_for('admin.dashboard',slug=slug,section='agenda',day=appointment.start_dt.date().isoformat()))

@admin_bp.route('/<slug>/appointments/payment', methods=['POST'])
@owner_required
def update_appointment_payment(slug):
    company=get_owned_company_or_404(slug)
    if not plan_has(company, APPOINTMENT_PAYMENTS):
        return _plan_redirect(company, APPOINTMENT_PAYMENTS)
    appointment_id = request.form.get('appointment_id', type=int)
    appointment = Appointment.query.filter_by(company_id=company.id, id=appointment_id).first_or_404()
    status = request.form.get('payment_status','').strip().upper()
    if status not in ('PAID','PENDING'):
        flash('Estado de pago inválido.','danger'); return redirect(url_for('admin.dashboard',slug=slug,section='payments'))
    appointment.payment_status = status
    appointment.payment_method = request.form.get('payment_method','').strip() or None
    amount = request.form.get('paid_amount', type=float)
    appointment.paid_amount = amount if amount is not None else (appointment.service.price if appointment.service else None)
    appointment.payment_notes = request.form.get('payment_notes','').strip() or None
    db.session.commit()
    flash('Pago actualizado.','success')
    return redirect(url_for('admin.dashboard',slug=slug,section='payments'))

@admin_bp.route('/<slug>/appointments/<int:appointment_id>/reschedule', methods=['POST'])
@admin_required
def reschedule_appointment(slug, appointment_id):
    """Mueve un turno a otro día/horario y/o a otro profesional (desde la agenda)."""
    company = get_owned_company_or_404(slug)
    appointment = Appointment.query.filter_by(company_id=company.id, id=appointment_id).first_or_404()
    back = redirect(url_for('admin.dashboard', slug=slug, section='agenda', day=appointment.start_dt.date().isoformat()))
    if appointment.status != 'BOOKED':
        flash('Solo se pueden reprogramar turnos confirmados.', 'warning'); return back
    service = Service.query.filter_by(company_id=company.id, id=request.form.get('service_id', type=int) or appointment.service_id, active=True).first_or_404()
    employee = Employee.query.filter_by(company_id=company.id, id=request.form.get('employee_id', type=int), active=True).first_or_404()
    if service not in employee.services:
        flash('El profesional no realiza esa prestación.', 'danger'); return back
    raw = request.form.get('start_dt', '').strip()
    if not raw:
        flash('Seleccioná una nueva fecha y hora.', 'danger'); return back
    try:
        start_dt = datetime.fromisoformat(raw)
    except ValueError:
        flash('Seleccioná una fecha y hora válidas.', 'danger'); return back
    ignore_blocks = request.form.get('ignore_blocks') == '1'

    lock_employee_for_booking(employee.id)
    slots = get_availability_for_day(company, service, start_dt.date(), employee.id, ignore_past=True,
                                     ignore_blocks=ignore_blocks, exclude_appointment_id=appointment.id)
    selected = next((s for s in slots if s['start'] == start_dt), None)
    if not selected:
        flash('No se pudo reprogramar: ese horario ya no está libre.', 'danger'); return back
    if selected['start'] == appointment.start_dt and employee.id == appointment.employee_id and service.id == appointment.service_id:
        flash('El turno ya está en ese horario con ese profesional.', 'info'); return back

    old_dt, old_employee = appointment.start_dt, appointment.employee
    appointment.service = service; appointment.employee = employee
    appointment.start_dt = selected['start']; appointment.end_dt = selected['end']
    appointment.reminder_sent = False      # el recordatorio vale para el horario nuevo
    note = 'Reprogramado desde el panel'
    if old_employee and old_employee.id != employee.id:
        note += f' · profesional: {old_employee.name} → {employee.name}'
    if ignore_blocks:
        note += ' · forzado sobre un bloqueo'
    audit_log.log_rescheduled(appointment, old_dt, selected['start'], notes=note)
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        flash('No se pudo reprogramar: ese horario acaba de ser reservado.', 'danger'); return back
    ensure_google_event_for_appointment(appointment)
    send_booking_rescheduled(appointment, manage_url=url_for('public.manage_appointment', slug=slug, token=appointment.manage_token, _external=True))
    flash('Turno reprogramado. Le avisamos al cliente por mail.' if (appointment.guest_email or (appointment.customer and appointment.customer.email)) else 'Turno reprogramado.', 'success')
    return redirect(url_for('admin.dashboard', slug=slug, section='agenda', day=start_dt.date().isoformat()))


# ── Historial de turno (auditoría) ────────────────────────────────────────────

@admin_bp.route('/<slug>/appointments/<int:appointment_id>/log')
@admin_required
def appointment_log(slug, appointment_id):
    company     = get_owned_company_or_404(slug)
    if not plan_has(company, AUDIT_LOG):
        return _plan_redirect(company, AUDIT_LOG)
    appointment = Appointment.query.filter_by(company_id=company.id, id=appointment_id).first_or_404()
    logs        = appointment.logs.order_by('created_at').all()
    return render_template('appointment_log.html', company=company,
                           appointment=appointment, logs=logs,
                           sections=ADMIN_SECTIONS, active_section='agenda')


@admin_bp.route('/<slug>/api/customers')
@admin_required
def admin_customers_api(slug):
    """Busca clientes del negocio para el formulario de "Nuevo turno".
    Devuelve hasta 20 resultados; pide al menos 2 letras."""
    company = get_owned_company_or_404(slug)
    q = (request.args.get('q') or '').strip()
    if len(q) < 2:
        return jsonify([])
    like = f'%{q}%'
    rows = (Customer.query.filter(Customer.company_id == company.id)
            .filter(db.or_(Customer.full_name.ilike(like), Customer.email.ilike(like),
                           Customer.phone.ilike(like), Customer.dni.ilike(like)))
            .order_by(Customer.full_name.asc()).limit(20).all())
    return jsonify([{'id': c.id, 'name': c.full_name, 'email': c.email,
                     'phone': c.phone or '', 'dni': c.dni or ''} for c in rows])
