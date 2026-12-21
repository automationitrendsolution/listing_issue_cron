"""The ``account_health_issues`` table: one row per issue, kept for good.

A save happens in a single transaction: new issues are inserted, known ones
updated, and those that have left Amazon's list are closed.  Rows are never
deleted.  All ``*_at`` columns are UTC.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    BigInteger, Boolean, Column, Date, DateTime, Integer, MetaData, Numeric, String, Table, Text,
    create_engine, inspect, select,
)
from sqlalchemy.dialects import mysql
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError

from .config import DEFAULT_TABLE, DatabaseConfig
from .exceptions import DatabaseError
from .logging_config import get_logger

logger = get_logger("database")

OPEN = "open"
#: Left the list while still inside the period Amazon shows.
RESOLVED = "resolved"
#: Left the list only because it became older than the period Amazon shows.
EXPIRED = "expired"


def build_table(name: str = DEFAULT_TABLE) -> Table:
    # Issue IDs hold case-sensitive codes; MySQL's usual collation ignores case.
    exact = String(255).with_variant(mysql.VARCHAR(255, collation="utf8mb4_bin"), "mysql")
    return Table(
        name,
        MetaData(),
        Column("id", BigInteger().with_variant(Integer, "sqlite"), primary_key=True,
               autoincrement=True),
        Column("issue_id", exact, nullable=False, unique=True),
        Column("marketplace_id", String(20), nullable=False),
        Column("marketplace", String(50), nullable=False),
        Column("category", String(64), nullable=False, index=True),
        Column("issue_type", String(100)),
        Column("reason", String(500)),
        Column("sub_reason", String(500)),
        Column("policy_name", String(255)),
        Column("policy_url", String(500)),
        Column("message", Text),
        Column("asin", String(20), index=True),
        Column("all_asins", Text),
        Column("sku", String(200), index=True),
        Column("all_skus", Text),
        Column("product_title", String(1000)),
        Column("issue_date", Date, nullable=False),
        Column("due_date", Date),
        Column("days_left", Integer),
        Column("is_past_due", Boolean),
        Column("website_removal_at", DateTime),
        Column("inventory_removal_at", DateTime),
        Column("action_taken", String(255)),
        Column("is_removed", Boolean),
        Column("protection_status", String(64)),
        Column("at_risk_sales", Numeric(14, 2)),
        Column("health_impact", String(100)),
        Column("next_step", String(100)),
        Column("submission_status", String(255)),
        Column("document_submitted_at", DateTime),
        Column("tracking_status", String(20), nullable=False, index=True),
        Column("is_active", Boolean, nullable=False),
        Column("first_seen_at", DateTime, nullable=False),
        Column("last_seen_at", DateTime, nullable=False),
        Column("resolved_at", DateTime),
        mysql_charset="utf8mb4",
        mysql_engine="InnoDB",
    )


@dataclass(frozen=True)
class SaveResult:
    inserted: int
    updated: int
    resolved: int
    expired: int


class IssueRepository:
    def __init__(self, engine: Engine, table_name: str = DEFAULT_TABLE) -> None:
        self.engine = engine
        self.table = build_table(table_name)

    @classmethod
    def connect(cls, config: DatabaseConfig) -> IssueRepository:
        engine = create_engine(config.url, pool_pre_ping=True, connect_args=config.connect_args())
        return cls(engine, config.table)

    def prepare(self) -> None:
        """Create the table if there is none; refuse one that is not ours."""
        try:
            inspector = inspect(self.engine)
            if not inspector.has_table(self.table.name):
                self.table.create(self.engine)
                logger.info("Created the table %s", self.table.name)
                return
            existing = {column["name"] for column in inspector.get_columns(self.table.name)}
        except SQLAlchemyError as exc:
            raise _error("Could not reach or prepare the database", exc) from exc
        missing = sorted({column.name for column in self.table.columns} - existing)
        if missing:
            raise DatabaseError(
                f"Table {self.table.name} exists but has no column(s) {', '.join(missing)}. "
                "Nothing was changed; check DB_TABLE in .env."
            )

    def save(
        self,
        rows: Sequence[dict[str, Any]],
        *,
        marketplace_id: str,
        categories: frozenset[str],
        window_start: date,
        now: datetime,
    ) -> SaveResult:
        """Store a complete read of the list.  All of it, or nothing."""
        table = self.table
        seen = {"tracking_status": OPEN, "is_active": True, "last_seen_at": now,
                "resolved_at": None}
        current = {row["issue_id"] for row in rows}
        try:
            with self.engine.begin() as connection:
                known = {
                    record.issue_id: record
                    for record in connection.execute(
                        select(table.c.issue_id, table.c.category, table.c.issue_date,
                               table.c.tracking_status)
                        .where(table.c.marketplace_id == marketplace_id)
                    )
                }
                new = [{**row, **seen, "first_seen_at": now} for row in rows
                       if row["issue_id"] not in known]
                if new:
                    connection.execute(table.insert(), new)
                for row in rows:
                    if row["issue_id"] in known:
                        connection.execute(
                            table.update().where(table.c.issue_id == row["issue_id"])
                            .values(**row, **seen)
                        )

                closed = {RESOLVED: 0, EXPIRED: 0}
                for issue_id, record in known.items():
                    if (issue_id in current or record.tracking_status != OPEN
                            or record.category not in categories):
                        continue
                    status = EXPIRED if record.issue_date < window_start else RESOLVED
                    connection.execute(
                        table.update().where(table.c.issue_id == issue_id).values(
                            tracking_status=status, is_active=False,
                            resolved_at=now if status == RESOLVED else None,
                        )
                    )
                    closed[status] += 1
        except SQLAlchemyError as exc:
            raise _error("Saving failed and was rolled back", exc) from exc
        return SaveResult(inserted=len(new), updated=len(rows) - len(new),
                          resolved=closed[RESOLVED], expired=closed[EXPIRED])

    def dispose(self) -> None:
        self.engine.dispose()


def _error(message: str, exc: SQLAlchemyError) -> DatabaseError:
    # str(exc) would include the SQL and row values; the driver's text is enough.
    return DatabaseError(f"{message}: {getattr(exc, 'orig', None) or type(exc).__name__}")
