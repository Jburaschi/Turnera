"""Esquema de la base de datos: crear, actualizar y migrar.

Se usa Alembic (con Flask-Migrate); las migraciones están en la carpeta
migrations/ del proyecto. Al arrancar, la app deja la base al día sola:

- Base vacía (instalación nueva): crea todas las tablas desde los modelos y la
  marca con la última migración.
- Base de antes de Alembic (la que ya tenías en producción): le agrega lo que
  le falte con los ajustes viejos de sqlite_migrations.py, la marca con la
  migración inicial ("0001") y aplica las que vengan después.
- Base con Alembic: aplica las migraciones pendientes.

Para cambiar un modelo (agregar una columna, una tabla, etc.):
    flask --app app:create_app db migrate -m "qué cambió"
revisás el archivo que se crea en migrations/versions/ y lo subís junto con el
cambio del modelo. Al desplegar, la app aplica la migración al arrancar.
"""
from __future__ import annotations

import os
from contextlib import contextmanager

from flask_migrate import stamp, upgrade
from sqlalchemy import inspect, text

from .extensions import db

MIGRATIONS_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'migrations')
BASELINE_REVISION = '0001'      # el esquema tal como estaba al pasar a Alembic
_PG_LOCK_ID = 7342001           # número cualquiera, fijo: identifica este lock


@contextmanager
def _schema_lock(engine):
    """En Postgres, si arrancan varios procesos a la vez (varios workers o un
    deploy con dos réplicas), solo uno toca el esquema; los demás esperan."""
    if engine.dialect.name != 'postgresql':
        yield
        return
    with engine.connect() as conn:
        conn.execute(text('SELECT pg_advisory_lock(:k)'), {'k': _PG_LOCK_ID})
        try:
            yield
        finally:
            conn.execute(text('SELECT pg_advisory_unlock(:k)'), {'k': _PG_LOCK_ID})


def _upgrade_legacy_schema(engine) -> None:
    """Lleva una base de antes de Alembic al esquema de la migración 0001."""
    from .sqlite_migrations import (
        ensure_booking_indexes, ensure_new_columns, ensure_performance_indexes, run_sqlite_migrations)
    db.create_all()                    # tablas que falten (no toca las que existen)
    try:
        run_sqlite_migrations(engine)
    except Exception as exc:
        print(f'⚠ Error corriendo migraciones: {exc}')
    ensure_new_columns(engine)
    ensure_booking_indexes(engine)
    ensure_performance_indexes(engine)


def init_schema() -> None:
    """Deja la base al día. Llamar dentro de un app context."""
    engine = db.engine
    with _schema_lock(engine):
        tables = set(inspect(engine).get_table_names())
        if 'alembic_version' in tables:
            upgrade(directory=MIGRATIONS_DIR)
        elif not tables:
            db.create_all()
            stamp(directory=MIGRATIONS_DIR)                              # última migración
        else:
            print('ℹ Base sin migraciones: se completa el esquema y se marca como 0001.')
            _upgrade_legacy_schema(engine)
            stamp(directory=MIGRATIONS_DIR, revision=BASELINE_REVISION)
            upgrade(directory=MIGRATIONS_DIR)
