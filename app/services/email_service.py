"""
Servicio de notificaciones por email.
Usa Flask-Mail. Si MAIL_USERNAME no esta configurado, imprime en consola (util en dev).
"""
from __future__ import annotations
from concurrent.futures import ThreadPoolExecutor
from flask import current_app, render_template_string
import smtplib
from flask_mail import Connection, Message
from ..extensions import mail


# ── Templates de email ────────────────────────────────────────────────────────

BOOKING_CONFIRMED_BODY = """
Hola {{ name }},

Tu turno quedó confirmado:

  Empresa:      {{ company }}
  Servicio:     {{ service }}
  Profesional:  {{ professional }}
  Fecha y hora: {{ start_dt }}

Para cancelar o reprogramar tu turno, ingresá acá:
  {{ manage_url }}

¡Hasta pronto!
El equipo de {{ company }}
"""

BOOKING_CANCELED_BODY = """
Hola {{ name }},

Tu turno fue cancelado:

  Empresa:      {{ company }}
  Servicio:     {{ service }}
  Profesional:  {{ professional }}
  Fecha y hora: {{ start_dt }}
{% if penalty %}
Como la cancelación se hizo fuera del plazo que fija el negocio, corresponde
una penalidad de {{ penalty }}. {{ company }} se va a comunicar con vos.
{% endif %}
Si querés reservar un nuevo turno, podés hacerlo acá:
  {{ company_url }}

¡Hasta pronto!
El equipo de {{ company }}
"""

BOOKING_RESCHEDULED_BODY = """
Hola {{ name }},

Tu turno fue reprogramado:

  Empresa:      {{ company }}
  Servicio:     {{ service }}
  Profesional:  {{ professional }}
  Nueva fecha:  {{ start_dt }}

Para gestionar tu turno:
  {{ manage_url }}

¡Hasta pronto!
El equipo de {{ company }}
"""


def _mail_configured() -> bool:
    return bool(current_app.config.get('MAIL_USERNAME'))


def _render(template: str, **ctx) -> str:
    return render_template_string(template, **ctx)


# Los mails se mandan en segundo plano: el cliente no espera la respuesta del
# servidor SMTP (Flask-Mail no tiene timeout: si el SMTP no responde, antes el
# pedido quedaba colgado hasta que gunicorn lo cortaba con error).
# Pool chico y acotado por proceso para no abrir hilos sin límite.
_mail_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix='mail')


SMTP_TIMEOUT_SECONDS = 20


class _TimeoutConnection(Connection):
    """Igual que la conexión de Flask-Mail pero con timeout: si el servidor
    SMTP no responde, se corta a los SMTP_TIMEOUT_SECONDS en vez de colgar
    el hilo para siempre."""
    def configure_host(self):
        m = self.mail
        cls = smtplib.SMTP_SSL if m.use_ssl else smtplib.SMTP
        host = cls(m.server, m.port, timeout=SMTP_TIMEOUT_SECONDS)
        host.set_debuglevel(int(m.debug))
        if m.use_tls:
            host.starttls()
        if m.username and m.password:
            host.login(m.username, m.password)
        return host


def deliver_or_raise(app, subject: str, recipients: list[str], body: str) -> None:
    """Manda el mail; si falla, levanta la excepción (la cola lo reintenta)."""
    with app.app_context():
        msg = Message(subject=subject, recipients=recipients, body=body)
        with _TimeoutConnection(app.extensions['mail']) as conn:
            conn.send(msg)


def _deliver(app, subject: str, recipients: list[str], body: str) -> None:
    try:
        deliver_or_raise(app, subject, recipients, body)
    except Exception:
        app.logger.exception('Error al enviar email a %s (%s)', recipients, subject)


def _send(subject: str, recipients: list[str], body: str) -> None:
    recipients = [r for r in (recipients or []) if r]
    if not recipients:
        return
    if not _mail_configured():
        current_app.logger.info(
            '[EMAIL - dev mode] Para: %s | Asunto: %s\n%s',
            recipients, subject, body,
        )
        return
    app = current_app._get_current_object()
    if app.config.get('MAIL_SEND_SYNC'):
        # Para tests o scripts: mandar en el momento.
        _deliver(app, subject, recipients, body)
        return
    # Con la cola de Redis activada lo manda el worker (con reintentos);
    # si no, un hilo de este mismo proceso.
    from ..tasks import deliver_email_job, enqueue
    if enqueue(deliver_email_job, subject, recipients, body):
        return
    try:
        _mail_pool.submit(_deliver, app, subject, recipients, body)
    except Exception:
        app.logger.exception('No se pudo encolar el email a %s', recipients)


