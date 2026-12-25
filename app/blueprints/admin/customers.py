"""Clientes del negocio."""
from __future__ import annotations
import secrets
from flask import flash, redirect, request, url_for
from ...extensions import db
from ...models import (
    Customer)

from . import admin_bp
from .helpers import (
    admin_required,
    get_owned_company_or_404,
)


@admin_bp.route('/<slug>/customers', methods=['POST'])
@admin_required
def create_customer(slug):
    company=get_owned_company_or_404(slug); full_name=request.form.get('full_name','').strip(); email=request.form.get('email','').strip().lower(); password=request.form.get('password','').strip()
    if not full_name or not email:
        flash('Nombre y email son obligatorios.','danger'); return redirect(url_for('admin.dashboard',slug=slug,section='customers'))
    if Customer.query.filter_by(company_id=company.id,email=email).first():
        flash('Ya existe un cliente con ese email.','warning'); return redirect(url_for('admin.dashboard',slug=slug,section='customers'))
    customer=Customer(company=company,full_name=full_name,email=email,phone=request.form.get('phone','').strip() or None,dni=request.form.get('dni','').strip() or None,tags=request.form.get('tags','').strip() or None,notes=request.form.get('notes','').strip() or None,needs_password_setup=not bool(password))
    customer.set_password(password if password else secrets.token_urlsafe(32)); db.session.add(customer); db.session.commit()
    if not password:
        from ..auth import send_password_setup_link
        send_password_setup_link(customer, company.slug)
    flash('Cliente creado.' + ('' if password else ' Le enviamos un email para que cree su contraseña.'),'success')
    return redirect(url_for('admin.dashboard',slug=slug,section='customers'))

@admin_bp.route('/<slug>/customers/<int:customer_id>/update', methods=['POST'])
@admin_required
def update_customer(slug, customer_id):
    company=get_owned_company_or_404(slug); customer=Customer.query.filter_by(company_id=company.id,id=customer_id).first_or_404()
    email=request.form.get('email','').strip().lower()
    if Customer.query.filter(Customer.company_id==company.id,Customer.email==email,Customer.id!=customer.id).first():
        flash('Ya existe otro cliente con ese email.','danger'); return redirect(url_for('admin.dashboard',slug=slug,section='customers'))
    customer.full_name=request.form.get('full_name','').strip() or customer.full_name; customer.email=email or customer.email
    customer.phone=request.form.get('phone','').strip() or None; customer.dni=request.form.get('dni','').strip() or None
    customer.tags=request.form.get('tags','').strip() or None; customer.notes=request.form.get('notes','').strip() or None
    new_pw=request.form.get('password','').strip()
    if new_pw:
        if len(new_pw)<6:
            flash('La contraseña debe tener al menos 6 caracteres.','danger'); return redirect(url_for('admin.dashboard',slug=slug,section='customers'))
        customer.set_password(new_pw); customer.needs_password_setup=False
    db.session.commit(); flash('Cliente actualizado.','success'); return redirect(url_for('admin.dashboard',slug=slug,section='customers'))
