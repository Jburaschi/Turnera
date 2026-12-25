"""Integración con Google Calendar."""
from __future__ import annotations
from flask import abort, current_app, flash, redirect, request, url_for
from flask_login import current_user
from ...extensions import db
from ...models import (
    GoogleCalendarConnection)
from ...services.google_calendar import (
    GOOGLE_SCOPES, build_redirect_uri, company_has_google_plan,
    get_google_oauth_config,
)

from . import admin_bp
from .helpers import (
    admin_required,
    owner_required,
    get_owned_company_or_404,
    _form_flag,
)


@admin_bp.route('/<slug>/integrations/google/connect')
@owner_required
def google_connect(slug):
    company=get_owned_company_or_404(slug)
    if not company_has_google_plan(company):
        flash('La sincronización con Google Calendar requiere plan PRO/PREMIUM activo.','warning'); return redirect(url_for('admin.dashboard',slug=slug,section='integrations'))
    oauth_cfg=get_google_oauth_config()
    if not oauth_cfg:
        flash('Faltan variables GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET.','danger'); return redirect(url_for('admin.dashboard',slug=slug,section='integrations'))
    from flask import session
    from google_auth_oauthlib.flow import Flow
    redirect_uri=build_redirect_uri(request)
    flow=Flow.from_client_config({'web':{'client_id':oauth_cfg['client_id'],'client_secret':oauth_cfg['client_secret'],'auth_uri':'https://accounts.google.com/o/oauth2/auth','token_uri':'https://oauth2.googleapis.com/token'}},scopes=GOOGLE_SCOPES)
    flow.redirect_uri=redirect_uri
    authorization_url,state=flow.authorization_url(access_type='offline',include_granted_scopes='true',prompt='consent')
    session['google_oauth_state']=state; session['google_oauth_company_id']=company.id
    return redirect(authorization_url)

@admin_bp.route('/integrations/google/callback')
@admin_required
def google_callback_global():
    """URL de retorno ÚNICA para todos los negocios (la que se registra en
    Google Cloud). Google exige registrar cada URL exacta, así que no puede
    llevar el slug: el negocio se toma del usuario logueado."""
    company = current_user.company
    if not company:
        abort(404)
    return _finish_google_oauth(company)


@admin_bp.route('/<slug>/integrations/google/callback')
@admin_required
def google_callback(slug):
    """Compatibilidad con conexiones iniciadas antes del cambio de URL."""
    return _finish_google_oauth(get_owned_company_or_404(slug))


def _finish_google_oauth(company):
    from flask import session
    from google_auth_oauthlib.flow import Flow
    slug = company.slug
    oauth_cfg=get_google_oauth_config(); expected_state=session.get('google_oauth_state')
    if not oauth_cfg or not expected_state or session.get('google_oauth_company_id') != company.id:
        flash('Sesión OAuth inválida. Intentá conectar nuevamente.','warning'); return redirect(url_for('admin.dashboard',slug=slug,section='integrations'))
    if request.args.get('error'):
        flash('Cancelaste la conexión con Google Calendar.','info'); return redirect(url_for('admin.dashboard',slug=slug,section='integrations'))
    redirect_uri=build_redirect_uri(request)
    flow=Flow.from_client_config({'web':{'client_id':oauth_cfg['client_id'],'client_secret':oauth_cfg['client_secret'],'auth_uri':'https://accounts.google.com/o/oauth2/auth','token_uri':'https://oauth2.googleapis.com/token'}},scopes=GOOGLE_SCOPES,state=expected_state)
    flow.redirect_uri=redirect_uri
    try:
        flow.fetch_token(authorization_response=request.url)
    except Exception:
        current_app.logger.exception('Google OAuth: falló el intercambio del código (empresa %s)', company.id)
        flash('No se pudo conectar Google Calendar. Probá de nuevo.','danger')
        return redirect(url_for('admin.dashboard',slug=slug,section='integrations'))
    creds=flow.credentials
    conn=GoogleCalendarConnection.query.filter_by(company_id=company.id).first()
    if not conn:
        conn=GoogleCalendarConnection(company_id=company.id); db.session.add(conn)
    conn.enabled=True; conn.admin_user_id=current_user.id; conn.calendar_id='primary'
    conn.refresh_token=creds.refresh_token or conn.refresh_token; conn.access_token=creds.token; conn.token_expiry=creds.expiry; conn.scopes=' '.join(creds.scopes or GOOGLE_SCOPES)
    db.session.commit(); session.pop('google_oauth_state',None); session.pop('google_oauth_company_id',None)
    flash('Google Calendar conectado.','success'); return redirect(url_for('admin.dashboard',slug=slug,section='integrations'))

@admin_bp.route('/<slug>/integrations/google/settings', methods=['POST'])
@owner_required
def google_settings(slug):
    company = get_owned_company_or_404(slug)
    conn = company.google_calendar
    if conn:
        conn.notify_staff = _form_flag('notify_staff')
        db.session.commit()
        flash('Preferencia de Google Calendar guardada.', 'success')
    return redirect(url_for('admin.dashboard', slug=slug, section='integrations'))


@admin_bp.route('/<slug>/integrations/google/disconnect', methods=['POST'])
@owner_required
def google_disconnect(slug):
    company=get_owned_company_or_404(slug); conn=GoogleCalendarConnection.query.filter_by(company_id=company.id).first()
    if conn:
        conn.enabled=False; conn.refresh_token=conn.access_token=conn.token_expiry=None; db.session.commit()
    flash('Google Calendar desconectado.','success'); return redirect(url_for('admin.dashboard',slug=slug,section='integrations'))
