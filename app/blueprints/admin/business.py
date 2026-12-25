"""Perfil del negocio, reglas de reserva, bloqueos y feriados."""
from __future__ import annotations
import re
from flask import flash, redirect, request, url_for
from ...extensions import db
from ...models import (
    BlockedPeriod, Employee, HolidayOptOut)
from ...plans import (
    BRANDING, CANCEL_PENALTY, plan_has,
)
from ...services.holidays_ar import holiday_name
from ...timeutils import parse_iso_date
from ...utils import apply_address, clean_public_url, read_address_form

from . import admin_bp
from .helpers import (
    owner_required,
    _plan_redirect,
    get_owned_company_or_404,
    parse_datetime_or_none,
    _save_uploaded_image,
)


@admin_bp.route('/<slug>/company', methods=['POST'])
@owner_required
def update_company(slug):
    company = get_owned_company_or_404(slug)
    target_section = request.form.get('target_section', 'company')

    if target_section == 'settings':
        cfg = company.config
        cfg.require_customer_login=         'require_customer_login'         in request.form
        cfg.allow_booking_by_availability=  'allow_booking_by_availability'  in request.form
        cfg.allow_booking_by_employee=      'allow_booking_by_employee'      in request.form
        cfg.allow_customer_choose_employee= 'allow_customer_choose_employee' in request.form
        cfg.required_name=  'required_name'  in request.form
        cfg.required_phone= 'required_phone' in request.form
        cfg.required_email= 'required_email' in request.form
        cfg.required_dni=   'required_dni'   in request.form
        cfg.show_address_public = 'show_address_public' in request.form
        cfg.show_phone_public   = 'show_phone_public'   in request.form
        cfg.show_email_public   = 'show_email_public'   in request.form
        # Ventana de reserva online: anticipación mínima (en horas, se guarda en
        # minutos) y días máximos hacia adelante (vacío o 0 = sin límite).
        try:
            cfg.min_notice_minutes = int(round(min(720, max(0, float(request.form.get('min_notice_hours', 0) or 0))) * 60))
        except (ValueError, TypeError):
            pass
        try:
            days = int(request.form.get('max_days_ahead', '') or 0)
            cfg.max_days_ahead = min(730, days) if days > 0 else None
        except (ValueError, TypeError):
            pass
        try:
            company.cancelation_limit_hours = min(720, max(0, int(request.form.get('cancelation_limit_hours', 24))))
        except (ValueError, TypeError):
            pass
        if plan_has(company, CANCEL_PENALTY):
            company.cancelation_penalty_enabled = 'cancelation_penalty_enabled' in request.form
            try:
                company.cancelation_penalty_amount = max(0.0, float(request.form.get('cancelation_penalty_amount', 0) or 0))
            except (ValueError, TypeError):
                pass
    else:
        company.name=request.form.get('name','').strip() or company.name
        company.category=request.form.get('category','').strip() or company.category
        logo_file = request.files.get('logo')
        logo_url = _save_uploaded_image(logo_file, company.id)
        if logo_url:
            company.logo_url = logo_url
        elif 'remove_logo' in request.form:
            company.logo_url = None
        branding = plan_has(company, BRANDING)
        if branding:
            cover_url = _save_uploaded_image(request.files.get('cover_photo'), company.id)
            if cover_url:
                company.cover_photo_url = cover_url
            elif 'remove_cover_photo' in request.form:
                company.cover_photo_url = None
        elif request.files.get('cover_photo') and request.files['cover_photo'].filename:
            return _plan_redirect(company, BRANDING)
        # Estos campos solo se tocan si realmente vinieron en el form que se envió
        # (el de logo y el de portada no los incluyen, y no deben borrarlos).
        if 'description' in request.form:
            company.description = request.form.get('description', '').strip() or None
        if 'address' in request.form:
            addr_values, addr_error = read_address_form(request.form)
            apply_address(company, addr_values)
            if addr_error:
                flash(addr_error, 'warning')
        if 'phone' in request.form:
            company.phone = request.form.get('phone', '').strip() or None
        if 'email' in request.form:
            company.email = request.form.get('email', '').strip() or None
        if 'brand_color' in request.form and branding:
            color = (request.form.get('brand_color') or '').strip()
            if re.fullmatch(r'#[0-9a-fA-F]{6}', color):
                company.brand_color = color
        for field, label in (('instagram_url', 'Instagram'), ('facebook_url', 'Facebook')):
            if field in request.form and branding:
                url, err = clean_public_url(request.form.get(field))
                if err:
                    db.session.rollback()
                    flash(f'{label}: {err}', 'danger')
                    return redirect(url_for('admin.dashboard', slug=slug, section=target_section))
                setattr(company, field, url)

    db.session.commit()
    flash('Configuración actualizada.', 'success')
    return redirect(url_for('admin.dashboard', slug=slug, section=target_section))

@admin_bp.route('/<slug>/blocked', methods=['POST'])
@owner_required
def create_blocked_period(slug):
    company=get_owned_company_or_404(slug)
    start_dt=parse_datetime_or_none(request.form.get('start_date'),request.form.get('start_time'))
    end_dt=parse_datetime_or_none(request.form.get('end_date'),request.form.get('end_time'))
    if not start_dt or not end_dt or start_dt>=end_dt:
        flash('Ingresá un rango horario válido.','danger'); return redirect(url_for('admin.dashboard',slug=slug,section='blocked'))
    employee_id=request.form.get('employee_id',type=int)
    employee=Employee.query.filter_by(company_id=company.id,id=employee_id).first() if employee_id else None
    block_type = request.form.get('block_type', 'manual')
    if block_type not in ('vacation','training','manual','holiday'):
        block_type = 'manual'
    db.session.add(BlockedPeriod(company=company,employee=employee,title=request.form.get('title','').strip() or 'Bloqueo',block_type=block_type,start_dt=start_dt,end_dt=end_dt,notes=request.form.get('notes','').strip() or None))
    db.session.commit(); flash('Bloqueo creado.','success'); return redirect(url_for('admin.dashboard',slug=slug,section='blocked'))

@admin_bp.route('/<slug>/holidays/<day>/<action>', methods=['POST'])
@owner_required
def toggle_holiday(slug, day, action):
    """Abre (atiende) o vuelve a cerrar un feriado nacional para este negocio."""
    company = get_owned_company_or_404(slug)
    d = parse_iso_date(day)
    name = holiday_name(d) if d else None
    back = redirect(url_for('admin.dashboard', slug=slug, section='blocked'))
    if not name or action not in ('open', 'close'):
        flash('Ese día no es un feriado nacional.', 'warning'); return back
    existing = HolidayOptOut.query.filter_by(company_id=company.id, day=d).first()
    if action == 'open' and not existing:
        db.session.add(HolidayOptOut(company_id=company.id, day=d))
        db.session.commit()
        flash(f'Listo: el {d.strftime("%d/%m")} ({name}) vas a atender y ya se pueden reservar turnos ese día.', 'success')
    elif action == 'close' and existing:
        db.session.delete(existing)
        db.session.commit()
        flash(f'El {d.strftime("%d/%m")} ({name}) vuelve a estar cerrado por feriado.', 'success')
    return back


@admin_bp.route('/<slug>/blocked/<int:block_id>/delete', methods=['POST'])
@owner_required
def delete_blocked_period(slug, block_id):
    company=get_owned_company_or_404(slug); block=BlockedPeriod.query.filter_by(company_id=company.id,id=block_id).first_or_404()
    db.session.delete(block); db.session.commit(); flash('Bloqueo eliminado.','success')
    return redirect(url_for('admin.dashboard',slug=slug,section='blocked'))