# ── API pública ───────────────────────────────────────────────────────────────

def send_booking_confirmed(appointment, manage_url: str, company_url: str) -> None:
    recipient = _get_email(appointment)
    if not recipient:
        return
    body = _render(
        BOOKING_CONFIRMED_BODY,
        name=appointment.customer_display_name,
        company=appointment.company.name,
        service=appointment.service.name,
        professional=appointment.employee.name,
        start_dt=appointment.start_dt.strftime('%d/%m/%Y %H:%M'),
        manage_url=manage_url,
    )
    _send(f'Turno confirmado — {appointment.company.name}', [recipient], body)


def send_booking_canceled(appointment, company_url: str, penalty_amount: float = 0) -> None:
    recipient = _get_email(appointment)
    if not recipient:
        return
    from ..utils import format_ars
    body = _render(
        BOOKING_CANCELED_BODY,
        penalty=format_ars(penalty_amount) if penalty_amount else None,
        name=appointment.customer_display_name,
        company=appointment.company.name,
        service=appointment.service.name,
        professional=appointment.employee.name,
        start_dt=appointment.start_dt.strftime('%d/%m/%Y %H:%M'),
        company_url=company_url,
    )
    _send(f'Turno cancelado — {appointment.company.name}', [recipient], body)


def send_booking_rescheduled(appointment, manage_url: str) -> None:
    recipient = _get_email(appointment)
    if not recipient:
        return
    body = _render(
        BOOKING_RESCHEDULED_BODY,
        name=appointment.customer_display_name,
        company=appointment.company.name,
        service=appointment.service.name,
        professional=appointment.employee.name,
        start_dt=appointment.start_dt.strftime('%d/%m/%Y %H:%M'),
        manage_url=manage_url,
    )
    _send(f'Turno reprogramado — {appointment.company.name}', [recipient], body)


# ── Helpers ───────────────────────────────────────────────────────────────────

def _get_email(appointment) -> str | None:
    if appointment.customer and appointment.customer.email:
        return appointment.customer.email
    return appointment.guest_email or None


WELCOME_ADMIN_BODY = """\
¡Hola {{ name }}!

Tu negocio "{{ company }}" ya está activo en Turnex.

Accedé a tu panel de administración acá:
  {{ dashboard_url }}

  Usuario: {{ email }}
  Contraseña: la que elegiste al registrarte

Desde el panel vas a poder:
  - Agregar tus servicios y aranceles
  - Dar de alta a tus profesionales y sus horarios
  - Ver y gestionar los turnos de cada día
  - Compartir tu página pública con tus clientes:
    {{ company_url }}

Si tenés alguna duda, respondé este email.

¡Éxitos!
El equipo de Turnex
"""

def send_welcome_admin(admin, company) -> None:
    from flask import url_for
    try:
        dashboard_url = url_for('admin.dashboard', slug=company.slug, _external=True)
        company_url   = url_for('public.company_page', slug=company.slug, _external=True)
    except RuntimeError:
        dashboard_url = f'/admin/{company.slug}'
        company_url   = f'/{company.slug}'

    body = _render(
        WELCOME_ADMIN_BODY,
        name=admin.name,
        company=company.name,
        email=admin.email,
        dashboard_url=dashboard_url,
        company_url=company_url,
    )
    _send(f'¡Bienvenido a Turnex! Tu negocio {company.name} ya está activo', [admin.email], body)


PASSWORD_RESET_BODY = """\
Hola {{ name }},

Recibimos una solicitud para restablecer la contraseña de tu cuenta en Turnex.

Hacé clic en el siguiente link para elegir una nueva contraseña:
  {{ reset_url }}

Este link es válido por 2 horas. Si no solicitaste el cambio, ignorá este mensaje.

El equipo de Turnex
"""

