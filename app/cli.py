"""Comandos de mantenimiento:  flask --app app:create_app <comando>"""
import click
from flask.cli import AppGroup

imagenes_cli = AppGroup('imagenes', help='Imágenes subidas (logos y fotos).')


@imagenes_cli.command('mover')
@click.option('--lote', default=50, show_default=True, help='Imágenes por tanda.')
def mover_imagenes(lote):
    """Pasa al bucket S3/R2 las imágenes que están guardadas en la base."""
    from .services.storage import move_images_to_bucket
    try:
        result = move_images_to_bucket(batch_size=lote, log=click.echo)
    except RuntimeError as exc:
        raise click.ClickException(str(exc))
    click.echo(f"Listo: {result['moved']} movidas, {result['failed']} con error.")
    if result['failed']:
        raise SystemExit(1)


@imagenes_cli.command('estado')
def estado_imagenes():
    """Cuántas imágenes hay en la base y cuántas en el bucket."""
    from .extensions import db
    from .models import UploadedImage
    from .services.storage import bucket_enabled
    total = db.session.query(UploadedImage.id).count()
    in_bucket = UploadedImage.query.filter(UploadedImage.storage_key.isnot(None)).count()
    click.echo(f'Bucket configurado: {"sí" if bucket_enabled() else "no"}')
    click.echo(f'Imágenes: {total} · en el bucket: {in_bucket} · en la base: {total - in_bucket}')
