"""seven categories instead of twelve

Revision ID: 9c41e7a2d5b3
Revises: 5b7d20c9e1aa
Create Date: 2026-12-30 18:30:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '9c41e7a2d5b3'
down_revision: Union[str, Sequence[str], None] = '5b7d20c9e1aa'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

NEW = {'cafe': 'food', 'delivery': 'food', 'home': 'comm', 'subs': 'fun',
       'health': 'other', 'transfer': 'other', 'fee': 'other'}


def upgrade() -> None:
    db = op.get_bind()
    for old, new in NEW.items():
        for table in ('transactions', 'rules'):
            db.execute(sa.text(f'UPDATE {table} SET category = :new WHERE category = :old'),
                       {'new': new, 'old': old})
    # Лимиты объединённых категорий складываем: на категорию может быть только один
    # Сначала удаляем лишние, потом переименовываем, иначе помешает UNIQUE
    groups = {}
    for id_, user, category, amount in db.execute(
            sa.text('SELECT id, user_id, category, amount_tiyin FROM limits ORDER BY id')).all():
        groups.setdefault((user, NEW.get(category, category)), []).append((id_, amount))
    for rows in groups.values():
        for id_, _ in rows[1:]:
            db.execute(sa.text('DELETE FROM limits WHERE id = :id'), {'id': id_})
    for (_, category), rows in groups.items():
        db.execute(sa.text('UPDATE limits SET category = :c, amount_tiyin = :a WHERE id = :id'),
                   {'c': category, 'a': sum(a for _, a in rows), 'id': rows[0][0]})


def downgrade() -> None:
    """Прежние подробные категории не восстановить: для этого есть копия базы."""
    db = op.get_bind()
    for table in ('transactions', 'rules', 'limits'):
        for old, new in (('comm', 'home'), ('study', 'other'), ('income', 'other')):
            if table == 'limits' and old == 'study':
                db.execute(sa.text("DELETE FROM limits WHERE category = 'study'"))
                continue
            db.execute(sa.text(f'UPDATE {table} SET category = :new WHERE category = :old'),
                       {'new': new, 'old': old})
