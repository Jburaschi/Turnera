"""Mi plan, pagos de la suscripción y equipo (usuarios del panel)."""
from __future__ import annotations
from flask import abort, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_user
from ...extensions import db
from ...models import (
    AdminUser, PlanRequest, SubscriptionPayment)
from ...plans import (
    PLAN_CODES, REQUEST_CANCEL, REQUEST_CHANGE,
)
from ...services.email_service import send_plan_request

from . import admin_bp
from .helpers import (
    ADMIN_SECTIONS,
    TEAM_ROLES,
    admin_required,
    owner_required,
    _active_users,
    _limit_reached,
    _limit_message,
    get_owned_company_or_404,
)


@admin_bp.route('/<slug>/payments', methods=['POST'])
@owner_required
def add_payment(slug):
    company=get_owned_company_or_404(slug)
    db.session.add(SubscriptionPayment(company=company,amount=request.form.get('amount',type=float) or 0,method=request.form.get('method','Transferencia').strip() or 'Transferencia',status=request.form.get('status','PAID').strip() or 'PAID',notes=request.form.get('notes','').strip() or None))
    db.session.commit(); flash('Pago registrado.','success'); return redirect(url_for('admin.dashboard',slug=slug,section='payments'))

# ── Mi plan: pedidos de cambio de plan o baja ─────────────────────────────────

@admin_bp.route('/<slug>/plan/request', methods=['POST'])
@owner_required
def plan_request(slug):
    """El dueño pide cambiar de plan o dar de baja la cuenta. No cambia nada
    solo: queda registrado y le llega un mail a plataforma, que lo aplica."""
    company = get_owned_company_or_404(slug)
    back = redirect(url_for('admin.dashboard', slug=slug, section='plan'))
    kind = request.form.get('kind', '')
    message = (request.form.get('message') or '').strip()[:500] or None

    if kind == REQUEST_CHANGE:
        requested = (request.form.get('requested_plan') or '').strip().upper()
        if requested not in PLAN_CODES:
            flash('Elegí un plan válido.', 'danger'); return back
        if requested == (company.plan_name or '').upper():
            flash(f'Ya estás en el plan {requested}.', 'info'); return back
    elif kind == REQUEST_CANCEL:
        requested = None
        if 'confirm' not in request.form:
            flash('Para pedir la baja, confirmá que querés dar de baja tu cuenta.', 'danger'); return back
    else:
        abort(400)

    if PlanRequest.query.filter_by(company_id=company.id, kind=kind, status='PENDING').first():
        flash('Ya tenés un pedido igual pendiente. Te vamos a contactar a la brevedad.', 'info'); return back

    req = PlanRequest(company_id=company.id, admin_user_id=current_user.id, kind=kind,
                      current_plan=company.plan_name, requested_plan=requested, message=message)
    db.session.add(req)
    db.session.commit()
    send_plan_request(req, platform_url=url_for('platform.dashboard', _external=True))
    if kind == REQUEST_CHANGE:
        flash(f'Recibimos tu pedido para pasar al plan {requested}. Te vamos a contactar para confirmarlo.', 'success')
    else:
        flash('Recibimos tu pedido de baja. Te vamos a contactar para confirmarlo; hasta entonces tu cuenta sigue activa.', 'success')
    return back


# ── Gestión de usuarios del panel (multi-admin) ───────────────────────────────

