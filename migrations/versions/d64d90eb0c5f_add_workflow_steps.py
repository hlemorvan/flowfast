"""add workflow steps

Revision ID: d64d90eb0c5f
Revises: 5b7f39851b8c
Create Date: 2026-06-24 20:34:02.701088

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'd64d90eb0c5f'
down_revision: Union[str, None] = '5b7f39851b8c'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "workflow_steps",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column("workflow_id", sa.Uuid(as_uuid=True), sa.ForeignKey("workflows.id"), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("target_url", sa.String(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.UniqueConstraint("workflow_id", "position", name="uq_workflow_steps_workflow_position"),
    )
    op.drop_column("workflows", "target_url")


def downgrade() -> None:
    # Note : un workflow downgradé peut avoir plusieurs étapes ; on ne peut pas
    # reconstituer un unique target_url à partir de la première étape sans perte
    # d'information. La colonne est donc recréée nullable, à renseigner manuellement.
    op.add_column("workflows", sa.Column("target_url", sa.String(), nullable=True))
    op.drop_table("workflow_steps")
