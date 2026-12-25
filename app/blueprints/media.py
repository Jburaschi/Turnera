from flask import Blueprint, Response, abort, redirect
from ..models import UploadedImage
from ..services.storage import external_url

media_bp = Blueprint('media', __name__)


@media_bp.route('/media/<int:image_id>')
def serve_image(image_id):
    image = UploadedImage.query.get(image_id)
    if not image:
        abort(404)
    if image.storage_key:
        # Está en el bucket (S3/R2): que la sirva el almacenamiento.
        url, permanent = external_url(image)
        response = redirect(url, code=301 if permanent else 302)
        response.headers['Cache-Control'] = ('public, max-age=31536000, immutable' if permanent
                                             else 'private, max-age=600')
        return response
    if not image.data:
        abort(404)
    response = Response(image.data, mimetype=image.mime_type)
    # Cache largo: cada subida nueva genera un id nuevo (no se pisa el mismo id),
    # así que es seguro cachear agresivo sin riesgo de mostrar una imagen vieja.
    response.headers['Cache-Control'] = 'public, max-age=31536000, immutable'
    return response
