"""Domain models, constants, and validation helpers for Smart Study Planner."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
import re


SUBJECT_COLOR_PALETTE: dict[str, str] = {
    "#4F46E5": "Indigo",
    "#10B981": "Emerald",
    "#F59E0B": "Amber",
    "#EF4444": "Coral",
    "#0EA5E9": "Sky",
    "#8B5CF6": "Violet",
    "#EC4899": "Rose",
    "#14B8A6": "Teal",
}

WEEKDAY_NAMES: tuple[str, ...] = (
    "Monday",
    "Tuesday",
    "Wednesday",
    "Thursday",
    "Friday",
    "Saturday",
    "Sunday",
)

TIME_24H_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
MAX_NAME_LENGTH = 100


class PlannerError(Exception):
    """Base exception for Smart Study Planner domain and storage errors."""


class ValidationError(PlannerError):
    """Raised when user input or model data violates domain constraints."""


class DuplicateError(ValidationError):
    """Raised when attempting to create a duplicate subject or topic."""


class NotFoundError(PlannerError):
    """Raised when a requested database record does not exist."""


class DatabaseError(PlannerError):
    """Raised when an unexpected SQLite persistence error occurs."""


def validate_non_empty_name(raw_name: str, entity_label: str = "Name") -> str:
    """Strip and validate a required entity name."""
    if not isinstance(raw_name, str):
        raise ValidationError(f"{entity_label} must be text.")
    cleaned = " ".join(raw_name.strip().split())
    if not cleaned:
        raise ValidationError(f"{entity_label} cannot be empty.")
    if len(cleaned) > MAX_NAME_LENGTH:
        raise ValidationError(
            f"{entity_label} cannot exceed {MAX_NAME_LENGTH} characters."
        )
    return cleaned


def validate_iso_date(
    raw_date: str | date,
    *,
    allow_past: bool = False,
    reference_date: date | None = None,
    field_label: str = "Examination date",
) -> str:
    """Validate an ISO YYYY-MM-DD date string (or date object) and return YYYY-MM-DD."""
    if isinstance(raw_date, datetime):
        parsed = raw_date.date()
    elif isinstance(raw_date, date):
        parsed = raw_date
    elif isinstance(raw_date, str):
        stripped = raw_date.strip()
        try:
            parsed = date.fromisoformat(stripped)
        except ValueError as exc:
            raise ValidationError(
                f"{field_label} must be a valid YYYY-MM-DD date."
            ) from exc
    else:
        raise ValidationError(f"{field_label} must be a valid date.")

    today = reference_date or date.today()
    if not allow_past and parsed < today:
        raise ValidationError(f"{field_label} cannot be in the past.")
    return parsed.isoformat()


def validate_difficulty(difficulty: int) -> int:
    """Ensure subject difficulty is an integer between 1 and 5 inclusive."""
    if isinstance(difficulty, bool) or not isinstance(difficulty, int):
        raise ValidationError("Difficulty must be an integer between 1 and 5.")
    if not 1 <= difficulty <= 5:
        raise ValidationError("Difficulty must be between 1 and 5.")
    return difficulty


def validate_subject_color(color: str) -> str:
    """Validate a subject hex color against the fixed application palette."""
    if not isinstance(color, str):
        raise ValidationError("Subject color must be a valid hex string.")
    normalized = color.strip().upper()
    if normalized not in SUBJECT_COLOR_PALETTE:
        allowed = ", ".join(SUBJECT_COLOR_PALETTE.keys())
        raise ValidationError(f"Subject color must be one of: {allowed}.")
    return normalized


def validate_time_hhmm(raw_time: str) -> str:
    """Validate a 24-hour HH:MM time string."""
    if not isinstance(raw_time, str):
        raise ValidationError("Preferred start time must be in HH:MM format.")
    cleaned = raw_time.strip()
    if not TIME_24H_RE.match(cleaned):
        raise ValidationError("Preferred start time must be a valid 24-hour HH:MM time.")
    return cleaned


@dataclass(slots=True)
class Subject:
    """Represents a study subject and optional aggregated topic counts."""

    id: int | None
    name: str
    exam_date: str
    difficulty: int
    color: str
    created_at: str = ""
    updated_at: str = ""
    total_topics: int = 0
    completed_topics: int = 0

    def days_until_exam(self, reference_date: date | None = None) -> int:
        """Return signed days remaining until exam_date (negative if passed)."""
        today = reference_date or date.today()
        return (date.fromisoformat(self.exam_date) - today).days

    @property
    def is_exam_passed(self) -> bool:
        """Return True when the examination date is strictly before today."""
        return self.days_until_exam() < 0

    @property
    def completion_percentage(self) -> float | None:
        """Return syllabus completion percentage (0-100) or None when no topics exist."""
        if self.total_topics <= 0:
            return None
        return round((self.completed_topics / self.total_topics) * 100.0, 1)


@dataclass(slots=True)
class Topic:
    """Represents a syllabus topic belonging to a subject."""

    id: int | None
    subject_id: int
    name: str
    is_completed: bool = False
    created_at: str = ""


@dataclass(slots=True)
class PlanEntry:
    """Represents a planned daily study allocation for a subject."""

    id: int | None
    subject_id: int
    date: str
    planned_minutes: int

    def __post_init__(self) -> None:
        self.date = validate_iso_date(self.date, allow_past=True, field_label="Plan date")
        if isinstance(self.planned_minutes, bool) or not isinstance(
            self.planned_minutes, int
        ):
            raise ValidationError("Planned minutes must be a whole number.")
        if self.planned_minutes < 0:
            raise ValidationError("Planned minutes cannot be negative.")


VALID_COMPLETION_TYPES = ("completed", "finished_early")


@dataclass(slots=True)
class StudySession:
    """Represents a completed focus study session for a subject.

    ``actual_seconds`` is the authoritative focused duration when present.
    ``duration_minutes`` is retained for backward compatibility with legacy rows.
    """

    id: int | None
    subject_id: int
    start_time: str
    duration_minutes: int
    end_time: str | None = None
    actual_seconds: int | None = None
    planned_duration_seconds: int | None = None
    completion_type: str = "completed"
    planned_date: str | None = None
    session_uuid: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.start_time, str) or not self.start_time.strip():
            raise ValidationError("Session start time is required.")
        try:
            datetime.fromisoformat(self.start_time.strip())
        except ValueError as exc:
            raise ValidationError(
                "Session start time must be a valid ISO timestamp."
            ) from exc

        if self.end_time is not None:
            if not isinstance(self.end_time, str) or not self.end_time.strip():
                raise ValidationError("Session end time must be a valid ISO timestamp.")
            try:
                datetime.fromisoformat(self.end_time.strip())
            except ValueError as exc:
                raise ValidationError(
                    "Session end time must be a valid ISO timestamp."
                ) from exc

        if isinstance(self.duration_minutes, bool) or not isinstance(
            self.duration_minutes, int
        ):
            raise ValidationError("Session duration must be a whole number.")
        if self.duration_minutes <= 0:
            raise ValidationError("Session duration must be greater than zero.")

        if self.actual_seconds is not None:
            if isinstance(self.actual_seconds, bool) or not isinstance(
                self.actual_seconds, int
            ):
                raise ValidationError("Actual seconds must be a whole number.")
            if self.actual_seconds <= 0:
                raise ValidationError("Actual focused seconds must be greater than zero.")

        if self.planned_duration_seconds is not None:
            if isinstance(self.planned_duration_seconds, bool) or not isinstance(
                self.planned_duration_seconds, int
            ):
                raise ValidationError("Planned duration seconds must be a whole number.")
            if self.planned_duration_seconds <= 0:
                raise ValidationError("Planned duration seconds must be greater than zero.")

        if self.completion_type not in VALID_COMPLETION_TYPES:
            raise ValidationError(
                f"Completion type must be one of: {', '.join(VALID_COMPLETION_TYPES)}."
            )

        if self.planned_date is not None:
            self.planned_date = validate_iso_date(
                self.planned_date,
                allow_past=True,
                field_label="Planned study date",
            )

    @property
    def effective_seconds(self) -> int:
        """Authoritative focused study duration in seconds."""
        if self.actual_seconds is not None:
            return self.actual_seconds
        return self.duration_minutes * 60

    @property
    def effective_minutes(self) -> float:
        """Authoritative focused study duration in minutes."""
        return self.effective_seconds / 60.0


@dataclass(slots=True)
class UserSettings:
    """Persistent user preferences for study availability and Pomodoro intervals."""

    daily_study_minutes: int = 240
    weekly_days_off: list[str] = field(default_factory=list)
    focus_duration: int = 25
    short_break_duration: int = 5
    long_break_duration: int = 15
    long_break_interval: int = 4
    preferred_start_time: str = "18:00"

    def validate(self) -> UserSettings:
        """Validate all settings bounds and return a normalized copy."""
        if isinstance(self.daily_study_minutes, bool) or not isinstance(
            self.daily_study_minutes, int
        ):
            raise ValidationError("Daily study availability must be a whole number of minutes.")
        if not 15 <= self.daily_study_minutes <= 960:
            raise ValidationError(
                "Daily study availability must be between 15 minutes and 16 hours."
            )

        if not isinstance(self.weekly_days_off, list):
            raise ValidationError("Weekly days off must be a list of weekday names.")
        normalized_days: list[str] = []
        seen_days: set[str] = set()
        for day in self.weekly_days_off:
            if not isinstance(day, str) or day not in WEEKDAY_NAMES:
                raise ValidationError(f"Invalid weekday in days off: {day!r}.")
            if day not in seen_days:
                seen_days.add(day)
                normalized_days.append(day)

        for label, val, low, high in (
            ("Focus duration", self.focus_duration, 10, 120),
            ("Short break duration", self.short_break_duration, 1, 30),
            ("Long break duration", self.long_break_duration, 5, 60),
            ("Long break interval", self.long_break_interval, 2, 10),
        ):
            if isinstance(val, bool) or not isinstance(val, int):
                raise ValidationError(f"{label} must be a whole number.")
            if not low <= val <= high:
                raise ValidationError(f"{label} must be between {low} and {high}.")

        normalized_time = validate_time_hhmm(self.preferred_start_time)

        return UserSettings(
            daily_study_minutes=self.daily_study_minutes,
            weekly_days_off=normalized_days,
            focus_duration=self.focus_duration,
            short_break_duration=self.short_break_duration,
            long_break_duration=self.long_break_duration,
            long_break_interval=self.long_break_interval,
            preferred_start_time=normalized_time,
        )

    @property
    def daily_hours_part(self) -> int:
        """Whole-hour component of daily study availability."""
        return self.daily_study_minutes // 60

    @property
    def daily_minutes_part(self) -> int:
        """Minute remainder component (0-59) of daily study availability."""
        return self.daily_study_minutes % 60

    @property
    def daily_study_hours(self) -> float:
        """Daily study availability expressed in decimal hours."""
        return round(self.daily_study_minutes / 60.0, 2)

    @property
    def formatted_daily_availability(self) -> str:
        """Human-readable representation such as '4h 00m' or '3h 30m'."""
        return f"{self.daily_hours_part}h {self.daily_minutes_part:02d}m"


@dataclass(frozen=True, slots=True)
class ScheduleConsistencyStatus:
    """Reports whether the saved schedule matches current allocation and preview inputs."""

    has_plan: bool
    has_future_plan: bool
    is_stale: bool
    preview_changed: bool
    generated_at: str | None = None
    plan_start_date: str | None = None


@dataclass(frozen=True, slots=True)
class TodayStudySummary:
    """Aggregated actual study statistics for today against daily goal."""

    date_iso: str
    total_seconds: int
    total_minutes: float
    session_count: int
    goal_minutes: int
    goal_percentage: float
    capped_progress: float


@dataclass(frozen=True, slots=True)
class SessionRecordView:
    """Study session joined with subject display metadata."""

    session: StudySession
    subject_name: str
    subject_color: str
