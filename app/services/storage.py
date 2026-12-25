"""Dónde se guardan las imágenes subidas (logos, portadas, fotos).

- Sin configurar nada: como siempre, los bytes van a la base de datos.
- Con S3_BUCKET (Amazon S3, Cloudflare R2, Backblaze B2 o cualquier servicio
  compatible con S3): los bytes van al bucket y la base guarda solo la ruta
  (storage_key). Así la base no crece con cada foto y las imágenes las sirve
  el almacenamiento, no la app.

En los dos casos la imagen se sigue pidiendo en /media/<id> (los links ya
guardados en logos y fotos no cambian). Si está en el bucket, /media/<id>
redirige a su dirección pública (S3_PUBLIC_URL) o, si el bucket es privado,
a un link firmado que dura una hora.

Si el bucket falla al subir, la imagen se guarda en la base para no perderla.
Para pasar al bucket las imágenes que ya están en la base:
    flask --app app:create_app imagenes mover
"""
from __future__ import annotations

import os
import uuid

from flask import current_app, url_for

from ..extensions import db
from ..models import UploadedImage

_EXT = {'image/png': 'png', 'image/jpeg': 'jpg'}
SIGNED_URL_SECONDS = 3600


def _config():
    return {
        'bucket': os.getenv('S3_BUCKET', '').strip(),
        'endpoint': os.getenv('S3_ENDPOINT_URL', '').strip() or None,
        'region': os.getenv('S3_REGION', '').strip() or 'auto',
        'key_id': os.getenv('S3_ACCESS_KEY_ID', '').strip() or None,
        'secret': os.getenv('S3_SECRET_ACCESS_KEY', '').strip() or None,
        'public_url': os.getenv('S3_PUBLIC_URL', '').strip().rstrip('/'),
    }


def bucket_enabled() -> bool:
    return bool(_config()['bucket'])


def _client():
    """Cliente S3 (uno por proceso). Separado para poder reemplazarlo en las pruebas."""
    app = current_app._get_current_object()
    client = app.extensions.get('turnex_s3')
    if client is None:
        import boto3
        from botocore.config import Config
        cfg = _config()
        client = boto3.client(
            's3', endpoint_url=cfg['endpoint'], region_name=cfg['region'],
            aws_access_key_id=cfg['key_id'], aws_secret_access_key=cfg['secret'],
            config=Config(connect_timeout=5, read_timeout=20, retries={'max_attempts': 3}),
        )
        app.extensions['turnex_s3'] = client
    return client


def _new_key(company_id: int, mime_type: str) -> str:
    return f'companies/{company_id}/{uuid.uuid4().hex}.{_EXT.get(mime_type, "bin")}'


def _upload(key: str, data: bytes, mime_type: str) -> None:
    _client().put_object(Bucket=_config()['bucket'], Key=key, Body=data, ContentType=mime_type,
                         CacheControl='public, max-age=31536000, immutable')


def save_image(company_id: int, mime_type: str, data: bytes) -> str:
    """Guarda una imagen ya validada (png/jpg) y devuelve su URL (/media/<id>).
    Hace flush para tener el id; el commit lo hace quien llama."""
    image = UploadedImage(company_id=company_id, mime_type=mime_type)
    if bucket_enabled():
        key = _new_key(company_id, mime_type)
        try:
            _upload(key, data, mime_type)
            image.storage_key = key
        except Exception:
            current_app.logger.exception('No se pudo subir la imagen al bucket: se guarda en la base')
    if not image.storage_key:
        image.data = data
    db.session.add(image)
    db.session.flush()
    return url_for('media.serve_image', image_id=image.id)


def external_url(image) -> tuple[str | None, bool]:
    """(url, es_permanente) de una imagen que está en el bucket."""
    if not image.storage_key:
        return None, False
    cfg = _config()
    if cfg['public_url']:
        return f"{cfg['public_url']}/{image.storage_key}", True
    url = _client().generate_presigned_url(
        'get_object', Params={'Bucket': cfg['bucket'], 'Key': image.storage_key},
        ExpiresIn=SIGNED_URL_SECONDS)
    return url, False


def move_images_to_bucket(batch_size: int = 50, log=print) -> dict:
    """Pasa al bucket las imágenes guardadas en la base y libera ese espacio.
    Se puede cortar y volver a correr: sigue con las que falten."""
    if not bucket_enabled():
        raise RuntimeError('Configurá S3_BUCKET (y las credenciales) antes de mover las imágenes.')
    moved = failed = 0
    last_id = 0
    while True:
        batch = (UploadedImage.query.filter(UploadedImage.storage_key.is_(None), UploadedImage.id > last_id)
                 .order_by(UploadedImage.id).limit(batch_size).all())
        if not batch:
            break
        for image in batch:
            last_id = image.id
            if not image.data:
                continue
            key = _new_key(image.company_id, image.mime_type)
            try:
                _upload(key, image.data, image.mime_type)
            except Exception as exc:
                failed += 1
                log(f'⚠ Imagen {image.id}: no se pudo subir ({exc})')
                continue
            image.storage_key = key
            image.data = None
            moved += 1
        db.session.commit()
        log(f'… {moved} movidas hasta ahora')
    return {'moved': moved, 'failed': failed}
