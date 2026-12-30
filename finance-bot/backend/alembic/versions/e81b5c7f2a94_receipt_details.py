"""discount, payment, photo and unsaved receipts

Revision ID: e81b5c7f2a94
Revises: c3f8a1d94e60
Create Date: 2026-12-30 23:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'e81b5c7f2a94'
down_revision: Union[str, Sequence[str], None] = 'c3f8a1d94e60'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table('receipts') as table:
        table.alter_column('fiscal_key', existing_type=sa.String(200), nullable=True)
        table.alter_column('url', existing_type=sa.String(300), nullable=True)
        table.add_column(sa.Column('discount_tiyin', sa.BigInteger(), nullable=False, server_default='0'))
        table.add_column(sa.Column('payment', sa.String(10), nullable=False, server_default=''))
        table.add_column(sa.Column('timed', sa.Boolean(), nullable=False, server_default='0'))
        table.add_column(sa.Column('photo', sa.String(100), nullable=False, server_default=''))
        table.add_column(sa.Column('photo_hash', sa.String(64), nullable=False, server_default=''))
    op.add_column('receipt_items', sa.Column('discount_tiyin', sa.BigInteger(), nullable=False,
                                             server_default='0'))
    op.create_table(
        'receipt_drafts',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('user_id', sa.Integer(), nullable=False),
        sa.Column('transaction_id', sa.Integer(), nullable=True),
        sa.Column('data', sa.JSON(), nullable=False),
        sa.Column('photo', sa.String(100), nullable=False),
        sa.Column('photo_hash', sa.String(64), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['transaction_id'], ['transactions.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_receipt_drafts_user_id', 'receipt_drafts', ['user_id'])
    # Старые чеки с QR: время в них точное
    op.execute("UPDATE receipts SET timed = 1")
    # Старые чеки без номера тоже должны быть в истории. Время считаем настоящим, если оно
    # отличается от минуты записи и от полудня (07:00 UTC), который ставили вместо неизвестного
    op.execute("""
        INSERT INTO receipts (user_id, transaction_id, timed)
        SELECT t.user_id, t.id,
               abs(strftime('%s', t.created_at) - strftime('%s', t.happened_at)) > 120
               AND strftime('%H:%M:%S', t.happened_at) <> '07:00:00'
        FROM transactions t
        WHERE t.source = 'receipt_photo'
          AND NOT EXISTS (SELECT 1 FROM receipts r WHERE r.transaction_id = t.id)
    """)


def downgrade() -> None:
    op.drop_index('ix_receipt_drafts_user_id', 'receipt_drafts')
    op.drop_table('receipt_drafts')
    with op.batch_alter_table('receipt_items') as table:
        table.drop_column('discount_tiyin')
    op.execute("DELETE FROM receipts WHERE fiscal_key IS NULL")
    with op.batch_alter_table('receipts') as table:
        for column in ('discount_tiyin', 'payment', 'timed', 'photo', 'photo_hash'):
            table.drop_column(column)
        table.alter_column('fiscal_key', existing_type=sa.String(200), nullable=False)
        table.alter_column('url', existing_type=sa.String(300), nullable=False)
