"""add region_dongs.adm_names

법정동마다 걸친 행정동 이름 목록. 직장 위치를 행정동 이름("역삼1동")으로 말해도
법정동을 찾기 위해 쓴다(ai #41). 값은 build_region_dongs → load_tables가 채운다.

Revision ID: c3d8a1f0e2b7
Revises: bfbad98bcf31
Create Date: 2026-12-27 15:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "c3d8a1f0e2b7"
down_revision: str | Sequence[str] | None = "bfbad98bcf31"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "region_dongs",
        sa.Column(
            "adm_names",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        schema="jipge_ai",
    )


def downgrade() -> None:
    op.drop_column("region_dongs", "adm_names", schema="jipge_ai")
