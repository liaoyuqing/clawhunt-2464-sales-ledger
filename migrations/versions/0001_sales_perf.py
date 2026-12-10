"""sales performance ledger: tables, append-only triggers, period_month guard

Revision ID: 0001_sales_perf
Revises:
Create Date: 2026-12-10

The ledger is append-only at the database level, not in the service layer:
a row trigger rejects UPDATE and DELETE, a statement trigger rejects TRUNCATE,
and an insert trigger rejects a period_month that does not match the
Asia/Shanghai calendar month of occurred_at.
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0001_sales_perf"
down_revision = None
branch_labels = None
depends_on = None

REJECT_MUTATION_FN = """
CREATE OR REPLACE FUNCTION perf_entries_reject_mutation()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    RAISE EXCEPTION 'sales_performance_entries is append-only: % is not permitted', TG_OP
        USING ERRCODE = 'P0001',
              HINT = 'Post a reversal entry instead of rewriting history.';
END;
$$;
"""

GUARD_PERIOD_MONTH_FN = """
CREATE OR REPLACE FUNCTION perf_entries_guard_period_month()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    IF NEW.period_month IS DISTINCT FROM
       to_char(NEW.occurred_at AT TIME ZONE 'Asia/Shanghai', 'YYYY-MM') THEN
        RAISE EXCEPTION
            'period_month % does not match occurred_at % in Asia/Shanghai',
            NEW.period_month,
            to_char(NEW.occurred_at AT TIME ZONE 'Asia/Shanghai', 'YYYY-MM-DD HH24:MI:SS')
            USING ERRCODE = 'P0001';
    END IF;
    RETURN NEW;
END;
$$;
"""

TRIGGERS = (
    ("trg_perf_entries_immutable_statement",
     "BEFORE UPDATE OR DELETE ON sales_performance_entries "
     "FOR EACH STATEMENT EXECUTE FUNCTION perf_entries_reject_mutation()"),
    ("trg_perf_entries_immutable",
     "BEFORE UPDATE OR DELETE ON sales_performance_entries "
     "FOR EACH ROW EXECUTE FUNCTION perf_entries_reject_mutation()"),
    ("trg_perf_entries_immutable_truncate",
     "BEFORE TRUNCATE ON sales_performance_entries "
     "FOR EACH STATEMENT EXECUTE FUNCTION perf_entries_reject_mutation()"),
    ("trg_perf_entries_period_month",
     "BEFORE INSERT ON sales_performance_entries "
     "FOR EACH ROW EXECUTE FUNCTION perf_entries_guard_period_month()"),
)


def upgrade() -> None:
    op.create_table(
        "leads",
        sa.Column("id", postgresql.UUID(as_uuid=True),
                  server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("site_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("owner_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("team_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_leads"),
    )

    op.create_table(
        "contracts",
        sa.Column("id", postgresql.UUID(as_uuid=True),
                  server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("site_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("lead_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("contract_no", sa.String(length=40), nullable=False),
        sa.Column("owner_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("team_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("first_year_amount_cents", sa.BigInteger(), nullable=False),
        sa.Column("deposit_cents", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("seats", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("signed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("voided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["lead_id"], ["leads.id"],
                                name="fk_contracts_lead", ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id", name="pk_contracts"),
        sa.UniqueConstraint("contract_no", name="uq_contracts_contract_no"),
        sa.CheckConstraint("first_year_amount_cents >= 0",
                           name="ck_contracts_amount_non_negative"),
        sa.CheckConstraint("status IN ('signed','voided')",
                           name="ck_contracts_status"),
        sa.CheckConstraint("seats >= 0", name="ck_contracts_seats"),
    )

    op.create_table(
        "sales_performance_entries",
        sa.Column("id", postgresql.UUID(as_uuid=True),
                  server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("site_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("entry_type", sa.String(length=16), nullable=False),
        sa.Column("contract_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("lead_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("owner_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("team_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("amount_cents", sa.BigInteger(), nullable=False),
        sa.Column("seats", sa.Integer(), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("period_month", sa.String(length=7), nullable=False),
        sa.Column("source_event_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  server_default=sa.text("now()"), nullable=False),
        sa.Column("created_by", sa.String(length=80), nullable=True),
        sa.ForeignKeyConstraint(["contract_id"], ["contracts.id"],
                                name="fk_perf_entries_contract", ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id", name="pk_perf_entries"),
        sa.UniqueConstraint("source_event_id", name="uq_perf_entries_source_event"),
        sa.CheckConstraint("entry_type IN ('signed','reversal')",
                           name="ck_perf_entries_entry_type"),
        sa.CheckConstraint(
            "(entry_type = 'signed' AND amount_cents >= 0) OR "
            "(entry_type = 'reversal' AND amount_cents <= 0)",
            name="ck_perf_entries_amount_sign"),
        sa.CheckConstraint("period_month ~ '^[0-9]{4}-(0[1-9]|1[0-2])$'",
                           name="ck_perf_entries_period_month_format"),
    )
    op.create_index("ix_perf_entries_period_owner", "sales_performance_entries",
                    ["period_month", "owner_id"])
    op.create_index("ix_perf_entries_contract", "sales_performance_entries", ["contract_id"])

    op.execute(REJECT_MUTATION_FN)
    op.execute(GUARD_PERIOD_MONTH_FN)
    for name, body in TRIGGERS:
        op.execute(f"CREATE TRIGGER {name} {body}")


def downgrade() -> None:
    # Triggers first: the append-only guard must be gone before the table is
    # dropped, otherwise any data fixing during a rollback is rejected.
    for name, _body in TRIGGERS:
        op.execute(f"DROP TRIGGER IF EXISTS {name} ON sales_performance_entries")
    op.execute("DROP FUNCTION IF EXISTS perf_entries_reject_mutation()")
    op.execute("DROP FUNCTION IF EXISTS perf_entries_guard_period_month()")
    op.drop_index("ix_perf_entries_contract", table_name="sales_performance_entries")
    op.drop_index("ix_perf_entries_period_owner", table_name="sales_performance_entries")
    op.drop_table("sales_performance_entries")
    op.drop_table("contracts")
    op.drop_table("leads")
