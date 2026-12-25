"""Worker de la cola de tareas (mails y Google Calendar).

Uso:  python worker.py
Necesita las mismas variables que la app web, más REDIS_URL y USE_TASK_QUEUE=1.
En Railway/Render va como un servicio aparte con este comando (ver README).
"""
from app import create_app
from app.tasks import run_worker

if __name__ == '__main__':
    run_worker(create_app())
