"""quantity in receipts and uzum prices

Revision ID: 5b7d20c9e1aa
Revises: 0e149c4f0bf4
Create Date: 2026-12-30 16:30:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '5b7d20c9e1aa'
down_revision: Union[str, Sequence[str], None] = '0e149c4f0bf4'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('receipt_items',
                  sa.Column('quantity', sa.Float(), server_default='1', nullable=False))
    op.create_table('uzum_prices',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('user_id', sa.Integer(), nullable=False),
    sa.Column('name', sa.String(length=200), nullable=False),
    sa.Column('title', sa.String(length=200), nullable=False),
    sa.Column('url', sa.String(length=500), nullable=False),
    sa.Column('price_tiyin', sa.BigInteger(), nullable=False),
    sa.Column('checked_at', sa.DateTime(), nullable=False),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('user_id', 'name')
    )


def downgrade() -> None:
    op.drop_table('uzum_prices')
    op.drop_column('receipt_items', 'quantity')
