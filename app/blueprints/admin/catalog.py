"""Prestaciones y profesionales (con sus horarios)."""
from __future__ import annotations
from flask import flash, redirect, request, url_for
from ...extensions import db
from ...models import (
    Appointment, Employee, Service)
from ...timeutils import now_ar
from ...services.google_calendar import (
    company_has_google_plan, ensure_google_event_for_appointment,
)

from . import admin_bp
from .helpers import (
    owner_required,
    _active_professionals,
    _limit_reached,
    _limit_message,
    get_owned_company_or_404,
    _calendar_email,
    _form_flag,
    parse_employee_schedule_blocks,
    replace_employee_schedules,
    find_appointments_outside_schedule,
    _save_uploaded_image,
)


@admin_bp.route('/<slug>/services', methods=['POST'])
@owner_required
def create_service(slug):
    company=get_owned_company_or_404(slug); name=request.form.get('name','').strip(); duration=request.form.get('duration_min',type=int)
    if not name or not duration or duration<=0:
        flash('Completá nombre y duración válida.','danger'); return redirect(url_for('admin.dashboard',slug=slug,section='services'))
    photo_url = _save_uploaded_image(request.files.get('photo'), company.id)
    db.session.add(Service(company=company,name=name,short_description=request.form.get('short_description','').strip() or None,long_description=request.form.get('long_description','').strip() or None,duration_min=duration,price=request.form.get('price',type=float) or 0,active='active' in request.form,color=request.form.get('color','').strip() or None,photo_url=photo_url))
    db.session.commit(); flash('Prestación creada.','success'); return redirect(url_for('admin.dashboard',slug=slug,section='services'))

@admin_bp.route('/<slug>/services/<int:service_id>/update', methods=['POST'])
@owner_required
def update_service(slug, service_id):
    company=get_owned_company_or_404(slug); service=Service.query.filter_by(company_id=company.id,id=service_id).first_or_404()
    name=request.form.get('name','').strip(); duration=request.form.get('duration_min',type=int)
    if not name or not duration or duration<=0:
        flash('Revisá nombre y duración.','danger'); return redirect(url_for('admin.dashboard',slug=slug,section='services'))
    service.name=name; service.short_description=request.form.get('short_description','').strip() or None
    service.long_description=request.form.get('long_description','').strip() or None
    service.duration_min=duration; service.price=request.form.get('price',type=float) or 0; service.active='active' in request.form
    if request.form.get('color','').strip():
        service.color = request.form.get('color').strip()
    new_photo_url = _save_uploaded_image(request.files.get('photo'), company.id)
    if new_photo_url:
        service.photo_url = new_photo_url
    elif 'remove_photo' in request.form:
        service.photo_url = None
    db.session.commit(); flash('Prestación actualizada.','success'); return redirect(url_for('admin.dashboard',slug=slug,section='services'))

@admin_bp.route('/<slug>/services/<int:service_id>/delete', methods=['POST'])
@owner_required
def delete_service(slug, service_id):
    company=get_owned_company_or_404(slug); service=Service.query.filter_by(company_id=company.id,id=service_id).first_or_404()
    if service.appointments:
        service.active=False; db.session.commit(); flash('La prestación tenía historial. Se ocultó.','warning')
    else:
        db.session.delete(service); db.session.commit(); flash('Prestación eliminada.','success')
    return redirect(url_for('admin.dashboard',slug=slug,section='services'))

@admin_bp.route('/<slug>/employees', methods=['POST'])
@owner_required
def create_employee(slug):
    company=get_owned_company_or_404(slug); name=request.form.get('name','').strip()
    back_to_form = redirect(url_for('admin.dashboard', slug=slug, section='professionals', pro='new'))
    wants_active = _form_flag('active')
    if not name:
        flash('El nombre del profesional es obligatorio.','danger'); return back_to_form
    cal_email, cal_err = _calendar_email(request.form.get('calendar_email'))
    if cal_err:
        flash(cal_err, 'danger'); return back_to_form
    if wants_active and _limit_reached(company, 'professionals', _active_professionals(company)):
        flash(_limit_message(company, 'professionals'), 'warning'); return redirect(url_for('admin.dashboard',slug=slug,section='professionals'))
    employee=Employee(company=company, name=name,
                      color=request.form.get('color','#0d6efd'),
                      active=wants_active,
                      photo_url=_save_uploaded_image(request.files.get('photo_file'), company.id),
                      bio=request.form.get('bio','').strip() or None,
                      calendar_email=cal_email)
    sids={int(s) for s in request.form.getlist('service_ids') if s.isdigit()}
    for svc in company.services:
        if svc.id in sids: employee.services.append(svc)
    db.session.add(employee); db.session.flush()
    blocks=parse_employee_schedule_blocks(company)
    if not blocks:
        flash('Agregá al menos una franja horaria válida (la hora de fin tiene que ser posterior a la de inicio).','danger'); db.session.rollback(); return back_to_form
    replace_employee_schedules(employee,company,blocks); db.session.commit(); flash('Profesional creado.','success')
    return redirect(url_for('admin.dashboard',slug=slug,section='professionals'))

