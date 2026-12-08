"""SQLite persistence layer for Smart Study Planner.

All database operations use Python's built-in ``sqlite3`` module, parameterized
SQL queries, short-lived per-operation connections with ``PRAGMA foreign_keys = ON``,
and explicit transaction rollback on error.
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import date, datetime, time, timedelta, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import sqlite3
from typing import Iterator, Sequence
import uuid

from planner.models import (
    DatabaseError,
    DuplicateError,
    NotFoundError,
    PlanEntry,
    ScheduleConsistencyStatus,
    SessionRecordView,
    StudySession,
    Subject,
    TodayStudySummary,
    Topic,
    UserSettings,
    ValidationError,
    validate_difficulty,
    validate_iso_date,
    validate_non_empty_name,
    validate_subject_color,
)

BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_DB_PATH = BASE_DIR / "data" / "planner.db"


def get_active_db_path() -> Path:
    """Return the configured SQLite path (supports SSP_DB_PATH override for tests)."""
    override = os.environ.get("SSP_DB_PATH", "").strip()
    return Path(override) if override else DEFAULT_DB_PATH

_SUBJECT_SELECT = """
    SELECT
        s.id,
        s.name,
        s.exam_date,
        s.difficulty,
        s.color,
        s.created_at,
        s.updated_at,
        COUNT(t.id) AS total_topics,
        COALESCE(SUM(t.is_completed), 0) AS completed_topics
    FROM subjects AS s
    LEFT JOIN topics AS t ON t.subject_id = s.id
"""

_SORT_CLAUSES: dict[str, str] = {
    "exam_date": "s.exam_date ASC, LOWER(s.name) ASC",
    "name": "LOWER(s.name) ASC",
    "difficulty": "s.difficulty DESC, s.exam_date ASC",
}

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS subjects (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    exam_date TEXT NOT NULL,
    difficulty INTEGER NOT NULL CHECK (difficulty BETWEEN 1 AND 5),
    color TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS topics (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    subject_id INTEGER NOT NULL,
    name TEXT NOT NULL,
    is_completed INTEGER NOT NULL DEFAULT 0 CHECK (is_completed IN (0, 1)),
    created_at TEXT NOT NULL,
    FOREIGN KEY (subject_id) REFERENCES subjects(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS plan (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    subject_id INTEGER NOT NULL,
    date TEXT NOT NULL,
    planned_minutes INTEGER NOT NULL CHECK (planned_minutes >= 0),
    FOREIGN KEY (subject_id) REFERENCES subjects(id) ON DELETE CASCADE,
    UNIQUE (subject_id, date)
);

CREATE TABLE IF NOT EXISTS sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    subject_id INTEGER NOT NULL,
    start_time TEXT NOT NULL,
    duration_minutes INTEGER NOT NULL CHECK (duration_minutes > 0),
    end_time TEXT,
    actual_seconds INTEGER CHECK (actual_seconds IS NULL OR actual_seconds > 0),
    planned_duration_seconds INTEGER CHECK (planned_duration_seconds IS NULL OR planned_duration_seconds > 0),
    completion_type TEXT NOT NULL DEFAULT 'completed' CHECK (completion_type IN ('completed', 'finished_early')),
    planned_date TEXT,
    session_uuid TEXT,
    FOREIGN KEY (subject_id) REFERENCES subjects(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_subjects_name_lower
    ON subjects (LOWER(name));
CREATE INDEX IF NOT EXISTS idx_subjects_exam_date
    ON subjects (exam_date);
CREATE INDEX IF NOT EXISTS idx_topics_subject_id
    ON topics (subject_id);
CREATE UNIQUE INDEX IF NOT EXISTS idx_topics_subject_name_lower
    ON topics (subject_id, LOWER(name));
CREATE INDEX IF NOT EXISTS idx_plan_subject_id
    ON plan (subject_id);
CREATE INDEX IF NOT EXISTS idx_plan_date
    ON plan (date);
CREATE INDEX IF NOT EXISTS idx_sessions_subject_id
    ON sessions (subject_id);
"""


def _utc_now_iso() -> str:
    """Return the current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


@contextmanager
def get_connection(
    db_path: Path | str = DEFAULT_DB_PATH,
) -> Iterator[sqlite3.Connection]:
    """Open an isolated SQLite connection with foreign keys and transaction safety."""
    resolved = Path(db_path)
    try:
        resolved.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(resolved), timeout=10.0)
    except (OSError, sqlite3.Error) as exc:
        raise DatabaseError(f"Unable to open local database: {exc}") from exc

    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        yield conn
        conn.commit()
    except sqlite3.IntegrityError as exc:
        conn.rollback()
        raise exc
    except sqlite3.Error as exc:
        conn.rollback()
        raise DatabaseError(f"Database operation failed: {exc}") from exc
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


_SESSION_MIGRATION_COLUMNS: tuple[tuple[str, str], ...] = (
    ("session_uuid", "ALTER TABLE sessions ADD COLUMN session_uuid TEXT;"),
    ("end_time", "ALTER TABLE sessions ADD COLUMN end_time TEXT;"),
    ("actual_seconds", "ALTER TABLE sessions ADD COLUMN actual_seconds INTEGER;"),
    (
        "planned_duration_seconds",
        "ALTER TABLE sessions ADD COLUMN planned_duration_seconds INTEGER;",
    ),
    (
        "completion_type",
        "ALTER TABLE sessions ADD COLUMN completion_type TEXT NOT NULL DEFAULT 'completed';",
    ),
    ("planned_date", "ALTER TABLE sessions ADD COLUMN planned_date TEXT;"),
)


def _migrate_sessions_table(conn: sqlite3.Connection) -> None:
    """Safely add Phase 5 columns and indexes to existing sessions tables."""
    existing_cols = {
        str(row["name"])
        for row in conn.execute("PRAGMA table_info(sessions);").fetchall()
    }
    for col_name, alter_sql in _SESSION_MIGRATION_COLUMNS:
        if col_name not in existing_cols:
            conn.execute(alter_sql)

    conn.execute(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS idx_sessions_uuid
            ON sessions (session_uuid)
            WHERE session_uuid IS NOT NULL;
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_sessions_start_time
            ON sessions (start_time);
        """
    )


def init_db(db_path: Path | str = DEFAULT_DB_PATH) -> Path:
    """Initialize schema, migrations, and indexes idempotently without modifying data."""
    resolved = Path(db_path)
    with get_connection(resolved) as conn:
        conn.executescript(_SCHEMA_SQL)
        _migrate_sessions_table(conn)
    return resolved


