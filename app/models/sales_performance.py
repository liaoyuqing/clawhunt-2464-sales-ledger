from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base

ENTRY_SIGNED = "signed"
ENTRY_REVERSAL = "reversal"


class SalesPerformanceEntry(Base):
    """Append-only performance ledger row.

    amount_cents is copied verbatim from contract.first_year_amount_cents;
    nothing in this table multiplies, discounts or prorates an amount.
    period_month is the Asia/Shanghai calendar month of occurred_at.
    """

    __tablename__ = "sales_performance_entries"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid()
    )
    org_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    site_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    entry_type: Mapped[str] = mapped_column(String(16), nullable=False)
    contract_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("contracts.id", ondelete="RESTRICT"), nullable=False
    )
    lead_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    owner_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    team_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    amount_cents: Mapped[int] = mapped_column(BigInteger, nullable=False)
    seats: Mapped[int] = mapped_column(Integer, nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    period_month: Mapped[str] = mapped_column(String(7), nullable=False)
    source_event_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    created_by: Mapped[str | None] = mapped_column(String(80))

    __table_args__ = (
        UniqueConstraint("source_event_id", name="uq_perf_entries_source_event"),
        CheckConstraint(
            "entry_type IN ('signed','reversal')",
            name="ck_perf_entries_entry_type",
        ),
        CheckConstraint(
            "(entry_type = 'signed' AND amount_cents >= 0) OR "
            "(entry_type = 'reversal' AND amount_cents <= 0)",
            name="ck_perf_entries_amount_sign",
        ),
        CheckConstraint(
            "period_month ~ '^[0-9]{4}-(0[1-9]|1[0-2])$'",
            name="ck_perf_entries_period_month_format",
        ),
        Index("ix_perf_entries_period_owner", "period_month", "owner_id"),
        Index("ix_perf_entries_contract", "contract_id"),
    )
