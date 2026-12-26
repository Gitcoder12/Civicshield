"""Transactional SQLite persistence for CivicShield citizen reports and review history."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any


class ReportStore:
    """Small SQLite repository with explicit transactions and idempotent JSON migration."""

    def __init__(self, database_path: str | Path, *, legacy_json_path: str | Path | None = None):
        self.database_path = Path(database_path)
        self.legacy_json_path = Path(legacy_json_path) if legacy_json_path else None
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        self.initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database_path, timeout=10.0)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 10000")
        return connection

    def initialize(self) -> None:
        with closing(self._connect()) as connection:
            connection.execute("PRAGMA journal_mode = WAL")
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS reports (
                    report_id TEXT PRIMARY KEY,
                    hotel_id INTEGER NOT NULL,
                    hotel_name TEXT NOT NULL,
                    reporter_type TEXT NOT NULL CHECK (reporter_type = 'citizen'),
                    verification_status TEXT NOT NULL CHECK (verification_status = 'unverified'),
                    review_status TEXT NOT NULL DEFAULT 'pending'
                        CHECK (review_status IN ('pending', 'resolved', 'referred', 'dismissed')),
                    checklist_json TEXT NOT NULL,
                    notes TEXT NOT NULL DEFAULT '',
                    reported_concerns_json TEXT NOT NULL,
                    created_at_utc TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_reports_hotel_created
                    ON reports(hotel_id, created_at_utc, report_id);
                CREATE TABLE IF NOT EXISTS review_events (
                    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    report_id TEXT NOT NULL REFERENCES reports(report_id) ON DELETE CASCADE,
                    decision TEXT NOT NULL
                        CHECK (decision IN ('resolved', 'referred', 'dismissed')),
                    review_note TEXT NOT NULL DEFAULT '',
                    actor TEXT NOT NULL,
                    created_at_utc TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
                );
                CREATE INDEX IF NOT EXISTS idx_review_events_report
                    ON review_events(report_id, event_id);
                """
            )
        self._migrate_legacy_json()

    def _migrate_legacy_json(self) -> None:
        if self.legacy_json_path is None or not self.legacy_json_path.is_file():
            return
        try:
            legacy_records = json.loads(self.legacy_json_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise ValueError("legacy reports JSON could not be read safely") from exc
        if not isinstance(legacy_records, list):
            raise ValueError("legacy reports JSON must contain a list")
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            for report in legacy_records:
                if not isinstance(report, dict):
                    continue
                report_id = report.get("report_id")
                hotel_id = report.get("hotel_id")
                if not isinstance(report_id, str) or isinstance(hotel_id, bool) or not isinstance(hotel_id, int):
                    continue
                connection.execute(
                    """
                    INSERT OR IGNORE INTO reports (
                        report_id, hotel_id, hotel_name, reporter_type,
                        verification_status, review_status, checklist_json,
                        notes, reported_concerns_json, created_at_utc
                    ) VALUES (?, ?, ?, 'citizen', 'unverified', 'pending', ?, ?, ?, ?)
                    """,
                    (
                        report_id,
                        hotel_id,
                        str(report.get("hotel_name") or "Unknown venue"),
                        json.dumps(report.get("checklist") or {}, ensure_ascii=False),
                        str(report.get("notes") or "")[:1000],
                        json.dumps(report.get("reported_concerns") or [], ensure_ascii=False),
                        str(report.get("created_at_utc") or ""),
                    ),
                )
            connection.commit()

    @staticmethod
    def _public_record(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "report_id": row["report_id"],
            "hotel_id": row["hotel_id"],
            "hotel_name": row["hotel_name"],
            "reporter_type": row["reporter_type"],
            "verification_status": row["verification_status"],
            "review_status": row["review_status"],
            "checklist": json.loads(row["checklist_json"]),
            "reported_concerns": json.loads(row["reported_concerns_json"]),
            "created_at_utc": row["created_at_utc"],
        }

    def create_report(self, report: dict[str, Any]) -> None:
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                """
                INSERT INTO reports (
                    report_id, hotel_id, hotel_name, reporter_type,
                    verification_status, review_status, checklist_json,
                    notes, reported_concerns_json, created_at_utc
                ) VALUES (?, ?, ?, 'citizen', 'unverified', 'pending', ?, ?, ?, ?)
                """,
                (
                    report["report_id"],
                    report["hotel_id"],
                    report["hotel_name"],
                    json.dumps(report["checklist"], ensure_ascii=False),
                    report["notes"],
                    json.dumps(report["reported_concerns"], ensure_ascii=False),
                    report["created_at_utc"],
                ),
            )
            connection.commit()

    def list_reports(self, *, hotel_id: int | None, limit: int) -> list[dict[str, Any]]:
        query = "SELECT * FROM reports"
        parameters: list[Any] = []
        if hotel_id is not None:
            query += " WHERE hotel_id = ?"
            parameters.append(hotel_id)
        query += " ORDER BY created_at_utc DESC, report_id DESC LIMIT ?"
        parameters.append(limit)
        with self._connect() as connection:
            rows = connection.execute(query, parameters).fetchall()
        return [self._public_record(row) for row in reversed(rows)]

    def get_report(self, report_id: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM reports WHERE report_id = ?", (report_id,)
            ).fetchone()
        return self._public_record(row) if row else None

    def summary_counts(self) -> dict[str, int]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT hotel_id, COUNT(*) AS total FROM reports GROUP BY hotel_id"
            ).fetchall()
        return {str(row["hotel_id"]): row["total"] for row in rows}

    def review_report(
        self, report_id: str, *, decision: str, review_note: str, actor: str
    ) -> str:
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT review_status FROM reports WHERE report_id = ?", (report_id,)
            ).fetchone()
            if row is None:
                connection.rollback()
                return "not_found"
            if row["review_status"] != "pending":
                connection.rollback()
                return "already_reviewed"
            connection.execute(
                "UPDATE reports SET review_status = ? WHERE report_id = ? AND review_status = 'pending'",
                (decision, report_id),
            )
            connection.execute(
                """
                INSERT INTO review_events (report_id, decision, review_note, actor)
                VALUES (?, ?, ?, ?)
                """,
                (report_id, decision, review_note, actor),
            )
            connection.commit()
        return "reviewed"
