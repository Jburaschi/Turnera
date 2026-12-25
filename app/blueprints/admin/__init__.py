"""Panel del negocio (/admin/...).

Antes era un solo archivo de ~1.500 líneas; ahora cada parte vive en su módulo:
  helpers.py      constantes, permisos y funciones compartidas
  dashboard.py    la pantalla del panel (una sección por ?section=)
  sections.py     los datos de cada sección (solo se calcula la que se muestra)
  agenda.py       turnos: CSV, horarios libres, manuales, estados, pagos, historial
  catalog.py      prestaciones y profesionales
  customers.py    clientes
  business.py     perfil del negocio, reglas, bloqueos y feriados
  integrations.py Google Calendar
  account.py      mi plan, pagos de la suscripción y equipo
"""
from flask import Blueprint

admin_bp = Blueprint('admin', __name__, url_prefix='/admin')

from ...services.platform_audit import register_impersonation_logging  # noqa: E402
register_impersonation_logging(admin_bp)

# Registran sus rutas en admin_bp al importarse.
from . import helpers, dashboard, agenda, catalog, customers, business, integrations, account  # noqa: E402,F401
