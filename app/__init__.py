import hmac
import os
from flask import Flask, render_template
from werkzeug.middleware.proxy_fix import ProxyFix
from .extensions import db, login_manager, csrf, limiter, mail, migrate
from .models import AdminUser, Customer, PlatformUser, session_fingerprint
from .blueprints.public import public_bp
from .blueprints.admin import admin_bp
from .blueprints.auth import auth_bp
from .blueprints.platform import platform_bp
from .blueprints.onboarding import onboarding_bp
from .blueprints.cron import cron_bp
from .blueprints.media import media_bp
from .seed import seed_if_empty
from .timeutils import utc_to_ar
from .utils import css_color, format_ars, dia_corto, mes_corto, safe_url
from .schema import MIGRATIONS_DIR, init_schema
from .tasks import env_flag


def create_app():
    app = Flask(__name__, instance_relative_config=True)
    os.makedirs(app.instance_path, exist_ok=True)

    # ── Configuracion core ──────────────────────────────────────────────────
    is_production = os.getenv('FLASK_ENV', '').lower() == 'production'

    secret = os.getenv('SECRET_KEY')
    if not secret:
        if is_production:
            raise RuntimeError(
                'SECRET_KEY no está configurada. Es obligatoria en producción '
                '(FLASK_ENV=production) — generá una con: '
                'python3 -c "import secrets; print(secrets.token_hex(32))"'
            )
        import warnings
        warnings.warn(
            'SECRET_KEY no configurada. Usando clave de desarrollo — NO apta para produccion.',
            stacklevel=2,
        )
        secret = 'dev-secret-CHANGE-ME-in-production'

    app.config['SECRET_KEY'] = secret

    # ── Detrás del proxy de Railway/Render ───────────────────────────────────
    # El proxy recibe HTTPS y le pasa el pedido a la app por HTTP, avisando el
    # original en cabeceras X-Forwarded-*. Sin ProxyFix la app se cree en
    # http:// → la conexión con Google Calendar falla (OAuth exige https), los
    # links de los mails salen con http:// y el límite de intentos cuenta a
    # todos los clientes como si fueran la misma IP (la del proxy).
    # TRUSTED_PROXIES = cantidad de proxies delante de la app (1 en producción).
    # En 0 no se confía en esas cabeceras (así nadie puede falsificarlas si la
    # app queda expuesta sin proxy).
    trusted_proxies = int(os.getenv('TRUSTED_PROXIES', '1' if is_production else '0'))
    if trusted_proxies > 0:
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=trusted_proxies, x_proto=trusted_proxies,
                                x_host=trusted_proxies, x_port=trusted_proxies)
    if is_production:
        app.config['PREFERRED_URL_SCHEME'] = 'https'
    app.config['WTF_CSRF_ENABLED'] = True
    app.config['WTF_CSRF_TIME_LIMIT'] = 3600

    # ── Cookies de sesión ────────────────────────────────────────────────────
    app.config['SESSION_COOKIE_HTTPONLY'] = True
    app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'
    app.config['SESSION_COOKIE_SECURE'] = is_production
    app.config['REMEMBER_COOKIE_HTTPONLY'] = True
    app.config['REMEMBER_COOKIE_SAMESITE'] = 'Lax'
    app.config['REMEMBER_COOKIE_SECURE'] = is_production

    # Límite duro de tamaño de request (protege contra DoS por uploads gigantes,
    # más allá del chequeo de 2MB que hacemos a mano en cada endpoint de imagen)
    app.config['MAX_CONTENT_LENGTH'] = 8 * 1024 * 1024  # 8MB

    # ── Base de datos ───────────────────────────────────────────────────────
    db_url = os.getenv('DATABASE_URL', 'sqlite:///' + os.path.join(app.instance_path, 'turnex.db'))
    if db_url.startswith('postgres://'):
        db_url = db_url.replace('postgres://', 'postgresql+psycopg://', 1)
    elif db_url.startswith('postgresql://'):
        db_url = db_url.replace('postgresql://', 'postgresql+psycopg://', 1)
    app.config['SQLALCHEMY_DATABASE_URI'] = db_url
    if not db_url.startswith('sqlite'):
        # Neon/Render cortan las conexiones quietas (la base "se duerme"): revisar
        # cada conexión antes de usarla y renovarlas cada 5 minutos evita el
        # error 500 de la primera visita después de un rato sin uso.
        app.config['SQLALCHEMY_ENGINE_OPTIONS'] = {'pool_pre_ping': True, 'pool_recycle': 280}
    app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False

    # ── Email (Flask-Mail) ──────────────────────────────────────────────────
    app.config['MAIL_SERVER']          = os.getenv('MAIL_SERVER', 'smtp.gmail.com')
    app.config['MAIL_PORT']            = int(os.getenv('MAIL_PORT', '587'))
    app.config['MAIL_USE_TLS']         = os.getenv('MAIL_USE_TLS', 'true').lower() == 'true'
    app.config['MAIL_USERNAME']        = os.getenv('MAIL_USERNAME', '')
    app.config['MAIL_PASSWORD']        = os.getenv('MAIL_PASSWORD', '')
    app.config['MAIL_DEFAULT_SENDER']  = os.getenv('MAIL_DEFAULT_SENDER', os.getenv('MAIL_USERNAME', 'noreply@turnex.com'))

    # ── Extensiones ─────────────────────────────────────────────────────────
    db.init_app(app)
    login_manager.init_app(app)
    login_manager.login_view = 'auth.customer_login'
    csrf.init_app(app)
    # Límite de intentos (login, reservas): con REDIS_URL se comparte entre todos
    # los procesos; sin Redis vive en la memoria de cada proceso, por eso el
    # Procfile arranca un solo proceso (con varios hilos) por defecto.
    # Cola de tareas (mails y Google Calendar) en Redis: ver app/tasks.py
    app.config['REDIS_URL'] = os.getenv('REDIS_URL') or None
    app.config['USE_TASK_QUEUE'] = env_flag('USE_TASK_QUEUE')
    if app.config['USE_TASK_QUEUE'] and not app.config['REDIS_URL']:
        app.logger.warning('USE_TASK_QUEUE=1 pero falta REDIS_URL: los mails y Google Calendar se hacen sin cola.')
    storage = os.getenv('RATELIMIT_STORAGE_URI') or os.getenv('REDIS_URL') or 'memory://'
    app.config['RATELIMIT_STORAGE_URI'] = storage
    app.config['RATELIMIT_SWALLOW_ERRORS'] = True   # si Redis se cae, no se bloquea el login
    if storage == 'memory://' and int(os.getenv('WEB_CONCURRENCY', '1') or 1) > 1:
        print('⚠ Límite de intentos en memoria con WEB_CONCURRENCY > 1: cada proceso cuenta por separado. '
              'Configurá REDIS_URL o dejá WEB_CONCURRENCY=1.')
    limiter.init_app(app)
    mail.init_app(app)
    if is_production and not app.config['MAIL_USERNAME']:
        app.logger.warning(
            'MAIL_USERNAME no está configurado: NO se envían mails (confirmaciones, '
            'recordatorios, recuperación de contraseña). Ver README > Variables de entorno.'
        )

    @login_manager.user_loader
    def load_user(user_id: str):
        """Se ejecuta en cada request con sesión. Formato: 'tipo:id:huella'.
        Devuelve None (= sesión cerrada) si el usuario ya no existe, fue
        desactivado o cambió su contraseña desde que inició sesión."""
        try:
            kind, raw_id, fingerprint = user_id.split(':', 2)
            uid = int(raw_id)
        except (ValueError, AttributeError):
            return None  # sesiones con el formato viejo: se pide volver a ingresar
        model = {'platform': PlatformUser, 'admin': AdminUser, 'customer': Customer}.get(kind)
        user = db.session.get(model, uid) if model else None
        if user is None:
            return None
        if not getattr(user, 'active', True):
            return None
        if not hmac.compare_digest(fingerprint, session_fingerprint(user.password_hash)):
            return None
        return user

    # ── Blueprints ────────────────────────────────────────────────────────────
    app.register_blueprint(public_bp)
    app.register_blueprint(admin_bp)
    app.register_blueprint(auth_bp)
    app.register_blueprint(platform_bp)
    app.register_blueprint(onboarding_bp)
    app.register_blueprint(cron_bp)
    # El cron lo llama un servicio externo (sin sesión ni formulario): se protege
    # con CRON_SECRET, no con CSRF. Sin esto, el POST devolvía 400.
    csrf.exempt(cron_bp)
    app.register_blueprint(media_bp)
    from .cli import imagenes_cli
    app.cli.add_command(imagenes_cli)

    # ── Hora de Argentina en plantillas ──────────────────────────────────────
    # Las marcas del sistema (created_at, vencimientos) se guardan en UTC:
    # {{ fecha|hora_ar }} las muestra en hora de Argentina.
    app.add_template_filter(utc_to_ar, 'hora_ar')
    app.add_template_filter(format_ars, 'ars')
    app.add_template_filter(dia_corto, 'dia_corto')
    app.add_template_filter(mes_corto, 'mes_corto')
    app.add_template_filter(safe_url, 'safe_url')
    app.add_template_filter(css_color, 'css_color')

    # ── Planes: funciones y límites disponibles en todas las plantillas ──────
    from . import plans as plans_mod
    from .utils import PROVINCIAS_AR, phone_digits, tel_href, whatsapp_number
    from .services.google_calendar import GOOGLE_EVENT_COLORS, employee_color_id
    app.jinja_env.globals['google_color'] = lambda emp: GOOGLE_EVENT_COLORS[employee_color_id(emp)]
    app.jinja_env.filters['digits'] = phone_digits
    app.jinja_env.filters['whatsapp'] = whatsapp_number
    app.jinja_env.filters['tel_href'] = tel_href
    app.jinja_env.globals['PROVINCIAS_AR'] = PROVINCIAS_AR
    app.jinja_env.globals.update(
        plan_has=plans_mod.plan_has, plan_limit=plans_mod.plan_limit, plan_code=plans_mod.plan_code,
        plan_bullets=plans_mod.plan_bullets, minimum_plan_for=plans_mod.minimum_plan_for,
        plan_comparison=plans_mod.COMPARISON, PLAN_CODES=plans_mod.PLAN_CODES,
        PF={'google': plans_mod.GOOGLE_CALENDAR, 'penalty': plans_mod.CANCEL_PENALTY,
            'payments': plans_mod.APPOINTMENT_PAYMENTS, 'branding': plans_mod.BRANDING,
            'csv': plans_mod.EXPORT_CSV, 'audit': plans_mod.AUDIT_LOG},
    )

    # ── Cabeceras de seguridad HTTP ──────────────────────────────────────────
    @app.after_request
    def set_security_headers(response):
        response.headers['X-Frame-Options'] = 'DENY'
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['Referrer-Policy'] = 'strict-origin-when-cross-origin'
        response.headers['Permissions-Policy'] = 'geolocation=(), microphone=(), camera=()'
        response.headers['Content-Security-Policy'] = (
            "default-src 'self'; "
            "script-src 'self' 'unsafe-inline' cdn.jsdelivr.net; "
            "style-src 'self' 'unsafe-inline' cdn.jsdelivr.net; "
            "img-src 'self' data: https:; "
            "font-src 'self' data:; "
            "frame-ancestors 'none'; "
            "object-src 'none'; "
            "base-uri 'self'"
        )
        if is_production:
            response.headers['Strict-Transport-Security'] = 'max-age=31536000; includeSubDomains'
        return response

    # ── Manejadores de error ──────────────────────────────────────────────────
    @app.errorhandler(404)
    def not_found(e):
        return render_template('errors/404.html'), 404

    @app.errorhandler(403)
    def forbidden(e):
        return render_template('errors/403.html'), 403

    @app.errorhandler(429)
    def rate_limited(e):
        return render_template('errors/429.html'), 429

    @app.errorhandler(500)
    def server_error(e):
        return render_template('errors/500.html'), 500

    # ── DB y seed ─────────────────────────────────────────────────────────────
    # Esquema con migraciones de Alembic (carpeta migrations/). Ver schema.py y
    # README > "Cambios en la base de datos".
    migrate.init_app(app, db, directory=MIGRATIONS_DIR, render_as_batch=True)
    with app.app_context():
        init_schema()
        seed_if_empty()

    return app
