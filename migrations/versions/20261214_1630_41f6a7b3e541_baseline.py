"""baseline

모든 jipge_ai 마이그레이션의 시작점입니다. 테이블은 만들지 않고 alembic_version만 생성됩니다.

Revision ID: 41f6a7b3e541
Revises:
Create Date: 2026-12-14 16:30:32.068742

"""

from collections.abc import Sequence

# revision identifiers, used by Alembic.
revision: str = "41f6a7b3e541"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
