"""ventana de reserva

Anticipación mínima y días máximos para reservar online (company_config).
Las bases existentes quedan como antes: sin anticipación y sin límite.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-18 02:45:31.454770

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = '0003'
down_revision = '0002'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('company_config', schema=None) as batch_op:
        batch_op.add_column(sa.Column('min_notice_minutes', sa.Integer(), server_default='0', nullable=False))
        batch_op.add_column(sa.Column('max_days_ahead', sa.Integer(), nullable=True))



def downgrade():
    with op.batch_alter_table('company_config', schema=None) as batch_op:
        batch_op.drop_column('max_days_ahead')
        batch_op.drop_column('min_notice_minutes')

