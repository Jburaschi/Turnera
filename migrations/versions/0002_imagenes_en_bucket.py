"""imagenes en bucket

Las imágenes pueden estar en un bucket S3/R2: se agrega storage_key y data
pasa a ser opcional (ver app/services/storage.py). No toca los datos.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-17 19:37:27.836346

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = '0002'
down_revision = '0001'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('uploaded_image', schema=None) as batch_op:
        batch_op.add_column(sa.Column('storage_key', sa.String(length=300), nullable=True))
        batch_op.alter_column('data',
               existing_type=sa.LargeBinary(),
               nullable=True)



def downgrade():
    with op.batch_alter_table('uploaded_image', schema=None) as batch_op:
        batch_op.alter_column('data',
               existing_type=sa.LargeBinary(),
               nullable=False)
        batch_op.drop_column('storage_key')