@admin_bp.route('/<slug>/team', methods=['GET', 'POST'])
@admin_required
def team(slug):
    """Lista y crea usuarios del panel (admins y staff)."""
    company = get_owned_company_or_404(slug)
    # Solo el rol 'admin' puede gestionar el equipo
    if getattr(current_user, 'role', 'admin') != 'admin':
        flash('No tenés permisos para gestionar usuarios del panel.', 'warning')
        return redirect(url_for('admin.dashboard', slug=slug))

    if request.method == 'POST':
        name     = request.form.get('name', '').strip()
        email    = request.form.get('email', '').strip().lower()
        password = request.form.get('password', '')
        role     = request.form.get('role', 'staff')
        if role not in TEAM_ROLES:
            role = 'staff'

        if not name or not email:
            flash('Nombre y email son obligatorios.', 'danger')
        elif len(password) < 8:
            flash('La contraseña debe tener al menos 8 caracteres.', 'danger')
        elif AdminUser.query.filter_by(company_id=company.id, email=email).first():
            flash('Ya existe un usuario con ese email en tu empresa.', 'warning')
        elif _limit_reached(company, 'users', _active_users(company)):
            flash(_limit_message(company, 'users'), 'warning')
        else:
            new_admin = AdminUser(
                company_id=company.id,
                name=name, email=email,
                active=True, role=role,
            )
            new_admin.set_password(password)
            db.session.add(new_admin)
            db.session.commit()
            flash(f'Usuario "{name}" creado con rol {role}.', 'success')

        return redirect(url_for('admin.team', slug=slug))

    admins = AdminUser.query.filter_by(company_id=company.id).order_by(AdminUser.id).all()
    return render_template('admin_team.html', company=company, admins=admins,
                           sections=ADMIN_SECTIONS, active_section='team')


@admin_bp.route('/<slug>/team/<int:admin_id>/update', methods=['POST'])
@admin_required
def update_team_member(slug, admin_id):
    company = get_owned_company_or_404(slug)
    if getattr(current_user, 'role', 'admin') != 'admin':
        flash('Sin permisos.', 'warning')
        return redirect(url_for('admin.team', slug=slug))

    member = AdminUser.query.filter_by(company_id=company.id, id=admin_id).first_or_404()

    # No puede modificarse a sí mismo de forma destructiva
    is_self = member.id == current_user.id
    if is_self and request.form.get('role') != 'admin':
        flash('No podés quitarte el rol admin a vos mismo.', 'danger')
        return redirect(url_for('admin.team', slug=slug))
    if is_self and 'active' not in request.form:
        flash('No podés desactivarte a vos mismo.', 'danger')
        return redirect(url_for('admin.team', slug=slug))

    member.name   = request.form.get('name', member.name).strip() or member.name
    if 'active' in request.form and not member.active and _limit_reached(company, 'users', _active_users(company)):
        flash(_limit_message(company, 'users'), 'warning')
        return redirect(url_for('admin.team', slug=slug))
    member.active = 'active' in request.form
    new_role = request.form.get('role', member.role)
    member.role = new_role if new_role in TEAM_ROLES else member.role

    new_password = request.form.get('password', '').strip()
    if new_password:
        if len(new_password) < 8:
            flash('La contraseña debe tener al menos 8 caracteres.', 'danger')
            return redirect(url_for('admin.team', slug=slug))
        member.set_password(new_password)

    db.session.commit()
    if is_self and new_password:
        # Cambiar la contraseña cierra las sesiones abiertas con la anterior;
        # la sesión actual se renueva para no sacarlo del panel.
        login_user(member)
    flash('Usuario actualizado.', 'success')
    return redirect(url_for('admin.team', slug=slug))


@admin_bp.route('/<slug>/team/<int:admin_id>/delete', methods=['POST'])
@admin_required
def delete_team_member(slug, admin_id):
    company = get_owned_company_or_404(slug)
    if getattr(current_user, 'role', 'admin') != 'admin':
        flash('Sin permisos.', 'warning')
        return redirect(url_for('admin.team', slug=slug))

    member = AdminUser.query.filter_by(company_id=company.id, id=admin_id).first_or_404()
    if member.id == current_user.id:
        flash('No podés eliminarte a vos mismo.', 'danger')
        return redirect(url_for('admin.team', slug=slug))

    db.session.delete(member)
    db.session.commit()
    flash('Usuario eliminado.', 'success')
    return redirect(url_for('admin.team', slug=slug))
