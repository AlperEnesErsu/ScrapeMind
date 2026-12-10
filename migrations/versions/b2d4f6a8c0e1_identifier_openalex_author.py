"""remember the OpenAlex author a verified ORCID resolved to

Revision ID: b2d4f6a8c0e1
Revises: a7c3e9d1f2b4
Create Date: 2026-12-10 12:00:00.000000

Resolving an ORCID to its OpenAlex author is one API call; storing the answer
means the researcher profile does not spend the OpenAlex budget on every view.
Nullable: NULL means "not resolved yet" and the next view retries.
"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "b2d4f6a8c0e1"
down_revision = "a7c3e9d1f2b4"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "user_identifiers",
        sa.Column("openalex_author_id", sa.String(length=32), nullable=True),
    )


def downgrade():
    op.drop_column("user_identifiers", "openalex_author_id")
