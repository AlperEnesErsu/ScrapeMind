"""tables for the weekly citation alert

Revision ID: c3e5a7b9d1f2
Revises: b2d4f6a8c0e1
Create Date: 2026-12-19 12:00:00.000000

`researcher_work_citations` keeps, per verified researcher, the citation count
last processed for each of their works; `known_citations` keeps every work
known to cite one of them. A rising count triggers a fetch of the citing list,
and only ids missing from `known_citations` are announced. Spec:
docs/superpowers/specs/2026-12-19-citation-alerts-design.md
"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "c3e5a7b9d1f2"
down_revision = "b2d4f6a8c0e1"
branch_labels = None
depends_on = None


def _base_columns():
    return [
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
    ]


def upgrade():
    op.create_table(
        "researcher_work_citations",
        *_base_columns(),
        sa.Column("identity_key", sa.String(length=120), nullable=False),
        sa.Column("openalex_work_id", sa.String(length=32), nullable=False),
        sa.Column("title", sa.String(length=512), nullable=False),
        sa.Column("cited_by_count", sa.Integer(), nullable=False),
        sa.Column("seeded", sa.Boolean(), server_default="false", nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id", "openalex_work_id", name="uq_rwc_user_work"),
    )
    op.create_index(
        "ix_researcher_work_citations_user_id", "researcher_work_citations", ["user_id"]
    )
    op.create_index(
        "ix_researcher_work_citations_deleted_at", "researcher_work_citations", ["deleted_at"]
    )

    op.create_table(
        "known_citations",
        *_base_columns(),
        sa.Column("cited_work_id", sa.String(length=32), nullable=False),
        sa.Column("citing_work_id", sa.String(length=32), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "user_id", "cited_work_id", "citing_work_id", name="uq_known_citation"
        ),
    )
    op.create_index("ix_known_citations_deleted_at", "known_citations", ["deleted_at"])


def downgrade():
    op.drop_index("ix_known_citations_deleted_at", table_name="known_citations")
    op.drop_table("known_citations")
    op.drop_index("ix_researcher_work_citations_deleted_at", table_name="researcher_work_citations")
    op.drop_index("ix_researcher_work_citations_user_id", table_name="researcher_work_citations")
    op.drop_table("researcher_work_citations")