def _row_to_subject(row: sqlite3.Row) -> Subject:
    return Subject(
        id=int(row["id"]),
        name=str(row["name"]),
        exam_date=str(row["exam_date"]),
        difficulty=int(row["difficulty"]),
        color=str(row["color"]),
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
        total_topics=int(row["total_topics"]),
        completed_topics=int(row["completed_topics"]),
    )


def _row_to_topic(row: sqlite3.Row) -> Topic:
    return Topic(
        id=int(row["id"]),
        subject_id=int(row["subject_id"]),
        name=str(row["name"]),
        is_completed=bool(row["is_completed"]),
        created_at=str(row["created_at"]),
    )


def _ensure_subject_exists(conn: sqlite3.Connection, subject_id: int) -> sqlite3.Row:
    row = conn.execute(
        "SELECT id, name, exam_date FROM subjects WHERE id = ?;",
        (subject_id,),
    ).fetchone()
    if row is None:
        raise NotFoundError(f"Subject with ID {subject_id} was not found.")
    return row


def _check_duplicate_subject_name(
    conn: sqlite3.Connection,
    cleaned_name: str,
    exclude_id: int | None = None,
) -> None:
    """Prevent duplicate subject names using case-insensitive comparison."""
    existing = conn.execute(
        "SELECT id, name FROM subjects;",
    ).fetchall()
    target_key = cleaned_name.casefold()
    for row in existing:
        if exclude_id is not None and int(row["id"]) == exclude_id:
            continue
        if str(row["name"]).strip().casefold() == target_key:
            raise DuplicateError(
                f"A subject named '{cleaned_name}' already exists."
            )


def _parse_topic_lines(
    raw_names: Sequence[str],
    existing_casefolded: set[str] | None = None,
) -> list[str]:
    """Normalize topic names, skip blank lines, and reject case-insensitive duplicates."""
    seen = set(existing_casefolded or set())
    cleaned_topics: list[str] = []
    for raw in raw_names:
        if not isinstance(raw, str):
            raise ValidationError("Topic name must be text.")
        stripped = " ".join(raw.strip().split())
        if not stripped:
            continue
        validated = validate_non_empty_name(stripped, entity_label="Topic name")
        key = validated.casefold()
        if key in seen:
            raise DuplicateError(
                f"Duplicate topic '{validated}' within the same subject is not allowed."
            )
        seen.add(key)
        cleaned_topics.append(validated)
    return cleaned_topics


