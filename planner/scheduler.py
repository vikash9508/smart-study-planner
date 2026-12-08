"""Pure Python deterministic study scheduling engine and Pomodoro block helpers.

This module is intentionally independent of Streamlit and SQLite so that all
allocation math, caps, revision priority, and timeline projections can be
unit-tested directly.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
import math
from typing import Mapping, Sequence

from planner.models import (
    PlanEntry,
    Subject,
    UserSettings,
    ValidationError,
    validate_difficulty,
    validate_iso_date,
)

MAX_PLANNING_HORIZON_DAYS = 365
SUBJECT_ALLOCATION_CAP_RATIO = 0.60
REVISION_PRIORITY_MULTIPLIER = 1.5


@dataclass(frozen=True, slots=True)
class ScheduleResult:
    """Structured output returned by ``generate_schedule``."""

    entries: list[PlanEntry]
    start_date: str
    end_date: str | None
    revision_keys: frozenset[tuple[int, str]]
    capped_keys: frozenset[tuple[int, str]]
    message: str | None = None


@dataclass(frozen=True, slots=True)
class FocusBlockBreakdown:
    """Breakdown of allocated study minutes into full and partial Pomodoro blocks."""

    subject_id: int
    allocated_minutes: int
    focus_duration: int
    full_blocks: int
    partial_block_minutes: int

    @property
    def total_blocks(self) -> int:
        """Total focus blocks including an optional partial remainder block."""
        return self.full_blocks + (1 if self.partial_block_minutes > 0 else 0)


@dataclass(frozen=True, slots=True)
class TimelineSlot:
    """A single focus or break block in a daily chronological study timeline."""

    slot_type: str  # "focus" or "break"
    label: str
    subject_id: int | None
    start_time: str
    end_time: str
    duration_minutes: int
    is_partial: bool = False
    crosses_midnight: bool = False


@dataclass(frozen=True, slots=True)
class DailyTimelinePreview:
    """Chronological timeline projection distinguishing focus and break minutes."""

    slots: list[TimelineSlot]
    total_focus_minutes: int
    total_break_minutes: int
    total_elapsed_minutes: int
    total_focus_blocks: int
    crosses_midnight: bool
    end_time_label: str
    warning_message: str | None = None


def _parse_start_day(start_date: date | str | None) -> date:
    if start_date is None:
        return date.today()
    iso = validate_iso_date(
        start_date,
        allow_past=True,
        field_label="Schedule start date",
    )
    return date.fromisoformat(iso)


def _validate_subjects_for_scheduling(
    subjects: Sequence[Subject],
) -> list[tuple[Subject, date]]:
    validated: list[tuple[Subject, date]] = []
    for subj in subjects:
        if subj.id is None or isinstance(subj.id, bool) or not isinstance(subj.id, int):
            raise ValidationError(
                f"Subject '{subj.name}' must have a valid integer ID before scheduling."
            )
        validate_difficulty(subj.difficulty)
        exam_iso = validate_iso_date(
            subj.exam_date,
            allow_past=True,
            field_label="Examination date",
        )
        validated.append((subj, date.fromisoformat(exam_iso)))
    return validated


def allocate_day_minutes(
    eligible: Sequence[tuple[Subject, date]],
    current_day: date,
    daily_budget: int,
    *,
    subject_cap_ratio: float = SUBJECT_ALLOCATION_CAP_RATIO,
    revision_multiplier: float = REVISION_PRIORITY_MULTIPLIER,
    priority_multipliers: Mapping[int, float] | None = None,
) -> tuple[dict[int, int], set[int], set[int]]:
    """Allocate ``daily_budget`` integer minutes deterministically across ``eligible``.

    Returns ``(allocations_by_subject_id, revision_subject_ids, capped_subject_ids)``.
    """
    if not eligible or daily_budget <= 0:
        return {}, set(), set()

    # Single eligible subject receives the complete daily budget (no cap applied).
    if len(eligible) == 1:
        subj, exam_dt = eligible[0]
        assert subj.id is not None
        days_rem = max((exam_dt - current_day).days, 1)
        rev_ids = {subj.id} if days_rem == 1 else set()
        return {subj.id: daily_budget}, rev_ids, set()

    weights: dict[int, float] = {}
    exam_dates: dict[int, date] = {}
    revision_ids: set[int] = set()

    for subj, exam_dt in eligible:
        assert subj.id is not None
        days_remaining = max((exam_dt - current_day).days, 1)
        urgency = 1.0 / days_remaining
        is_revision = days_remaining == 1
        if is_revision:
            revision_ids.add(subj.id)
        rev_mult = revision_multiplier if is_revision else 1.0
        extra_mult = float(priority_multipliers.get(subj.id, 1.0)) if priority_multipliers else 1.0
        weights[subj.id] = float(subj.difficulty) * urgency * rev_mult * extra_mult
        exam_dates[subj.id] = exam_dt

    # Iterative water-filling to apply soft cap when multiple subjects are eligible.
    cap_float = float(daily_budget) * subject_cap_ratio
    cap_int = int(math.floor(cap_float + 1e-12))
    cap_feasible = len(eligible) * cap_int >= daily_budget and cap_int > 0

    target_float: dict[int, float] = {}
    capped_ids: set[int] = set()

    if cap_feasible:
        uncapped_ids = [subj.id for subj, _ in eligible if subj.id is not None]
        remaining_budget = float(daily_budget)

        for _ in range(len(eligible)):
            if not uncapped_ids:
                break
            total_w = sum(weights[sid] for sid in uncapped_ids)
            if total_w <= 0:
                equal_share = remaining_budget / len(uncapped_ids)
                provisional = {sid: equal_share for sid in uncapped_ids}
            else:
                provisional = {
                    sid: remaining_budget * (weights[sid] / total_w)
                    for sid in uncapped_ids
                }

            over_cap = [
                sid for sid in uncapped_ids if provisional[sid] > cap_float + 1e-9
            ]
            if not over_cap or len(over_cap) == len(uncapped_ids):
                for sid, share in provisional.items():
                    target_float[sid] = share
                break

            for sid in over_cap:
                target_float[sid] = cap_float
                capped_ids.add(sid)
                remaining_budget -= cap_float
            uncapped_ids = [sid for sid in uncapped_ids if sid not in capped_ids]
    else:
        total_w = sum(weights.values())
        for sid, w in weights.items():
            target_float[sid] = float(daily_budget) * (w / total_w)

    # Largest-remainder (Hamilton) integer rounding with stable tie-breaking.
    floored: dict[int, int] = {}
    remainders: dict[int, float] = {}
    for sid, val in target_float.items():
        base = max(0, int(math.floor(val + 1e-12)))
        if cap_feasible and base > cap_int:
            base = cap_int
        floored[sid] = base
        remainders[sid] = max(0.0, val - base)

    leftover = daily_budget - sum(floored.values())
    if leftover > 0:
        # Prefer subjects still below cap_int when cap is feasible.
        candidates = list(target_float.keys())
        candidates.sort(
            key=lambda sid: (
                0 if (not cap_feasible or floored[sid] < cap_int) else 1,
                -round(remainders[sid], 12),
                exam_dates[sid],
                sid,
            )
        )
        idx = 0
        while leftover > 0 and candidates:
            sid = candidates[idx % len(candidates)]
            if cap_feasible and floored[sid] >= cap_int:
                # Only exceed cap_int if every single candidate is already at cap_int
                if any(floored[c] < cap_int for c in candidates):
                    idx += 1
                    continue
            floored[sid] += 1
            leftover -= 1
            idx += 1

    # Exclude zero-minute entries.
    final_alloc = {sid: mins for sid, mins in floored.items() if mins > 0}
    return final_alloc, revision_ids & final_alloc.keys(), capped_ids & final_alloc.keys()


def generate_schedule(
    subjects: Sequence[Subject],
    settings: UserSettings,
    start_date: date | str | None = None,
    *,
    subject_cap_ratio: float = SUBJECT_ALLOCATION_CAP_RATIO,
    revision_multiplier: float = REVISION_PRIORITY_MULTIPLIER,
    max_horizon_days: int = MAX_PLANNING_HORIZON_DAYS,
) -> ScheduleResult:
    """Generate a deterministic day-by-day study schedule through the day before the last exam."""
    validated_settings = settings.validate()
    if not 0.0 < subject_cap_ratio <= 1.0:
        raise ValidationError("Subject allocation cap ratio must be between 0 and 1.")
    if revision_multiplier < 1.0:
        raise ValidationError("Revision priority multiplier must be at least 1.0.")
    if max_horizon_days <= 0:
        raise ValidationError("Maximum planning horizon must be a positive number of days.")

    start_day = _parse_start_day(start_date)
    start_iso = start_day.isoformat()

    if not subjects:
        return ScheduleResult(
            entries=[],
            start_date=start_iso,
            end_date=None,
            revision_keys=frozenset(),
            capped_keys=frozenset(),
            message=(
                "No subjects found. Add subjects with upcoming examination dates "
                "before generating a study plan."
            ),
        )

    validated_subjects = _validate_subjects_for_scheduling(subjects)

    days_off_set = set(validated_settings.weekly_days_off)
    if len(days_off_set) >= 7:
        return ScheduleResult(
            entries=[],
            start_date=start_iso,
            end_date=None,
            revision_keys=frozenset(),
            capped_keys=frozenset(),
            message=(
                "All seven weekdays are marked as days off. Remove at least one "
                "rest day in Settings to generate a study plan."
            ),
        )

    eligible_subjects = [
        (subj, exam_dt) for subj, exam_dt in validated_subjects if exam_dt > start_day
    ]
    if not eligible_subjects:
        has_exam_on_start = any(exam_dt == start_day for _, exam_dt in validated_subjects)
        msg = (
            "Your upcoming examination(s) occur on the selected start date, so no "
            "pre-examination study days remain from this start date."
            if has_exam_on_start
            else "All recorded examinations have already passed. Add a new subject or "
            "update an examination date to generate a study plan."
        )
        return ScheduleResult(
            entries=[],
            start_date=start_iso,
            end_date=None,
            revision_keys=frozenset(),
            capped_keys=frozenset(),
            message=msg,
        )

    last_exam_day = max(exam_dt for _, exam_dt in eligible_subjects)
    final_study_day = last_exam_day - timedelta(days=1)
    horizon_days = (final_study_day - start_day).days + 1
    if horizon_days > max_horizon_days:
        raise ValidationError(
            f"Planning horizon ({horizon_days} days) exceeds the maximum allowed "
            f"{max_horizon_days} days. Choose a later start date or adjust distant exam dates."
        )

    entries: list[PlanEntry] = []
    revision_keys: set[tuple[int, str]] = set()
    capped_keys: set[tuple[int, str]] = set()

    current_day = start_day
    while current_day <= final_study_day:
        weekday_name = current_day.strftime("%A")
        if weekday_name not in days_off_set:
            day_eligible = [
                (subj, exam_dt)
                for subj, exam_dt in eligible_subjects
                if exam_dt > current_day
            ]
            if day_eligible:
                allocations, day_rev_ids, day_cap_ids = allocate_day_minutes(
                    day_eligible,
                    current_day,
                    validated_settings.daily_study_minutes,
                    subject_cap_ratio=subject_cap_ratio,
                    revision_multiplier=revision_multiplier,
                )
                day_iso = current_day.isoformat()
                # Emit entries in deterministic descending minute, ascending subject_id order
                ordered_ids = sorted(
                    allocations.keys(),
                    key=lambda sid: (-allocations[sid], sid),
                )
                for sid in ordered_ids:
                    entries.append(
                        PlanEntry(
                            id=None,
                            subject_id=sid,
                            date=day_iso,
                            planned_minutes=allocations[sid],
                        )
                    )
                    if sid in day_rev_ids:
                        revision_keys.add((sid, day_iso))
                    if sid in day_cap_ids:
                        capped_keys.add((sid, day_iso))

        current_day += timedelta(days=1)

    if not entries:
        return ScheduleResult(
            entries=[],
            start_date=start_iso,
            end_date=final_study_day.isoformat(),
            revision_keys=frozenset(),
            capped_keys=frozenset(),
            message=(
                "No eligible study days remain between the start date and your "
                "examination(s) after excluding your selected weekly days off."
            ),
        )

    return ScheduleResult(
        entries=entries,
        start_date=start_iso,
        end_date=final_study_day.isoformat(),
        revision_keys=frozenset(revision_keys),
        capped_keys=frozenset(capped_keys),
        message=None,
    )


def convert_minutes_to_focus_blocks(
    allocated_minutes: int,
    focus_duration: int,
    *,
    subject_id: int = 0,
) -> FocusBlockBreakdown:
    """Convert allocated focus minutes into full and optional partial Pomodoro blocks."""
    if isinstance(allocated_minutes, bool) or not isinstance(allocated_minutes, int):
        raise ValidationError("Allocated minutes must be a whole number.")
    if allocated_minutes < 0:
        raise ValidationError("Allocated minutes cannot be negative.")
    if isinstance(focus_duration, bool) or not isinstance(focus_duration, int):
        raise ValidationError("Focus duration must be a whole number.")
    if focus_duration <= 0:
        raise ValidationError("Focus duration must be greater than zero.")

    full_blocks, partial_minutes = divmod(allocated_minutes, focus_duration)
    return FocusBlockBreakdown(
        subject_id=subject_id,
        allocated_minutes=allocated_minutes,
        focus_duration=focus_duration,
        full_blocks=full_blocks,
        partial_block_minutes=partial_minutes,
    )


def _format_clock_minutes(total_minutes: int) -> str:
    """Format minutes since 00:00 as HH:MM (wrapping at 24h)."""
    wrapped = total_minutes % 1440
    return f"{wrapped // 60:02d}:{wrapped % 60:02d}"


def build_daily_timeline(
    entries: Sequence[PlanEntry],
    settings: UserSettings,
) -> DailyTimelinePreview:
    """Build a chronological timeline separating focused study minutes from break minutes."""
    validated_settings = settings.validate()
    if not entries:
        return DailyTimelinePreview(
            slots=[],
            total_focus_minutes=0,
            total_break_minutes=0,
            total_elapsed_minutes=0,
            total_focus_blocks=0,
            crosses_midnight=False,
            end_time_label=validated_settings.preferred_start_time,
            warning_message=None,
        )

    start_h, start_m = (
        int(part) for part in validated_settings.preferred_start_time.split(":")
    )
    cursor_minute = start_h * 60 + start_m

    # Flatten each entry into its ordered focus block durations (full blocks then partial).
    focus_queue: list[tuple[int, int, bool]] = []
    for entry in entries:
        if entry.planned_minutes <= 0:
            continue
        breakdown = convert_minutes_to_focus_blocks(
            entry.planned_minutes,
            validated_settings.focus_duration,
            subject_id=entry.subject_id,
        )
        for _ in range(breakdown.full_blocks):
            focus_queue.append((entry.subject_id, validated_settings.focus_duration, False))
        if breakdown.partial_block_minutes > 0:
            focus_queue.append((entry.subject_id, breakdown.partial_block_minutes, True))

    slots: list[TimelineSlot] = []
    total_focus_minutes = 0
    total_break_minutes = 0
    crosses_midnight = False
    completed_focus_blocks = 0

    for idx, (subject_id, duration, is_partial) in enumerate(focus_queue):
        end_minute = cursor_minute + duration
        slot_crosses = end_minute > 1440
        if slot_crosses:
            crosses_midnight = True

        slots.append(
            TimelineSlot(
                slot_type="focus",
                label="Partial Focus Block" if is_partial else "Focus Block",
                subject_id=subject_id,
                start_time=_format_clock_minutes(cursor_minute),
                end_time=_format_clock_minutes(end_minute),
                duration_minutes=duration,
                is_partial=is_partial,
                crosses_midnight=slot_crosses,
            )
        )
        cursor_minute = end_minute
        total_focus_minutes += duration
        completed_focus_blocks += 1

        # Insert break between focus blocks (not after the final block of the day).
        if idx < len(focus_queue) - 1:
            is_long_break = (
                completed_focus_blocks % validated_settings.long_break_interval == 0
            )
            break_duration = (
                validated_settings.long_break_duration
                if is_long_break
                else validated_settings.short_break_duration
            )
            break_end = cursor_minute + break_duration
            break_crosses = break_end > 1440
            if break_crosses:
                crosses_midnight = True

            slots.append(
                TimelineSlot(
                    slot_type="break",
                    label="Long Break" if is_long_break else "Short Break",
                    subject_id=None,
                    start_time=_format_clock_minutes(cursor_minute),
                    end_time=_format_clock_minutes(break_end),
                    duration_minutes=break_duration,
                    is_partial=False,
                    crosses_midnight=break_crosses,
                )
            )
            cursor_minute = break_end
            total_break_minutes += break_duration

    total_elapsed = total_focus_minutes + total_break_minutes
    end_label = _format_clock_minutes(cursor_minute)
    warning_msg = None
    if crosses_midnight:
        extra_days = (cursor_minute - 1) // 1440
        end_label = f"{end_label} (+{extra_days}d)"
        warning_msg = (
            f"Estimated study timeline crosses midnight (finishes at {end_label}). "
            "Consider choosing an earlier start time or reducing daily study minutes."
        )

    return DailyTimelinePreview(
        slots=slots,
        total_focus_minutes=total_focus_minutes,
        total_break_minutes=total_break_minutes,
        total_elapsed_minutes=total_elapsed,
        total_focus_blocks=completed_focus_blocks,
        crosses_midnight=crosses_midnight,
        end_time_label=end_label,
        warning_message=warning_msg,
    )
