"""The real save logic, against SQLite."""

from __future__ import annotations

from datetime import date, datetime

import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.dialects import mysql
from sqlalchemy.schema import CreateTable

from app.database import IssueRepository, build_table
from app.exceptions import DatabaseError
from app.processor import to_row
from tests.conftest import make_violation

US = "ATVPDKIKX0DER"
DAY1, DAY2, DAY3 = (datetime(2026, 12, d, 3, 30) for d in (21, 22, 23))


@pytest.fixture
def repository(tmp_path):
    repo = IssueRepository(create_engine(f"sqlite:///{tmp_path / 'test.db'}"))
    repo.prepare()
    yield repo
    repo.dispose()


def save(repo, *violations, now, categories=("ProductSafety",), window=date(2026, 6, 25)):
    return repo.save([to_row(v, US) for v in violations], marketplace_id=US,
                     categories=frozenset(categories), window_start=window, now=now)


def rows(repo):
    with repo.engine.connect() as connection:
        return {r["asin"]: r for r in connection.execute(select(repo.table)).mappings()}


def test_insert_then_update_keeps_first_seen(repository):
    assert save(repository, make_violation(), now=DAY1).inserted == 1
    result = save(repository, make_violation(gmsImpact="$5"), now=DAY2)
    assert (result.inserted, result.updated) == (0, 1)
    row = rows(repository)["B0TEST"]
    assert (row["first_seen_at"], row["last_seen_at"], row["at_risk_sales"]) == (DAY1, DAY2, 5)


def test_issue_that_leaves_the_list_is_resolved_and_can_come_back(repository):
    save(repository, make_violation("A"), make_violation("B"), now=DAY1)
    assert save(repository, make_violation("A"), now=DAY2).resolved == 1
    gone = rows(repository)["B"]
    assert (gone["tracking_status"], gone["is_active"], gone["resolved_at"]) == ("resolved", False, DAY2)
    assert save(repository, make_violation("A"), now=DAY3).resolved == 0  # only once
    save(repository, make_violation("A"), make_violation("B"), now=DAY3)
    back = rows(repository)["B"]
    assert (back["tracking_status"], back["resolved_at"], back["first_seen_at"]) == ("open", None, DAY1)


def test_issue_older_than_amazons_window_is_expired_not_resolved(repository):
    save(repository, make_violation(), now=DAY1)
    result = save(repository, now=DAY2, window=date(2026, 9, 1))
    assert (result.resolved, result.expired) == (0, 1)
    assert rows(repository)["B0TEST"]["resolved_at"] is None


def test_categories_that_were_not_read_are_left_alone(repository):
    save(repository, make_violation(category="Other"), now=DAY1, categories=("Other",))
    assert save(repository, now=DAY2).resolved == 0
    assert rows(repository)["B0TEST"]["is_active"]


def test_failure_changes_nothing(repository):
    save(repository, make_violation("A"), now=DAY1)
    bad = to_row(make_violation("B"), US) | {"category": None}
    with pytest.raises(DatabaseError, match="rolled back"):
        repository.save([bad], marketplace_id=US, categories=frozenset(["ProductSafety"]),
                        window_start=date(2026, 6, 25), now=DAY2)
    assert list(rows(repository)) == ["A"]
    assert rows(repository)["A"]["is_active"]


def test_a_table_that_is_not_ours_is_refused(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'other.db'}")
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE account_health_issues (asin TEXT)"))
    with pytest.raises(DatabaseError, match="issue_id"):
        IssueRepository(engine).prepare()
    engine.dispose()


def test_mysql_ids_are_case_sensitive():
    sql = str(CreateTable(build_table()).compile(dialect=mysql.dialect()))
    assert "issue_id VARCHAR(255) COLLATE utf8mb4_bin NOT NULL" in sql
    assert "AUTO_INCREMENT" in sql and "CHARSET=utf8mb4" in sql