@admin_bp.route('/<slug>/employees/<int:employee_id>/update', methods=['POST'])
@owner_required
def update_employee(slug, employee_id):
    company=get_owned_company_or_404(slug); employee=Employee.query.filter_by(company_id=company.id,id=employee_id).first_or_404()
    back_to_form = redirect(url_for('admin.dashboard', slug=slug, section='professionals', pro=employee.id))
    name=request.form.get('name','').strip()
    if not name:
        flash('El profesional debe tener nombre.','danger'); return back_to_form
    # Estado: solo si el formulario lo trae (la vista de edición tiene el selector)
    if 'active' in request.form:
        wants_active = _form_flag('active')
        if wants_active and not employee.active and _limit_reached(company, 'professionals', _active_professionals(company)):
            flash(_limit_message(company, 'professionals'), 'warning'); return back_to_form
        employee.active = wants_active
    employee.name=name; employee.color=request.form.get('color',employee.color)
    # Foto: si suben un archivo nuevo, lo guardamos; si no, mantenemos lo que había
    uploaded = _save_uploaded_image(request.files.get('photo_file'), company.id)
    if uploaded:
        employee.photo_url = uploaded
    elif request.form.get('remove_photo') == '1':
        employee.photo_url = None
    employee.bio=request.form.get('bio','').strip() or None
    email_changed = False
    if 'calendar_email' in request.form:
        cal_email, cal_err = _calendar_email(request.form.get('calendar_email'))
        if cal_err:
            db.session.rollback(); flash(cal_err, 'danger'); return back_to_form
        email_changed = cal_email != employee.calendar_email
        employee.calendar_email = cal_email
    employee.services.clear()
    sids={int(s) for s in request.form.getlist('service_ids') if s.isdigit()}
    for svc in company.services:
        if svc.id in sids: employee.services.append(svc)
    blocks=parse_employee_schedule_blocks(company)
    if not blocks:
        db.session.rollback()
        flash('Agregá al menos una franja horaria válida (la hora de fin tiene que ser posterior a la de inicio).','danger'); return back_to_form
    orphaned = find_appointments_outside_schedule(employee, blocks)
    replace_employee_schedules(employee,company,blocks); db.session.commit()
    if email_changed and company_has_google_plan(company) and company.google_calendar:
        # Sumar (o sacar) al profesional en los eventos de sus próximos turnos
        upcoming = Appointment.query.filter(Appointment.employee_id == employee.id, Appointment.status == 'BOOKED',
                                            Appointment.start_dt >= now_ar()).order_by(Appointment.start_dt).limit(100).all()
        for ap in upcoming:
            ensure_google_event_for_appointment(ap)
    if orphaned:
        detalle = '; '.join(f'{ap.customer_display_name} el {ap.start_dt.strftime("%d/%m")} a las {ap.start_dt.strftime("%H:%M")}' for ap in orphaned[:5])
        extra = f' y {len(orphaned) - 5} más' if len(orphaned) > 5 else ''
        flash(f'Horario actualizado. Ojo: {len(orphaned)} turno(s) ya reservado(s) de {employee.name} quedaron fuera del horario nuevo y no se cancelaron solos — revisalos vos: {detalle}{extra}.', 'warning')
    else:
        flash('Profesional actualizado.','success')
    return redirect(url_for('admin.dashboard',slug=slug,section='professionals'))

@admin_bp.route('/<slug>/employees/<int:employee_id>/toggle-active', methods=['POST'])
@owner_required
def toggle_employee_active(slug, employee_id):
    company = get_owned_company_or_404(slug)
    employee = Employee.query.filter_by(company_id=company.id, id=employee_id).first_or_404()
    if not employee.active and _limit_reached(company, 'professionals', _active_professionals(company)):
        flash(_limit_message(company, 'professionals'), 'warning')
        return redirect(url_for('admin.dashboard', slug=slug, section='professionals'))
    employee.active = not employee.active
    db.session.commit()
    flash(f'{employee.name} ahora está {"activo" if employee.active else "inactivo"}.', 'success')
    return redirect(url_for('admin.dashboard', slug=slug, section='professionals'))


@admin_bp.route('/<slug>/employees/<int:employee_id>/delete', methods=['POST'])
@owner_required
def delete_employee(slug, employee_id):
    company=get_owned_company_or_404(slug); employee=Employee.query.filter_by(company_id=company.id,id=employee_id).first_or_404()
    if employee.appointments:
        employee.active=False; db.session.commit(); flash('El profesional tenía historial. Se desactivó.','warning')
    else:
        db.session.delete(employee); db.session.commit(); flash('Profesional eliminado.','success')
    return redirect(url_for('admin.dashboard',slug=slug,section='professionals'))
