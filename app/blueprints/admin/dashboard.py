"""Panel principal: una pantalla por sección (?section=...).

Los datos de cada sección se calculan en sections.py, y solo los de la
sección que se está mirando.
"""
from __future__ import annotations

from flask import flash, redirect, render_template, request, url_for
from flask_login import current_user

from ...models import Employee
from . import admin_bp
from .helpers import (
    ADMIN_SECTIONS, _active_professionals, _limit_message, _limit_reached,
    admin_required, get_owned_company_or_404, get_plan_state,
)
from .sections import SECTION_CONTEXT, common_context

# Lo que puede ver un usuario con rol "staff"; el resto es solo del dueño.
STAFF_SECTIONS = {'overview', 'agenda', 'customers'}


@admin_bp.route('/<slug>/plan-bloqueado')
@admin_required
def plan_blocked(slug):
    company = get_owned_company_or_404(slug)
    state   = get_plan_state(company)
    return render_template('admin_plan_blocked.html', company=company, state=state)


@admin_bp.route('/<slug>')
@admin_required
def dashboard(slug):
    company = get_owned_company_or_404(slug)
    section = request.args.get('section', 'overview')
    if section not in ADMIN_SECTIONS:
        section = 'overview'

    # Profesionales: vista dedicada para crear (?pro=new) o editar (?pro=<id>)
    pro_form, pro_edit = None, None
    if section == 'professionals' and request.args.get('pro'):
        pro_arg = request.args.get('pro')
        if pro_arg == 'new':
            if _limit_reached(company, 'professionals', _active_professionals(company)):
                flash(_limit_message(company, 'professionals'), 'warning')
                return redirect(url_for('admin.dashboard', slug=slug, section='professionals'))
            pro_form = 'new'
        elif pro_arg.isdigit():
            pro_edit = Employee.query.filter_by(company_id=company.id, id=int(pro_arg)).first_or_404()
            pro_form = 'edit'

    if getattr(current_user, 'role', 'admin') == 'staff' and section not in STAFF_SECTIONS:
        flash('No tenés permisos para acceder a esa sección.', 'warning')
        section = 'agenda'

    context = common_context(company, section)
    context.update(pro_form=pro_form, pro_edit=pro_edit)
    builder = SECTION_CONTEXT.get(section)
    if builder:
        context.update(builder(company))
    return render_template('admin_dashboard.html', **context)