def create_subject(
    name: str,
    exam_date: str | date,
    difficulty: int,
    color: str,
    initial_topics: Sequence[str] | None = None,
    *,
    reference_date: date | None = None,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> Subject:
    """Create a new subject and optionally insert initial topics atomically."""
    cleaned_name = validate_non_empty_name(name, entity_label="Subject name")
    validated_date = validate_iso_date(
        exam_date,
        allow_past=False,
        reference_date=reference_date,
        field_label="Examination date",
    )
    validated_diff = validate_difficulty(difficulty)
    validated_color = validate_subject_color(color)
    topic_list = _parse_topic_lines(initial_topics) if initial_topics else []
    now = _utc_now_iso()

    with get_connection(db_path) as conn:
        _check_duplicate_subject_name(conn, cleaned_name)
        try:
            cursor = conn.execute(
                """
                INSERT INTO subjects (name, exam_date, difficulty, color, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?);
                """,
                (cleaned_name, validated_date, validated_diff, validated_color, now, now),
            )
        except sqlite3.IntegrityError as exc:
            raise DuplicateError(
                f"A subject named '{cleaned_name}' already exists."
            ) from exc

        subject_id = int(cursor.lastrowid)
        for topic_name in topic_list:
            conn.execute(
                """
                INSERT INTO topics (subject_id, name, is_completed, created_at)
                VALUES (?, ?, 0, ?);
                """,
                (subject_id, topic_name, now),
            )

        row = conn.execute(
            f"{_SUBJECT_SELECT} WHERE s.id = ? GROUP BY s.id;",
            (subject_id,),
        ).fetchone()
        if row is None:
            raise DatabaseError("Created subject could not be retrieved.")
        return _row_to_subject(row)


def get_subject(
    subject_id: int,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> Subject | None:
    """Return a subject with topic completion counts by ID, or None if missing."""
    with get_connection(db_path) as conn:
        row = conn.execute(
            f"{_SUBJECT_SELECT} WHERE s.id = ? GROUP BY s.id;",
            (subject_id,),
        ).fetchone()
        return _row_to_subject(row) if row is not None else None


def list_subjects(
    *,
    search_query: str = "",
    status_filter: str = "all",
    difficulty_filter: int | None = None,
    sort_by: str = "exam_date",
    reference_date: date | None = None,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> list[Subject]:
    """List subjects with optional search, status/difficulty filters, and sorting."""
    clauses: list[str] = []
    params: list[object] = []

    cleaned_query = search_query.strip()
    if cleaned_query:
        clauses.append("LOWER(s.name) LIKE LOWER(?)")
        params.append(f"%{cleaned_query}%")

    today_iso = (reference_date or date.today()).isoformat()
    if status_filter == "upcoming":
        clauses.append("s.exam_date >= ?")
        params.append(today_iso)
    elif status_filter == "passed":
        clauses.append("s.exam_date < ?")
        params.append(today_iso)
    elif status_filter != "all":
        raise ValidationError(f"Unsupported exam status filter: {status_filter!r}.")

    if difficulty_filter is not None:
        validated_diff = validate_difficulty(difficulty_filter)
        clauses.append("s.difficulty = ?")
        params.append(validated_diff)

    order_clause = _SORT_CLAUSES.get(sort_by)
    if order_clause is None:
        raise ValidationError(f"Unsupported sort order: {sort_by!r}.")

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    sql = f"{_SUBJECT_SELECT} {where_sql} GROUP BY s.id ORDER BY {order_clause};"

    with get_connection(db_path) as conn:
        rows = conn.execute(sql, params).fetchall()
        return [_row_to_subject(row) for row in rows]


def search_subjects(
    query: str,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> list[Subject]:
    """Search subjects by partial name (case-insensitive)."""
    return list_subjects(search_query=query, db_path=db_path)


def update_subject(
    subject_id: int,
    name: str,
    exam_date: str | date,
    difficulty: int,
    color: str,
    *,
    reference_date: date | None = None,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> Subject:
    """Update an existing subject while preserving access to passed-exam records."""
    cleaned_name = validate_non_empty_name(name, entity_label="Subject name")
    validated_diff = validate_difficulty(difficulty)
    validated_color = validate_subject_color(color)

    with get_connection(db_path) as conn:
        existing_row = _ensure_subject_exists(conn, subject_id)
        existing_exam_date = str(existing_row["exam_date"])

        # Allow retaining an unchanged past exam date, but reject setting a new past date.
        candidate_date = validate_iso_date(
            exam_date,
            allow_past=True,
            reference_date=reference_date,
            field_label="Examination date",
        )
        today = reference_date or date.today()
        if candidate_date != existing_exam_date and date.fromisoformat(candidate_date) < today:
            raise ValidationError("Examination date cannot be in the past.")

        _check_duplicate_subject_name(conn, cleaned_name, exclude_id=subject_id)
        now = _utc_now_iso()
        try:
            conn.execute(
                """
                UPDATE subjects
                SET name = ?, exam_date = ?, difficulty = ?, color = ?, updated_at = ?
                WHERE id = ?;
                """,
                (
                    cleaned_name,
                    candidate_date,
                    validated_diff,
                    validated_color,
                    now,
                    subject_id,
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise DuplicateError(
                f"A subject named '{cleaned_name}' already exists."
            ) from exc

        row = conn.execute(
            f"{_SUBJECT_SELECT} WHERE s.id = ? GROUP BY s.id;",
            (subject_id,),
        ).fetchone()
        if row is None:
            raise NotFoundError(f"Subject with ID {subject_id} was not found.")
        return _row_to_subject(row)


def delete_subject(
    subject_id: int,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> bool:
    """Delete a subject and cascade to dependent topics, plans, and sessions."""
    with get_connection(db_path) as conn:
        cursor = conn.execute("DELETE FROM subjects WHERE id = ?;", (subject_id,))
        return cursor.rowcount > 0


def get_upcoming_exams(
    limit: int | None = None,
    *,
    reference_date: date | None = None,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> list[Subject]:
    """Return subjects with upcoming exams ordered nearest-first."""
    today_iso = (reference_date or date.today()).isoformat()
    limit_sql = "LIMIT ?" if limit is not None else ""
    params: list[object] = [today_iso]
    if limit is not None:
        if limit <= 0:
            raise ValidationError("Limit must be a positive integer.")
        params.append(limit)

    sql = (
        f"{_SUBJECT_SELECT} "
        "WHERE s.exam_date >= ? "
        "GROUP BY s.id "
        "ORDER BY s.exam_date ASC, s.difficulty DESC, LOWER(s.name) ASC "
        f"{limit_sql};"
    )
    with get_connection(db_path) as conn:
        rows = conn.execute(sql, params).fetchall()
        return [_row_to_subject(row) for row in rows]


def count_subjects(db_path: Path | str = DEFAULT_DB_PATH) -> int:
    """Return the total number of stored subjects."""
    with get_connection(db_path) as conn:
        row = conn.execute("SELECT COUNT(*) AS cnt FROM subjects;").fetchone()
        return int(row["cnt"]) if row is not None else 0


# ---------------------------------------------------------------------------
# Topic CRUD operations
# ---------------------------------------------------------------------------


def list_topics(
    subject_id: int,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> list[Topic]:
    """List all topics for a subject in creation order."""
    with get_connection(db_path) as conn:
        _ensure_subject_exists(conn, subject_id)
        rows = conn.execute(
            """
            SELECT id, subject_id, name, is_completed, created_at
            FROM topics
            WHERE subject_id = ?
            ORDER BY id ASC;
            """,
            (subject_id,),
        ).fetchall()
        return [_row_to_topic(row) for row in rows]


def create_topic(
    subject_id: int,
    name: str,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> Topic:
    """Add a single topic to an existing subject."""
    created = create_topics_bulk(subject_id, [name], db_path=db_path)
    if not created:
        raise ValidationError("Topic name cannot be empty.")
    return created[0]


def create_topics_bulk(
    subject_id: int,
    names: Sequence[str],
    db_path: Path | str = DEFAULT_DB_PATH,
) -> list[Topic]:
    """Add multiple topics to a subject atomically, preventing blank/duplicate names."""
    with get_connection(db_path) as conn:
        _ensure_subject_exists(conn, subject_id)
        existing_rows = conn.execute(
            "SELECT name FROM topics WHERE subject_id = ?;",
            (subject_id,),
        ).fetchall()
        existing_keys = {str(r["name"]).strip().casefold() for r in existing_rows}
        to_insert = _parse_topic_lines(names, existing_casefolded=existing_keys)
        if not to_insert:
            raise ValidationError("Please enter at least one non-empty topic name.")

        now = _utc_now_iso()
        inserted: list[Topic] = []
        for topic_name in to_insert:
            try:
                cursor = conn.execute(
                    """
                    INSERT INTO topics (subject_id, name, is_completed, created_at)
                    VALUES (?, ?, 0, ?);
                    """,
                    (subject_id, topic_name, now),
                )
            except sqlite3.IntegrityError as exc:
                raise DuplicateError(
                    f"Duplicate topic '{topic_name}' within the same subject is not allowed."
                ) from exc
            inserted.append(
                Topic(
                    id=int(cursor.lastrowid),
                    subject_id=subject_id,
                    name=topic_name,
                    is_completed=False,
                    created_at=now,
                )
            )
        return inserted


def rename_topic(
    topic_id: int,
    new_name: str,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> Topic:
    """Rename an existing topic while enforcing uniqueness within its subject."""
    cleaned = validate_non_empty_name(new_name, entity_label="Topic name")
    with get_connection(db_path) as conn:
        row = conn.execute(
            "SELECT id, subject_id, name, is_completed, created_at FROM topics WHERE id = ?;",
            (topic_id,),
        ).fetchone()
        if row is None:
            raise NotFoundError(f"Topic with ID {topic_id} was not found.")

        subject_id = int(row["subject_id"])
        siblings = conn.execute(
            "SELECT id, name FROM topics WHERE subject_id = ?;",
            (subject_id,),
        ).fetchall()
        target_key = cleaned.casefold()
        for sibling in siblings:
            if int(sibling["id"]) != topic_id and str(sibling["name"]).strip().casefold() == target_key:
                raise DuplicateError(
                    f"Duplicate topic '{cleaned}' within the same subject is not allowed."
                )

        try:
            conn.execute(
                "UPDATE topics SET name = ? WHERE id = ?;",
                (cleaned, topic_id),
            )
        except sqlite3.IntegrityError as exc:
            raise DuplicateError(
                f"Duplicate topic '{cleaned}' within the same subject is not allowed."
            ) from exc

        return Topic(
            id=topic_id,
            subject_id=subject_id,
            name=cleaned,
            is_completed=bool(row["is_completed"]),
            created_at=str(row["created_at"]),
        )


def set_topic_completed(
    topic_id: int,
    is_completed: bool,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> Topic:
    """Mark a topic as completed or incomplete."""
    flag = 1 if bool(is_completed) else 0
    with get_connection(db_path) as conn:
        cursor = conn.execute(
            "UPDATE topics SET is_completed = ? WHERE id = ?;",
            (flag, topic_id),
        )
        if cursor.rowcount == 0:
            raise NotFoundError(f"Topic with ID {topic_id} was not found.")
        row = conn.execute(
            "SELECT id, subject_id, name, is_completed, created_at FROM topics WHERE id = ?;",
            (topic_id,),
        ).fetchone()
        if row is None:
            raise NotFoundError(f"Topic with ID {topic_id} was not found.")
        return _row_to_topic(row)


def delete_topic(
    topic_id: int,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> bool:
    """Delete a topic by ID."""
    with get_connection(db_path) as conn:
        cursor = conn.execute("DELETE FROM topics WHERE id = ?;", (topic_id,))
        return cursor.rowcount > 0


def get_syllabus_completion(
    subject_id: int,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> tuple[int, int, float | None]:
    """Return (completed_topics, total_topics, percentage_or_None) for a subject."""
    with get_connection(db_path) as conn:
        _ensure_subject_exists(conn, subject_id)
        row = conn.execute(
            """
            SELECT
                COUNT(*) AS total,
                COALESCE(SUM(is_completed), 0) AS completed
            FROM topics
            WHERE subject_id = ?;
            """,
            (subject_id,),
        ).fetchone()
        total = int(row["total"]) if row is not None else 0
        completed = int(row["completed"]) if row is not None else 0
        if total == 0:
            return 0, 0, None
        return completed, total, round((completed / total) * 100.0, 1)


# ---------------------------------------------------------------------------
# Persistent User Settings
# ---------------------------------------------------------------------------


def _settings_to_kv(settings: UserSettings) -> dict[str, str]:
    validated = settings.validate()
    return {
        "daily_study_minutes": str(validated.daily_study_minutes),
        "weekly_days_off": json.dumps(validated.weekly_days_off),
        "focus_duration": str(validated.focus_duration),
        "short_break_duration": str(validated.short_break_duration),
        "long_break_duration": str(validated.long_break_duration),
        "long_break_interval": str(validated.long_break_interval),
        "preferred_start_time": validated.preferred_start_time,
    }


def get_settings(db_path: Path | str = DEFAULT_DB_PATH) -> UserSettings:
    """Load persisted settings merged with defaults."""
    defaults = UserSettings()
    with get_connection(db_path) as conn:
        rows = conn.execute("SELECT key, value FROM settings;").fetchall()
    raw = {str(row["key"]): str(row["value"]) for row in rows}
    if not raw:
        return defaults

    try:
        days_off = (
            json.loads(raw["weekly_days_off"])
            if "weekly_days_off" in raw
            else list(defaults.weekly_days_off)
        )
        loaded = UserSettings(
            daily_study_minutes=int(
                raw.get("daily_study_minutes", defaults.daily_study_minutes)
            ),
            weekly_days_off=days_off,
            focus_duration=int(raw.get("focus_duration", defaults.focus_duration)),
            short_break_duration=int(
                raw.get("short_break_duration", defaults.short_break_duration)
            ),
            long_break_duration=int(
                raw.get("long_break_duration", defaults.long_break_duration)
            ),
            long_break_interval=int(
                raw.get("long_break_interval", defaults.long_break_interval)
            ),
            preferred_start_time=raw.get(
                "preferred_start_time", defaults.preferred_start_time
            ),
        )
        return loaded.validate()
    except (ValueError, TypeError, json.JSONDecodeError, ValidationError) as exc:
        raise DatabaseError(f"Stored settings are invalid: {exc}") from exc


def save_settings(
    user_settings: UserSettings,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> UserSettings:
    """Validate and persist user settings into the SQLite settings table."""
    validated = user_settings.validate()
    kv_pairs = _settings_to_kv(validated)
    with get_connection(db_path) as conn:
        for key, value in kv_pairs.items():
            conn.execute(
                """
                INSERT INTO settings (key, value)
                VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value;
                """,
                (key, value),
            )
    return validated


def reset_settings(db_path: Path | str = DEFAULT_DB_PATH) -> UserSettings:
    """Reset persisted user settings back to application defaults."""
    defaults = UserSettings()
    return save_settings(defaults, db_path=db_path)


# ---------------------------------------------------------------------------
# Schedule Plan Persistence & Stale-Plan Detection
# ---------------------------------------------------------------------------

_PLAN_META_KEYS = (
    "plan_allocation_fingerprint",
    "plan_preview_fingerprint",
    "plan_generated_at",
    "plan_start_date",
)


def compute_allocation_fingerprint(
    subjects: Sequence[Subject],
    settings: UserSettings,
) -> str:
    """Hash scheduling inputs that affect daily minute allocations."""
    validated = settings.validate()
    payload = {
        "daily_study_minutes": validated.daily_study_minutes,
        "weekly_days_off": sorted(validated.weekly_days_off),
        "subjects": sorted(
            (
                int(subj.id) if subj.id is not None else -1,
                subj.exam_date,
                int(subj.difficulty),
            )
            for subj in subjects
        ),
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def compute_preview_fingerprint(settings: UserSettings) -> str:
    """Hash settings that affect block breakdown and timeline preview only."""
    validated = settings.validate()
    payload = {
        "focus_duration": validated.focus_duration,
        "short_break_duration": validated.short_break_duration,
        "long_break_duration": validated.long_break_duration,
        "long_break_interval": validated.long_break_interval,
        "preferred_start_time": validated.preferred_start_time,
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _row_to_plan_entry(row: sqlite3.Row) -> PlanEntry:
    return PlanEntry(
        id=int(row["id"]),
        subject_id=int(row["subject_id"]),
        date=str(row["date"]),
        planned_minutes=int(row["planned_minutes"]),
    )


def _upsert_plan_metadata(
    conn: sqlite3.Connection,
    *,
    allocation_fingerprint: str,
    preview_fingerprint: str,
    generated_at: str,
    plan_start_date: str,
) -> None:
    meta = {
        "plan_allocation_fingerprint": allocation_fingerprint,
        "plan_preview_fingerprint": preview_fingerprint,
        "plan_generated_at": generated_at,
        "plan_start_date": plan_start_date,
    }
    for key, value in meta.items():
        conn.execute(
            """
            INSERT INTO settings (key, value)
            VALUES (?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value;
            """,
            (key, value),
        )


def save_schedule(
    entries: Sequence[PlanEntry],
    start_date: str | date,
    *,
    replace_future: bool = True,
    allocation_fingerprint: str | None = None,
    preview_fingerprint: str | None = None,
    extra_metadata: dict[str, str] | None = None,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> int:
    """Persist generated plan entries transactionally while preserving past history.

    When ``replace_future`` is True, existing entries on or after ``start_date``
    are replaced atomically; historical entries strictly before ``start_date`` are
    kept intact. Any failure rolls back the entire transaction.
    """
    start_iso = validate_iso_date(
        start_date,
        allow_past=True,
        field_label="Schedule start date",
    )
    if allocation_fingerprint is None or preview_fingerprint is None:
        current_subjects = list_subjects(db_path=db_path)
        current_settings = get_settings(db_path=db_path)
        if allocation_fingerprint is None:
            allocation_fingerprint = compute_allocation_fingerprint(
                current_subjects, current_settings
            )
        if preview_fingerprint is None:
            preview_fingerprint = compute_preview_fingerprint(current_settings)

    now_iso = _utc_now_iso()

    with get_connection(db_path) as conn:
        if replace_future:
            conn.execute("DELETE FROM plan WHERE date >= ?;", (start_iso,))

        seen_keys: set[tuple[int, str]] = set()
        inserted_count = 0
        for entry in entries:
            if entry.planned_minutes <= 0:
                raise ValidationError("Plan entries must have positive planned minutes.")
            pair = (entry.subject_id, entry.date)
            if pair in seen_keys:
                raise DuplicateError(
                    f"Duplicate plan entry for subject {entry.subject_id} on {entry.date}."
                )
            seen_keys.add(pair)

            try:
                conn.execute(
                    """
                    INSERT INTO plan (subject_id, date, planned_minutes)
                    VALUES (?, ?, ?);
                    """,
                    (entry.subject_id, entry.date, entry.planned_minutes),
                )
            except sqlite3.IntegrityError as exc:
                msg = str(exc).lower()
                if "foreign key" in msg:
                    raise NotFoundError(
                        f"Subject with ID {entry.subject_id} was not found."
                    ) from exc
                raise DuplicateError(
                    f"A plan entry already exists for subject {entry.subject_id} on {entry.date}."
                ) from exc
            inserted_count += 1

        _upsert_plan_metadata(
            conn,
            allocation_fingerprint=allocation_fingerprint,
            preview_fingerprint=preview_fingerprint,
            generated_at=now_iso,
            plan_start_date=start_iso,
        )
        if extra_metadata:
            for meta_key, meta_val in extra_metadata.items():
                conn.execute(
                    """
                    INSERT INTO settings (key, value)
                    VALUES (?, ?)
                    ON CONFLICT(key) DO UPDATE SET value = excluded.value;
                    """,
                    (meta_key, meta_val),
                )
        return inserted_count


def apply_adaptive_replan(
    preview,
    *,
    is_timer_active: bool = False,
    reference_date: date | None = None,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> int:
    """Validate freshness and persist an adaptive replan preview atomically."""
    from planner.replanner import compute_replan_fingerprint

    today_iso = (reference_date or date.today()).isoformat()
    if is_timer_active and preview.replan_start_date == today_iso:
        raise ValidationError(
            "An active or paused timer is running. Resolve the timer before applying "
            "a replan that affects today, or choose tomorrow as the replanning start date."
        )

    subjects = list_subjects(db_path=db_path)
    user_settings = get_settings(db_path=db_path)
    existing_plans = get_plan_entries_in_range("1900-01-01", "2999-12-31", db_path=db_path)
    sessions = list_study_sessions(db_path=db_path)

    current_fp = compute_replan_fingerprint(
        subjects,
        user_settings,
        existing_plans,
        sessions,
        preview.replan_start_date,
    )
    if current_fp != preview.input_fingerprint:
        raise ValidationError(
            "Subjects, settings, schedule, or completed sessions changed since this "
            "replan preview was generated. Regenerate the preview before applying."
        )

    return save_schedule(
        preview.proposed_entries,
        start_date=preview.replan_start_date,
        replace_future=True,
        allocation_fingerprint=compute_allocation_fingerprint(subjects, user_settings),
        preview_fingerprint=compute_preview_fingerprint(user_settings),
        extra_metadata={
            "plan_last_replan_at": _utc_now_iso(),
            "plan_last_replan_start": preview.replan_start_date,
        },
        db_path=db_path,
    )


def get_plan_entries_by_date(
    plan_date: str | date,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> list[PlanEntry]:
    """Retrieve all scheduled plan entries for a single ISO date."""
    date_iso = validate_iso_date(plan_date, allow_past=True, field_label="Plan date")
    with get_connection(db_path) as conn:
        rows = conn.execute(
            """
            SELECT id, subject_id, date, planned_minutes
            FROM plan
            WHERE date = ?
            ORDER BY planned_minutes DESC, subject_id ASC;
            """,
            (date_iso,),
        ).fetchall()
        return [_row_to_plan_entry(row) for row in rows]


def get_plan_entries_in_range(
    start_date: str | date,
    end_date: str | date,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> list[PlanEntry]:
    """Retrieve scheduled plan entries within [start_date, end_date] inclusive."""
    start_iso = validate_iso_date(start_date, allow_past=True, field_label="Start date")
    end_iso = validate_iso_date(end_date, allow_past=True, field_label="End date")
    if end_iso < start_iso:
        raise ValidationError("End date cannot be earlier than start date.")

    with get_connection(db_path) as conn:
        rows = conn.execute(
            """
            SELECT id, subject_id, date, planned_minutes
            FROM plan
            WHERE date BETWEEN ? AND ?
            ORDER BY date ASC, planned_minutes DESC, subject_id ASC;
            """,
            (start_iso, end_iso),
        ).fetchall()
        return [_row_to_plan_entry(row) for row in rows]


def get_plan_entries_by_subject(
    subject_id: int,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> list[PlanEntry]:
    """Retrieve all scheduled plan entries belonging to a subject."""
    with get_connection(db_path) as conn:
        rows = conn.execute(
            """
            SELECT id, subject_id, date, planned_minutes
            FROM plan
            WHERE subject_id = ?
            ORDER BY date ASC;
            """,
            (subject_id,),
        ).fetchall()
        return [_row_to_plan_entry(row) for row in rows]


def count_planned_days(
    start_date: str | date | None = None,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> int:
    """Count distinct planned study dates (optionally on or after start_date)."""
    with get_connection(db_path) as conn:
        if start_date is None:
            row = conn.execute("SELECT COUNT(DISTINCT date) AS cnt FROM plan;").fetchone()
        else:
            start_iso = validate_iso_date(
                start_date, allow_past=True, field_label="Start date"
            )
            row = conn.execute(
                "SELECT COUNT(DISTINCT date) AS cnt FROM plan WHERE date >= ?;",
                (start_iso,),
            ).fetchone()
        return int(row["cnt"]) if row is not None else 0


def get_total_planned_minutes(
    start_date: str | date | None = None,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> int:
    """Return total planned minutes (optionally on or after start_date)."""
    with get_connection(db_path) as conn:
        if start_date is None:
            row = conn.execute(
                "SELECT COALESCE(SUM(planned_minutes), 0) AS total FROM plan;"
            ).fetchone()
        else:
            start_iso = validate_iso_date(
                start_date, allow_past=True, field_label="Start date"
            )
            row = conn.execute(
                "SELECT COALESCE(SUM(planned_minutes), 0) AS total FROM plan WHERE date >= ?;",
                (start_iso,),
            ).fetchone()
        return int(row["total"]) if row is not None else 0


def get_plan_date_bounds(
    db_path: Path | str = DEFAULT_DB_PATH,
) -> tuple[str | None, str | None]:
    """Return (min_date, max_date) across saved plan entries, or (None, None)."""
    with get_connection(db_path) as conn:
        row = conn.execute(
            "SELECT MIN(date) AS min_d, MAX(date) AS max_d FROM plan;"
        ).fetchone()
        if row is None or row["min_d"] is None:
            return None, None
        return str(row["min_d"]), str(row["max_d"])


def clear_future_schedule(
    from_date: str | date | None = None,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> int:
    """Delete plan entries on or after ``from_date`` (default today) and return count."""
    from_iso = validate_iso_date(
        from_date or date.today(),
        allow_past=True,
        field_label="Clear from date",
    )
    with get_connection(db_path) as conn:
        cursor = conn.execute("DELETE FROM plan WHERE date >= ?;", (from_iso,))
        deleted = int(cursor.rowcount)
        remaining_future = conn.execute(
            "SELECT COUNT(*) AS cnt FROM plan WHERE date >= ?;",
            (from_iso,),
        ).fetchone()
        if remaining_future is not None and int(remaining_future["cnt"]) == 0:
            placeholders = ",".join("?" for _ in _PLAN_META_KEYS)
            conn.execute(
                f"DELETE FROM settings WHERE key IN ({placeholders});",
                _PLAN_META_KEYS,
            )
        return deleted


def get_schedule_consistency_status(
    *,
    reference_date: date | None = None,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> ScheduleConsistencyStatus:
    """Detect whether the persisted schedule is stale or preview settings changed."""
    today = reference_date or date.today()
    today_iso = today.isoformat()

    with get_connection(db_path) as conn:
        total_days_row = conn.execute(
            "SELECT COUNT(DISTINCT date) AS cnt FROM plan;"
        ).fetchone()
        future_days_row = conn.execute(
            "SELECT COUNT(DISTINCT date) AS cnt FROM plan WHERE date >= ?;",
            (today_iso,),
        ).fetchone()
        placeholders = ",".join("?" for _ in _PLAN_META_KEYS)
        meta_rows = conn.execute(
            f"SELECT key, value FROM settings WHERE key IN ({placeholders});",
            _PLAN_META_KEYS,
        ).fetchall()

    has_plan = bool(total_days_row and int(total_days_row["cnt"]) > 0)
    has_future_plan = bool(future_days_row and int(future_days_row["cnt"]) > 0)
    meta = {str(r["key"]): str(r["value"]) for r in meta_rows}

    if not has_future_plan:
        return ScheduleConsistencyStatus(
            has_plan=has_plan,
            has_future_plan=False,
            is_stale=False,
            preview_changed=False,
            generated_at=meta.get("plan_generated_at"),
            plan_start_date=meta.get("plan_start_date"),
        )

    subjects = list_subjects(db_path=db_path)
    user_settings = get_settings(db_path=db_path)
    current_alloc_fp = compute_allocation_fingerprint(subjects, user_settings)
    current_preview_fp = compute_preview_fingerprint(user_settings)

    stored_alloc_fp = meta.get("plan_allocation_fingerprint")
    stored_preview_fp = meta.get("plan_preview_fingerprint")

    is_stale = stored_alloc_fp is None or stored_alloc_fp != current_alloc_fp
    preview_changed = (
        stored_preview_fp is not None and stored_preview_fp != current_preview_fp
    )

    return ScheduleConsistencyStatus(
        has_plan=has_plan,
        has_future_plan=True,
        is_stale=is_stale,
        preview_changed=preview_changed,
        generated_at=meta.get("plan_generated_at"),
        plan_start_date=meta.get("plan_start_date"),
    )


# ---------------------------------------------------------------------------
# Completed Study Session Logging & Statistics
# ---------------------------------------------------------------------------

_SESSION_COLUMNS_SQL = """
    id,
    subject_id,
    start_time,
    duration_minutes,
    end_time,
    actual_seconds,
    planned_duration_seconds,
    completion_type,
    planned_date,
    session_uuid
"""


def _row_to_session(row: sqlite3.Row) -> StudySession:
    return StudySession(
        id=int(row["id"]),
        subject_id=int(row["subject_id"]),
        start_time=str(row["start_time"]),
        duration_minutes=int(row["duration_minutes"]),
        end_time=str(row["end_time"]) if row["end_time"] is not None else None,
        actual_seconds=(
            int(row["actual_seconds"]) if row["actual_seconds"] is not None else None
        ),
        planned_duration_seconds=(
            int(row["planned_duration_seconds"])
            if row["planned_duration_seconds"] is not None
            else None
        ),
        completion_type=str(row["completion_type"] or "completed"),
        planned_date=(
            str(row["planned_date"]) if row["planned_date"] is not None else None
        ),
        session_uuid=(
            str(row["session_uuid"]) if row["session_uuid"] is not None else None
        ),
    )


def _to_local_aware(dt: datetime, local_tz=None) -> datetime:
    tz = local_tz or datetime.now().astimezone().tzinfo
    if dt.tzinfo is None:
        return dt.replace(tzinfo=tz)
    return dt.astimezone(tz)


def split_session_seconds_by_local_date(
    session: StudySession,
    *,
    local_tz=None,
) -> dict[str, int]:
    """Attribute a session's effective active seconds across local calendar dates.

    When a session spans local midnight between ``start_time`` and ``end_time``,
    active seconds are distributed proportionally across each local calendar date
    using largest-remainder integer rounding so the sum equals ``effective_seconds``.
    """
    tz = local_tz or datetime.now().astimezone().tzinfo
    start_dt = _to_local_aware(datetime.fromisoformat(session.start_time.strip()), tz)
    total_sec = session.effective_seconds

    if session.end_time is not None:
        end_dt = _to_local_aware(datetime.fromisoformat(session.end_time.strip()), tz)
    else:
        end_dt = start_dt + timedelta(seconds=total_sec)

    if end_dt <= start_dt:
        end_dt = start_dt + timedelta(seconds=total_sec)

    start_day = start_dt.date()
    end_day = end_dt.date()
    # Subtract 1 microsecond when ending exactly at 00:00:00 so an exact midnight
    # boundary does not create a 0-second entry on the next day.
    if end_dt.time() == time(0, 0) and end_day > start_day:
        end_day = (end_dt - timedelta(microseconds=1)).date()

    if start_day == end_day:
        return {start_day.isoformat(): total_sec}

    wall_by_day: list[tuple[str, float]] = []
    cursor_day = start_day
    while cursor_day <= end_day:
        day_start = datetime.combine(cursor_day, time(0, 0), tzinfo=tz)
        next_day_start = day_start + timedelta(days=1)
        seg_start = max(start_dt, day_start)
        seg_end = min(end_dt, next_day_start)
        span = max(0.0, (seg_end - seg_start).total_seconds())
        wall_by_day.append((cursor_day.isoformat(), span))
        cursor_day += timedelta(days=1)

    total_wall = sum(span for _, span in wall_by_day)
    if total_wall <= 0:
        return {start_day.isoformat(): total_sec}

    raw_shares = {
        day_iso: total_sec * (span / total_wall) for day_iso, span in wall_by_day
    }
    floored = {day_iso: int(math.floor(val)) for day_iso, val in raw_shares.items()}
    leftover = total_sec - sum(floored.values())

    if leftover > 0:
        order = sorted(
            raw_shares.keys(),
            key=lambda d: (-(raw_shares[d] - floored[d]), d),
        )
        for day_iso in order[:leftover]:
            floored[day_iso] += 1

    return {day_iso: sec for day_iso, sec in floored.items() if sec > 0}


def calculate_study_streak(
    active_dates: set[date],
    *,
    reference_date: date | None = None,
    weekly_days_off: Sequence[str] = (),
) -> int:
    """Calculate consecutive active study days ending today or yesterday.

    Policy:
    - Before today's first session is logged, yesterday's streak remains active.
    - Configured ``weekly_days_off`` bridge a streak without breaking it and do
      not add unstudied days to the streak count.
    """
    if not active_dates:
        return 0

    today = reference_date or date.today()
    days_off = set(weekly_days_off)
    min_date = min(active_dates)

    anchor = today
    if anchor not in active_dates:
        candidate = today - timedelta(days=1)
        bridged = 0
        while (
            candidate not in active_dates
            and candidate.strftime("%A") in days_off
            and bridged < 7
            and candidate >= min_date
        ):
            candidate -= timedelta(days=1)
            bridged += 1
        if candidate in active_dates:
            anchor = candidate
        else:
            return 0

    streak = 0
    cursor = anchor
    while cursor >= min_date:
        if cursor in active_dates:
            streak += 1
            cursor -= timedelta(days=1)
        elif cursor.strftime("%A") in days_off:
            cursor -= timedelta(days=1)
        else:
            break
    return streak


def save_study_session(
    session: StudySession,
    *,
    ignore_duplicate_uuid: bool = False,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> StudySession:
    """Persist a completed or early-finished study session idempotently."""
    with get_connection(db_path) as conn:
        _ensure_subject_exists(conn, session.subject_id)

        if session.session_uuid is not None:
            existing = conn.execute(
                f"SELECT {_SESSION_COLUMNS_SQL} FROM sessions WHERE session_uuid = ?;",
                (session.session_uuid,),
            ).fetchone()
            if existing is not None:
                if ignore_duplicate_uuid:
                    return _row_to_session(existing)
                raise DuplicateError(
                    f"Study session with UUID '{session.session_uuid}' already exists."
                )

        session_uuid = session.session_uuid or uuid.uuid4().hex
        actual_sec = session.effective_seconds
        compat_minutes = max(1, actual_sec // 60) if session.actual_seconds is not None else session.duration_minutes

        try:
            cursor = conn.execute(
                """
                INSERT INTO sessions (
                    subject_id,
                    start_time,
                    duration_minutes,
                    end_time,
                    actual_seconds,
                    planned_duration_seconds,
                    completion_type,
                    planned_date,
                    session_uuid
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    session.subject_id,
                    session.start_time,
                    compat_minutes,
                    session.end_time,
                    actual_sec,
                    session.planned_duration_seconds,
                    session.completion_type,
                    session.planned_date,
                    session_uuid,
                ),
            )
        except sqlite3.IntegrityError as exc:
            msg = str(exc).lower()
            if "foreign key" in msg:
                raise NotFoundError(
                    f"Subject with ID {session.subject_id} was not found."
                ) from exc
            if ignore_duplicate_uuid and session.session_uuid is not None:
                existing = conn.execute(
                    f"SELECT {_SESSION_COLUMNS_SQL} FROM sessions WHERE session_uuid = ?;",
                    (session.session_uuid,),
                ).fetchone()
                if existing is not None:
                    return _row_to_session(existing)
            raise DuplicateError("Duplicate study session identifier.") from exc

        row = conn.execute(
            f"SELECT {_SESSION_COLUMNS_SQL} FROM sessions WHERE id = ?;",
            (int(cursor.lastrowid),),
        ).fetchone()
        if row is None:
            raise DatabaseError("Saved study session could not be retrieved.")
        return _row_to_session(row)


def get_study_session(
    session_id: int,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> StudySession | None:
    """Retrieve a study session by primary key ID."""
    with get_connection(db_path) as conn:
        row = conn.execute(
            f"SELECT {_SESSION_COLUMNS_SQL} FROM sessions WHERE id = ?;",
            (session_id,),
        ).fetchone()
        return _row_to_session(row) if row is not None else None


def get_study_session_by_uuid(
    session_uuid: str,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> StudySession | None:
    """Retrieve a study session by its unique session UUID."""
    with get_connection(db_path) as conn:
        row = conn.execute(
            f"SELECT {_SESSION_COLUMNS_SQL} FROM sessions WHERE session_uuid = ?;",
            (session_uuid,),
        ).fetchone()
        return _row_to_session(row) if row is not None else None


def list_study_sessions(
    *,
    limit: int | None = None,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> list[StudySession]:
    """List study sessions ordered newest-first."""
    limit_sql = "LIMIT ?" if limit is not None else ""
    params: list[object] = []
    if limit is not None:
        if limit <= 0:
            raise ValidationError("Limit must be a positive integer.")
        params.append(limit)

    with get_connection(db_path) as conn:
        rows = conn.execute(
            f"""
            SELECT {_SESSION_COLUMNS_SQL}
            FROM sessions
            ORDER BY start_time DESC, id DESC
            {limit_sql};
            """,
            params,
        ).fetchall()
        return [_row_to_session(row) for row in rows]


def get_sessions_by_date(
    target_date: str | date,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> list[StudySession]:
    """Return all sessions that contribute active focus seconds on ``target_date``."""
    target_iso = validate_iso_date(
        target_date, allow_past=True, field_label="Session date"
    )
    all_sessions = list_study_sessions(db_path=db_path)
    return [
        sess
        for sess in all_sessions
        if target_iso in split_session_seconds_by_local_date(sess)
    ]


def get_sessions_in_range(
    start_date: str | date,
    end_date: str | date,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> list[StudySession]:
    """Return sessions touching any local calendar date in [start_date, end_date]."""
    start_iso = validate_iso_date(start_date, allow_past=True, field_label="Start date")
    end_iso = validate_iso_date(end_date, allow_past=True, field_label="End date")
    if end_iso < start_iso:
        raise ValidationError("End date cannot be earlier than start date.")

    all_sessions = list_study_sessions(db_path=db_path)
    matched: list[StudySession] = []
    for sess in all_sessions:
        day_map = split_session_seconds_by_local_date(sess)
        if any(start_iso <= day_iso <= end_iso for day_iso in day_map):
            matched.append(sess)
    return matched


def get_sessions_by_subject(
    subject_id: int,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> list[StudySession]:
    """Retrieve all study sessions logged for a subject, newest first."""
    with get_connection(db_path) as conn:
        rows = conn.execute(
            f"""
            SELECT {_SESSION_COLUMNS_SQL}
            FROM sessions
            WHERE subject_id = ?
            ORDER BY start_time DESC, id DESC;
            """,
            (subject_id,),
        ).fetchall()
        return [_row_to_session(row) for row in rows]


def get_total_study_seconds(db_path: Path | str = DEFAULT_DB_PATH) -> int:
    """Return total authoritative focused study seconds across all logged sessions."""
    with get_connection(db_path) as conn:
        row = conn.execute(
            """
            SELECT COALESCE(SUM(COALESCE(actual_seconds, duration_minutes * 60)), 0) AS total_sec
            FROM sessions;
            """
        ).fetchone()
        return int(row["total_sec"]) if row is not None else 0


def get_total_study_minutes(db_path: Path | str = DEFAULT_DB_PATH) -> float:
    """Return total authoritative focused study minutes across all logged sessions."""
    return round(get_total_study_seconds(db_path=db_path) / 60.0, 2)


def get_actual_seconds_for_subject_on_date(
    subject_id: int,
    target_date: str | date,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> int:
    """Return actual focused seconds recorded for ``subject_id`` on local ``target_date``."""
    target_iso = validate_iso_date(
        target_date, allow_past=True, field_label="Target date"
    )
    sessions = get_sessions_by_subject(subject_id, db_path=db_path)
    return sum(
        split_session_seconds_by_local_date(sess).get(target_iso, 0)
        for sess in sessions
    )


def get_today_study_summary(
    *,
    reference_date: date | None = None,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> TodayStudySummary:
    """Compute today's actual study time, full focus session count, and goal completion."""
    today = reference_date or date.today()
    today_iso = today.isoformat()
    user_settings = get_settings(db_path=db_path)
    sessions = list_study_sessions(db_path=db_path)

    total_seconds = 0
    today_sessions = 0
    for sess in sessions:
        day_split = split_session_seconds_by_local_date(sess)
        sec_today = day_split.get(today_iso, 0)
        if sec_today > 0:
            total_seconds += sec_today
            if sess.completion_type == "completed":
                today_sessions += 1

    total_minutes = round(total_seconds / 60.0, 1)
    goal_minutes = user_settings.daily_study_minutes
    goal_pct = round((total_seconds / (goal_minutes * 60.0)) * 100.0, 1) if goal_minutes > 0 else 0.0
    capped_progress = max(0.0, min(1.0, goal_pct / 100.0))

    return TodayStudySummary(
        date_iso=today_iso,
        total_seconds=total_seconds,
        total_minutes=total_minutes,
        session_count=today_sessions,
        goal_minutes=goal_minutes,
        goal_percentage=goal_pct,
        capped_progress=capped_progress,
    )


def get_recent_sessions(
    limit: int = 8,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> list[SessionRecordView]:
    """Return recent study sessions joined with subject name and color."""
    if limit <= 0:
        raise ValidationError("Limit must be a positive integer.")
    with get_connection(db_path) as conn:
        rows = conn.execute(
            """
            SELECT
                se.id,
                se.subject_id,
                se.start_time,
                se.duration_minutes,
                se.end_time,
                se.actual_seconds,
                se.planned_duration_seconds,
                se.completion_type,
                se.planned_date,
                se.session_uuid,
                su.name AS subject_name,
                su.color AS subject_color
            FROM sessions AS se
            INNER JOIN subjects AS su ON su.id = se.subject_id
            ORDER BY se.start_time DESC, se.id DESC
            LIMIT ?;
            """,
            (limit,),
        ).fetchall()
        return [
            SessionRecordView(
                session=_row_to_session(row),
                subject_name=str(row["subject_name"]),
                subject_color=str(row["subject_color"]),
            )
            for row in rows
        ]


def get_weekly_study_hours(
    *,
    reference_date: date | None = None,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> tuple[list[str], list[float]]:
    """Return Monday-Sunday labels and actual logged focus hours for the current week."""
    today = reference_date or date.today()
    week_start = today - timedelta(days=today.weekday())
    day_dates = [week_start + timedelta(days=offset) for offset in range(7)]
    day_isos = [d.isoformat() for d in day_dates]
    seconds_by_day: dict[str, int] = {iso: 0 for iso in day_isos}

    for sess in list_study_sessions(db_path=db_path):
        for day_iso, sec in split_session_seconds_by_local_date(sess).items():
            if day_iso in seconds_by_day:
                seconds_by_day[day_iso] += sec

    labels = [d.strftime("%a") for d in day_dates]
    hours = [round(seconds_by_day[iso] / 3600.0, 2) for iso in day_isos]
    return labels, hours


def get_study_streak(
    *,
    reference_date: date | None = None,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> int:
    """Compute current study streak across distinct local calendar dates with sessions."""
    user_settings = get_settings(db_path=db_path)
    active_dates: set[date] = set()
    for sess in list_study_sessions(db_path=db_path):
        for day_iso, sec in split_session_seconds_by_local_date(sess).items():
            if sec > 0:
                active_dates.add(date.fromisoformat(day_iso))
    return calculate_study_streak(
        active_dates,
        reference_date=reference_date,
        weekly_days_off=user_settings.weekly_days_off,
    )
