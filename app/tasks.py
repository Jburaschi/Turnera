"""Tareas en segundo plano: mails y Google Calendar.

Con USE_TASK_QUEUE=1 y REDIS_URL, las tareas van a una cola en Redis (RQ) y
las procesa un proceso aparte (`python worker.py`, ver Procfile). Así:
  - el cliente no espera a Google ni al servidor de mail;
  - si el mail o Google fallan, se reintenta solo (a los 30 s, 2 min y 10 min);
  - un redeploy no pierde los mails pendientes (quedan en Redis);
  - podés tener varios procesos web sin que cada uno abra sus propios hilos.

Sin cola (no hay Redis, no hay worker o Redis no responde) todo sigue andando
como antes: los mails en un hilo del proceso web y Google en el momento.

Importante: activá USE_TASK_QUEUE recién cuando el worker esté corriendo; si
no, las tareas quedan esperando en Redis y no sale ningún mail.
"""
from __future__ import annotations

import os

from flask import current_app

QUEUE_NAME = 'turnex'
RETRY_INTERVALS = [30, 120, 600]      # segundos entre reintentos
JOB_TIMEOUT = 120                     # segundos máximos por tarea


def queue_enabled(app=None) -> bool:
    app = app or current_app
    return bool(app.config.get('USE_TASK_QUEUE') and app.config.get('REDIS_URL'))


def get_queue(app=None):
    """La cola de RQ (una conexión por proceso), o None si no está activada."""
    app = app or current_app
    if not queue_enabled(app):
        return None
    queue = app.extensions.get('turnex_queue')
    if queue is None:
        from redis import Redis
        from rq import Queue
        conn = Redis.from_url(app.config['REDIS_URL'], socket_timeout=5, socket_connect_timeout=5)
        queue = Queue(QUEUE_NAME, connection=conn, default_timeout=JOB_TIMEOUT)
        app.extensions['turnex_queue'] = queue
    return queue


def enqueue(func, *args) -> bool:
    """Manda `func(*args)` a la cola. Devuelve False si no hay cola o si Redis
    no respondió: en ese caso quien llama hace la tarea por su cuenta."""
    queue = get_queue()
    if queue is None:
        return False
    try:
        from rq import Retry
        queue.enqueue(func, *args, retry=Retry(max=len(RETRY_INTERVALS), interval=RETRY_INTERVALS))
        return True
    except Exception:
        current_app.logger.exception('No se pudo encolar %s: se hace sin cola', getattr(func, '__name__', func))
        return False


def queue_status(app=None) -> dict:
    """Para /internal/cron/health: si la cola está activa y cuántas tareas esperan o fallaron."""
    queue = get_queue(app)
    if queue is None:
        return {'enabled': False}
    try:
        return {'enabled': True, 'pending': queue.count, 'failed': queue.failed_job_registry.count}
    except Exception as exc:
        return {'enabled': True, 'error': str(exc)}


# ── Las tareas (las ejecuta el worker, dentro del contexto de la app) ─────────
def deliver_email_job(subject: str, recipients: list[str], body: str) -> None:
    from .services.email_service import deliver_or_raise
    deliver_or_raise(current_app._get_current_object(), subject, recipients, body)


def google_event_job(action: str, appointment_id: int) -> None:
    """action: 'ensure' (crear o actualizar) o 'delete'."""
    from .extensions import db
    from .models import Appointment
    from .services import google_calendar as gc
    appointment = db.session.get(Appointment, appointment_id)
    if appointment is None:
        return
    try:
        (gc._ensure_google_event if action == 'ensure' else gc._delete_google_event)(appointment)
    except Exception:
        db.session.rollback()
        raise                      # RQ lo reintenta


# ── Worker ────────────────────────────────────────────────────────────────────
def run_worker(app) -> None:
    """Procesa la cola para siempre. Usa SimpleWorker (sin fork por tarea): las
    tareas son cortas y así comparten la conexión a la base de forma segura."""
    from rq import SimpleWorker
    from .extensions import db

    queue = get_queue(app)
    if queue is None:
        raise SystemExit('Para el worker hacen falta REDIS_URL y USE_TASK_QUEUE=1.')

    class AppWorker(SimpleWorker):
        def perform_job(self, job, queue):
            with app.app_context():
                try:
                    return super().perform_job(job, queue)
                finally:
                    db.session.remove()

    with app.app_context():
        AppWorker([queue], connection=queue.connection).work(with_scheduler=True)


def env_flag(name: str) -> bool:
    return os.getenv(name, '').strip().lower() in ('1', 'true', 'yes', 'si', 'sí')