def send_password_reset(user, reset_url: str) -> None:
    name = getattr(user, 'name', None) or getattr(user, 'full_name', 'Usuario')
    body = _render(PASSWORD_RESET_BODY, name=name, reset_url=reset_url)
    _send('Restablecé tu contraseña — Turnex', [user.email], body)


TRIAL_WARNING_BODY = """\
Hola {{ name }},

Tu período de prueba de Turnex para "{{ company }}" vence en {{ days }} día{{ 's' if days != 1 else '' }}.

Para no perder el acceso al panel ni la posibilidad de recibir turnos online,
activá tu plan antes del {{ expires }}.

¿Querés seguir usando Turnex? Respondé este email y te ayudamos.

El equipo de Turnex
"""

def send_trial_warning(admin, company, days_left: int) -> None:
    expires_str = company.trial_expires_at.strftime('%d/%m/%Y') if company.trial_expires_at else '—'
    body = _render(
        TRIAL_WARNING_BODY,
        name=admin.name,
        company=company.name,
        days=days_left,
        expires=expires_str,
    )
    _send(
        f'Tu prueba de Turnex vence en {days_left} día{"s" if days_left != 1 else ""} — {company.name}',
        [admin.email],
        body,
    )


REMINDER_BODY = """\
Hola {{ name }},

Te recordamos que mañana tenés un turno en {{ company }}:

  Servicio:     {{ service }}
  Profesional:  {{ employee }}
  Fecha:        {{ date }}
  Hora:         {{ time }}
  Dirección:    {{ address }}

¿Necesitás cancelar o reprogramar? Entrá acá:
  {{ manage_url }}

¡Te esperamos!
{{ company }}
"""

PLAN_REQUEST_BODY = """\
Nuevo pedido desde "Mi plan":

  Negocio:      {{ company }} (/{{ slug }})
  Pedido:       {{ kind_label }}
  Plan actual:  {{ current_plan }}
{%- if requested_plan %}
  Plan pedido:  {{ requested_plan }}
{%- endif %}
  Pedido por:   {{ admin_name }} <{{ admin_email }}>
{%- if message %}

Mensaje:
{{ message }}
{%- endif %}

Aplicalo desde Plataforma y marcalo como resuelto:
  {{ platform_url }}
"""


def send_plan_request(plan_request, platform_url: str) -> None:
    """Avisa a los usuarios de plataforma de un pedido de cambio de plan o baja."""
    from ..models import PlatformUser
    recipients = [u.email for u in PlatformUser.query.filter_by(active=True).all() if u.email]
    if not recipients:
        return
    company = plan_request.company
    admin = plan_request.admin_user
    kind_label = 'Cambio de plan' if plan_request.kind == 'CHANGE' else 'Baja de la cuenta'
    body = _render(
        PLAN_REQUEST_BODY,
        company=company.name, slug=company.slug, kind_label=kind_label,
        current_plan=plan_request.current_plan or '—', requested_plan=plan_request.requested_plan,
        admin_name=admin.name if admin else '—', admin_email=admin.email if admin else '—',
        message=plan_request.message, platform_url=platform_url,
    )
    _send(f'Turnex · {kind_label}: {company.name}', recipients, body)


def send_reminder(appointment, manage_url: str) -> None:
    """Manda el recordatorio 24h antes al cliente (guest o registrado)."""
    recipient = None
    if appointment.customer_id and appointment.customer:
        name      = appointment.customer.full_name
        recipient = appointment.customer.email
    elif appointment.guest_email:
        name      = appointment.guest_name or 'Cliente'
        recipient = appointment.guest_email
    if not recipient:
        return

    company = appointment.company
    body = _render(
        REMINDER_BODY,
        name=name,
        company=company.name,
        service=appointment.service.name  if appointment.service  else '—',
        employee=appointment.employee.name if appointment.employee else '—',
        date=appointment.start_dt.strftime('%d/%m/%Y'),
        time=appointment.start_dt.strftime('%H:%M'),
        address=company.full_address or 'A confirmar con el negocio',
        manage_url=manage_url,
    )
    _send(
        f'Recordatorio de turno — {appointment.start_dt.strftime("%d/%m")} a las {appointment.start_dt.strftime("%H:%M")} en {company.name}',
        [recipient],
        body,
    )
