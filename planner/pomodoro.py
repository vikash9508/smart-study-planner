"""Pure-Python Pomodoro timer engine independent of Streamlit and SQLite.

All elapsed-time calculations use an injectable monotonic clock so time cannot
jump backward and tests can simulate arbitrary durations deterministically.
Wall-clock timestamps are stored as timezone-aware datetimes for session logging.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import Enum
import math
import time
from typing import Callable
import uuid

from planner.models import UserSettings, ValidationError

MonotonicClock = Callable[[], float]
WallClock = Callable[[], datetime]

MIN_EARLY_LOG_SECONDS = 60


class TimerMode(str, Enum):
    """Supported Pomodoro session modes."""

    FOCUS = "focus"
    SHORT_BREAK = "short_break"
    LONG_BREAK = "long_break"

    @property
    def display_label(self) -> str:
        """Human-readable label for UI rendering."""
        return {
            TimerMode.FOCUS: "Focus Session",
            TimerMode.SHORT_BREAK: "Short Break",
            TimerMode.LONG_BREAK: "Long Break",
        }[self]


class TimerStatus(str, Enum):
    """Lifecycle states for a Pomodoro timer."""

    IDLE = "idle"
    RUNNING = "running"
    PAUSED = "paused"
    COMPLETED = "completed"


@dataclass(frozen=True, slots=True)
class TimerConfig:
    """Immutable snapshot of timer durations and long-break cadence."""

    focus_minutes: int
    short_break_minutes: int
    long_break_minutes: int
    long_break_interval: int

    @classmethod
    def from_settings(cls, settings: UserSettings) -> TimerConfig:
        """Build a validated TimerConfig from a UserSettings instance."""
        validated = settings.validate()
        return cls(
            focus_minutes=validated.focus_duration,
            short_break_minutes=validated.short_break_duration,
            long_break_minutes=validated.long_break_duration,
            long_break_interval=validated.long_break_interval,
        )

    def duration_seconds(self, mode: TimerMode) -> int:
        """Return configured duration in whole seconds for the given mode."""
        minutes = {
            TimerMode.FOCUS: self.focus_minutes,
            TimerMode.SHORT_BREAK: self.short_break_minutes,
            TimerMode.LONG_BREAK: self.long_break_minutes,
        }[mode]
        return minutes * 60


@dataclass(frozen=True, slots=True)
class CompletedSessionPayload:
    """Validated payload produced when a focus session finishes or ends early."""

    session_uuid: str
    subject_id: int
    start_time: datetime
    end_time: datetime
    actual_seconds: int
    planned_duration_seconds: int
    completion_type: str  # "completed" or "finished_early"
    planned_date: str | None = None

    @property
    def duration_minutes(self) -> int:
        """Backward-compatible whole-minute representation (minimum 1)."""
        return max(1, self.actual_seconds // 60)


def _default_wall_clock() -> datetime:
    return datetime.now().astimezone()


def _ensure_aware(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        local_tz = datetime.now().astimezone().tzinfo
        return dt.replace(tzinfo=local_tz)
    return dt


@dataclass
class PomodoroTimer:
    """Stateful Pomodoro engine driven by monotonic elapsed timestamps."""

    config: TimerConfig
    mono_clock: MonotonicClock = field(default=time.monotonic, repr=False)
    wall_clock: WallClock = field(default=_default_wall_clock, repr=False)
    mode: TimerMode = TimerMode.FOCUS
    status: TimerStatus = TimerStatus.IDLE
    subject_id: int | None = None
    planned_seconds: int = field(init=False)
    planned_study_date: str | None = None
    session_uuid: str | None = None
    started_at_mono: float | None = None
    paused_at_mono: float | None = None
    accumulated_run_seconds: float = 0.0
    started_at_wall: datetime | None = None
    completed_at_wall: datetime | None = None
    completed_focus_cycles: int = 0
    pending_log: CompletedSessionPayload | None = None
    last_completion_type: str | None = None

    def __post_init__(self) -> None:
        self.planned_seconds = self.config.duration_seconds(self.mode)

    @classmethod
    def from_settings(
        cls,
        settings: UserSettings,
        *,
        mono_clock: MonotonicClock = time.monotonic,
        wall_clock: WallClock = _default_wall_clock,
    ) -> PomodoroTimer:
        """Create an idle PomodoroTimer initialized from UserSettings."""
        return cls(
            config=TimerConfig.from_settings(settings),
            mono_clock=mono_clock,
            wall_clock=wall_clock,
        )

    @property
    def is_active(self) -> bool:
        """Return True while the timer is running or paused mid-session."""
        return self.status in {TimerStatus.RUNNING, TimerStatus.PAUSED}

    def sync_idle_config(self, settings: UserSettings) -> None:
        """Update durations from settings only when idle so active sessions stay untouched."""
        new_cfg = TimerConfig.from_settings(settings)
        if self.status == TimerStatus.IDLE:
            default_for_mode = self.config.duration_seconds(self.mode)
            uses_default = self.planned_seconds == default_for_mode
            self.config = new_cfg
            if uses_default:
                self.planned_seconds = new_cfg.duration_seconds(self.mode)

    def configure_idle(
        self,
        *,
        mode: TimerMode | None = None,
        subject_id: int | None = None,
        planned_minutes_override: int | None = None,
        planned_study_date: str | None = None,
        new_config: TimerConfig | None = None,
    ) -> None:
        """Configure mode, subject, or block length while idle."""
        if self.is_active:
            raise ValidationError(
                "Cannot change mode or target session while a timer is active."
            )
        if new_config is not None:
            self.config = new_config
        if mode is not None:
            self.mode = mode
        if subject_id is not None:
            self.subject_id = subject_id
        self.planned_study_date = planned_study_date

        if planned_minutes_override is not None:
            if (
                isinstance(planned_minutes_override, bool)
                or not isinstance(planned_minutes_override, int)
                or planned_minutes_override <= 0
            ):
                raise ValidationError("Planned duration override must be positive minutes.")
            self.planned_seconds = planned_minutes_override * 60
        else:
            self.planned_seconds = self.config.duration_seconds(self.mode)

        self.status = TimerStatus.IDLE
        self.started_at_mono = None
        self.paused_at_mono = None
        self.accumulated_run_seconds = 0.0
        self.started_at_wall = None
        self.completed_at_wall = None
        self.session_uuid = None
        self.pending_log = None
        self.last_completion_type = None

    def elapsed_seconds(self, now_mono: float | None = None) -> float:
        """Return clamped monotonic elapsed active seconds (excluding paused intervals)."""
        if self.status == TimerStatus.IDLE:
            return 0.0
        if self.status == TimerStatus.RUNNING and self.started_at_mono is not None:
            mono = self.mono_clock() if now_mono is None else now_mono
            raw = self.accumulated_run_seconds + max(0.0, mono - self.started_at_mono)
        else:
            raw = self.accumulated_run_seconds
        return min(float(self.planned_seconds), max(0.0, raw))

    def remaining_seconds(self, now_mono: float | None = None) -> int:
        """Return integer remaining seconds clamped to [0, planned_seconds]."""
        if self.status == TimerStatus.IDLE:
            return self.planned_seconds
        if self.status == TimerStatus.COMPLETED:
            return 0
        raw_elapsed = (
            self.accumulated_run_seconds
            + max(0.0, (self.mono_clock() if now_mono is None else now_mono) - self.started_at_mono)
            if self.status == TimerStatus.RUNNING and self.started_at_mono is not None
            else self.accumulated_run_seconds
        )
        rem = max(0.0, float(self.planned_seconds) - max(0.0, raw_elapsed))
        return int(math.ceil(rem))

    def formatted_remaining(self, now_mono: float | None = None) -> str:
        """Return remaining time formatted as MM:SS."""
        rem = self.remaining_seconds(now_mono=now_mono)
        mins, secs = divmod(rem, 60)
        return f"{mins:02d}:{secs:02d}"

    def progress_ratio(self, now_mono: float | None = None) -> float:
        """Return remaining ratio in [0.0, 1.0] for circular ring visualization."""
        if self.planned_seconds <= 0:
            return 0.0
        return max(0.0, min(1.0, self.remaining_seconds(now_mono=now_mono) / self.planned_seconds))

    def start(
        self,
        *,
        subject_id: int | None = None,
        planned_minutes_override: int | None = None,
        planned_study_date: str | None = None,
        now_mono: float | None = None,
        now_wall: datetime | None = None,
    ) -> None:
        """Start the timer from IDLE state."""
        if self.status != TimerStatus.IDLE:
            raise ValidationError(
                f"Cannot start timer from '{self.status.value}' state."
            )

        target_subject = subject_id if subject_id is not None else self.subject_id
        if self.mode == TimerMode.FOCUS:
            if (
                target_subject is None
                or isinstance(target_subject, bool)
                or not isinstance(target_subject, int)
                or target_subject <= 0
            ):
                raise ValidationError(
                    "Please select a valid subject before starting a focus session."
                )
            self.subject_id = target_subject
        else:
            if target_subject is not None:
                self.subject_id = target_subject

        if planned_minutes_override is not None:
            if (
                isinstance(planned_minutes_override, bool)
                or not isinstance(planned_minutes_override, int)
                or planned_minutes_override <= 0
            ):
                raise ValidationError("Session duration must be a positive number of minutes.")
            self.planned_seconds = planned_minutes_override * 60

        if planned_study_date is not None:
            self.planned_study_date = planned_study_date

        mono = self.mono_clock() if now_mono is None else now_mono
        wall = _ensure_aware(self.wall_clock() if now_wall is None else now_wall)

        self.status = TimerStatus.RUNNING
        self.started_at_mono = mono
        self.paused_at_mono = None
        self.accumulated_run_seconds = 0.0
        self.started_at_wall = wall
        self.completed_at_wall = None
        self.session_uuid = uuid.uuid4().hex if self.mode == TimerMode.FOCUS else None
        self.pending_log = None
        self.last_completion_type = None

    def pause(
        self,
        *,
        now_mono: float | None = None,
        now_wall: datetime | None = None,
    ) -> None:
        """Pause a running timer while preserving accumulated active seconds."""
        if self.status != TimerStatus.RUNNING or self.started_at_mono is None:
            raise ValidationError("Only a running timer can be paused.")

        mono = self.mono_clock() if now_mono is None else now_mono
        if self.reconcile(now_mono=mono, now_wall=now_wall):
            return

        self.accumulated_run_seconds += max(0.0, mono - self.started_at_mono)
        self.started_at_mono = None
        self.paused_at_mono = mono
        self.status = TimerStatus.PAUSED

    def resume(self, *, now_mono: float | None = None) -> None:
        """Resume a paused timer without counting paused time."""
        if self.status != TimerStatus.PAUSED:
            raise ValidationError("Only a paused timer can be resumed.")

        mono = self.mono_clock() if now_mono is None else now_mono
        self.started_at_mono = mono
        self.paused_at_mono = None
        self.status = TimerStatus.RUNNING

    def reconcile(
        self,
        *,
        now_mono: float | None = None,
        now_wall: datetime | None = None,
    ) -> bool:
        """Reconcile a running timer against current monotonic time.

        Returns True if the timer completed on this call. Late processing clamps
        actual focus time to ``planned_seconds`` and adjusts ``completed_at_wall``
        back by any overshoot beyond completion.
        """
        if self.status != TimerStatus.RUNNING or self.started_at_mono is None:
            return False

        mono = self.mono_clock() if now_mono is None else now_mono
        raw_elapsed = self.accumulated_run_seconds + max(0.0, mono - self.started_at_mono)
        if raw_elapsed < float(self.planned_seconds):
            return False

        wall = _ensure_aware(self.wall_clock() if now_wall is None else now_wall)
        overshoot_seconds = max(0.0, raw_elapsed - float(self.planned_seconds))
        exact_end_wall = wall - timedelta(seconds=overshoot_seconds)
        if self.started_at_wall is not None and exact_end_wall < self.started_at_wall:
            exact_end_wall = self.started_at_wall

        self.accumulated_run_seconds = float(self.planned_seconds)
        self.started_at_mono = None
        self.paused_at_mono = None
        self.completed_at_wall = exact_end_wall
        self.status = TimerStatus.COMPLETED
        self.last_completion_type = "completed"

        if self.mode == TimerMode.FOCUS and self.subject_id is not None:
            self.completed_focus_cycles += 1
            self.pending_log = CompletedSessionPayload(
                session_uuid=self.session_uuid or uuid.uuid4().hex,
                subject_id=self.subject_id,
                start_time=self.started_at_wall or exact_end_wall,
                end_time=exact_end_wall,
                actual_seconds=int(self.planned_seconds),
                planned_duration_seconds=int(self.planned_seconds),
                completion_type="completed",
                planned_date=self.planned_study_date,
            )
        return True

    def finish_early(
        self,
        *,
        now_mono: float | None = None,
        now_wall: datetime | None = None,
    ) -> CompletedSessionPayload | None:
        """Finish an active focus session early.

        If the configured duration has already elapsed, reconciles as full
        completion. Otherwise logs only when ``actual_seconds >= 60``, and
        never advances ``completed_focus_cycles``.
        """
        if self.mode != TimerMode.FOCUS:
            raise ValidationError("Only focus sessions can be finished early.")
        if not self.is_active:
            raise ValidationError("Only an active focus session can be finished early.")

        mono = self.mono_clock() if now_mono is None else now_mono
        wall = _ensure_aware(self.wall_clock() if now_wall is None else now_wall)

        if self.status == TimerStatus.RUNNING and self.reconcile(
            now_mono=mono, now_wall=wall
        ):
            return self.pending_log

        actual_seconds = int(math.floor(self.elapsed_seconds(now_mono=mono)))
        self.started_at_mono = None
        self.paused_at_mono = None

        if actual_seconds < MIN_EARLY_LOG_SECONDS:
            self.reset()
            return None

        self.accumulated_run_seconds = float(actual_seconds)
        self.completed_at_wall = wall
        self.status = TimerStatus.COMPLETED
        self.last_completion_type = "finished_early"

        if self.subject_id is not None:
            self.pending_log = CompletedSessionPayload(
                session_uuid=self.session_uuid or uuid.uuid4().hex,
                subject_id=self.subject_id,
                start_time=self.started_at_wall or wall,
                end_time=wall,
                actual_seconds=actual_seconds,
                planned_duration_seconds=int(self.planned_seconds),
                completion_type="finished_early",
                planned_date=self.planned_study_date,
            )
        return self.pending_log

    def mark_logged(self) -> None:
        """Clear pending session payload after database persistence succeeds."""
        self.pending_log = None

    def next_break_mode(self) -> TimerMode:
        """Return LONG_BREAK every ``long_break_interval`` full cycles, else SHORT_BREAK."""
        if (
            self.completed_focus_cycles > 0
            and self.completed_focus_cycles % self.config.long_break_interval == 0
        ):
            return TimerMode.LONG_BREAK
        return TimerMode.SHORT_BREAK

    def suggested_next_mode(self) -> TimerMode:
        """Suggest the next mode following a focus or break session."""
        if self.mode == TimerMode.FOCUS:
            if self.last_completion_type == "finished_early":
                return TimerMode.SHORT_BREAK
            return self.next_break_mode()
        return TimerMode.FOCUS

    def prepare_next_session(
        self,
        *,
        new_settings: UserSettings | None = None,
        mode: TimerMode | None = None,
        subject_id: int | None = None,
        planned_minutes_override: int | None = None,
        planned_study_date: str | None = None,
    ) -> TimerMode:
        """Transition into IDLE for the next session without auto-starting."""
        if self.is_active:
            raise ValidationError(
                "Stop or reset the active session before preparing the next one."
            )
        next_mode = mode if mode is not None else self.suggested_next_mode()
        next_cfg = (
            TimerConfig.from_settings(new_settings)
            if new_settings is not None
            else self.config
        )
        self.configure_idle(
            mode=next_mode,
            subject_id=subject_id,
            planned_minutes_override=planned_minutes_override,
            planned_study_date=planned_study_date,
            new_config=next_cfg,
        )
        return next_mode

    def skip_break(self, *, new_settings: UserSettings | None = None) -> None:
        """Skip the current break without logging and prepare a FOCUS session."""
        if self.mode not in {TimerMode.SHORT_BREAK, TimerMode.LONG_BREAK}:
            raise ValidationError("Skip Break is only available during break modes.")
        next_cfg = (
            TimerConfig.from_settings(new_settings)
            if new_settings is not None
            else self.config
        )
        self.status = TimerStatus.IDLE
        self.configure_idle(mode=TimerMode.FOCUS, new_config=next_cfg)

    def reset(self, *, new_settings: UserSettings | None = None) -> None:
        """Reset current timer mode to IDLE without logging any study session."""
        next_cfg = (
            TimerConfig.from_settings(new_settings)
            if new_settings is not None
            else self.config
        )
        self.config = next_cfg
        self.status = TimerStatus.IDLE
        self.planned_seconds = self.config.duration_seconds(self.mode)
        self.started_at_mono = None
        self.paused_at_mono = None
        self.accumulated_run_seconds = 0.0
        self.started_at_wall = None
        self.completed_at_wall = None
        self.session_uuid = None
        self.pending_log = None
        self.last_completion_type = None
