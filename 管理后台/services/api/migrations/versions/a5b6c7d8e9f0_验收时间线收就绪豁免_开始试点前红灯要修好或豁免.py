"""验收时间线收「就绪豁免」—— 开始试点前红灯要修好或豁免(12-03,复审 V3 5.8,用户拍「两种都挡」)

豁免和「设试点起算日」一样不挂任何一条验收场景(acceptance_item_id 为空),而且必须写理由(note)。
不另建表:豁免就是试点时间线上的一步,和起算日放在同一条时间线里,谁在什么时候放行了什么一眼看全。

Revision ID: a5b6c7d8e9f0
Revises: e1014ff53288
Create Date: 2026-12-03 13:00:00

"""
from typing import Sequence, Union

from alembic import op

revision: str = 'a5b6c7d8e9f0'
down_revision: Union[str, Sequence[str], None] = 'e1014ff53288'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_新动作 = "('改记录', '签字', '签字作废', '设试点起算日', '就绪豁免')"
_旧动作 = "('改记录', '签字', '签字作废', '设试点起算日')"


def upgrade() -> None:
    op.drop_constraint('ck_acceptance_events_action', 'acceptance_events', type_='check')
    op.create_check_constraint('ck_acceptance_events_action', 'acceptance_events', f"action_code in {_新动作}")
    op.drop_constraint('ck_acceptance_events_item', 'acceptance_events', type_='check')
    op.create_check_constraint('ck_acceptance_events_item', 'acceptance_events',
                               "(action_code in ('设试点起算日', '就绪豁免')) = (acceptance_item_id is null)")
    op.drop_constraint('ck_acceptance_events_note', 'acceptance_events', type_='check')
    op.create_check_constraint('ck_acceptance_events_note', 'acceptance_events',
                               "action_code not in ('设试点起算日', '就绪豁免') or note is not null")


def downgrade() -> None:
    op.execute("delete from acceptance_events where action_code = '就绪豁免'")
    op.drop_constraint('ck_acceptance_events_note', 'acceptance_events', type_='check')
    op.create_check_constraint('ck_acceptance_events_note', 'acceptance_events',
                               "action_code not in ('设试点起算日') or note is not null")
    op.drop_constraint('ck_acceptance_events_item', 'acceptance_events', type_='check')
    op.create_check_constraint('ck_acceptance_events_item', 'acceptance_events',
                               "(action_code = '设试点起算日') = (acceptance_item_id is null)")
    op.drop_constraint('ck_acceptance_events_action', 'acceptance_events', type_='check')
    op.create_check_constraint('ck_acceptance_events_action', 'acceptance_events', f"action_code in {_旧动作}")
