# Smart Study Planner

**Plan smarter. Study better. Achieve more.**

Smart Study Planner is a local-first study productivity application built with Python, Streamlit, SQLite, Plotly, and iCalendar. It automatically allocates daily study blocks based on subject difficulty and examination urgency, tracks live Pomodoro focus sessions, visualizes consistency and adherence analytics, adapts future plans to study deficits, and exports schedules and records to `.ics` and CSV.

---

## Features

- **Intelligent Weighted Study Scheduling:** Distributes daily study capacity using subject difficulty, inverse exam urgency, a 60% single-subject cap (relaxed when only one subject is eligible), `1.5x` exam-eve revision priority, weekly rest days, and deterministic largest-remainder integer rounding.
- **Subject & Syllabus Management:** Full CRUD library for subjects, exam dates, difficulty ratings (`1`–`5`), color tags, searchable/sortable filters, and topic completion checklists.
- **Configurable Study Availability:** Persistent daily hours/minutes, weekly days off, daily preferred start time, and customizable Pomodoro durations.
- **Pomodoro Focus Timer:** Monotonic-timestamp countdown (`Focus`, `Short Break`, `Long Break`) with live `st.fragment` updates, Pause/Resume, Finish Early & Reset confirmations, and Schedule-to-Focus-Zone preset launching.
- **Automatic Study Session Logging:** Idempotent UUID-backed SQLite persistence recording actual focused seconds, completion status (`completed` vs. `finished_early`), and retry-safe persistence.
- **Advanced Progress Analytics:** Period vs. lifetime KPIs (`Today`, `Last 7 days`, `Last 30 days`, `This month`, `All time`, `Custom`), planned-vs-actual & trend Plotly charts, subject distribution donuts, live syllabus snapshot, deterministic insights, and paginated Session History.
- **Study Consistency Heatmaps:** 12-, 26-, or 52-week Monday–Sunday heatmap distinguishing future dates, 0-minute days, rest days, and focus intensity buckets.
- **Adaptive Session-Aware Replanning:** Evaluates completed 7-day planned-vs-actual study deficits (`1.0x`–`2.0x` priority boost) with non-destructive preview diffs, stale-preview fingerprint verification, and same-day active-timer guards.
- **Calendar & CSV Exports:** In-memory UTC `.ics` export (`subject_blocks` or `individual_focus_blocks`, optional break events, midnight warnings) and UTF-8 BOM CSV exports with formula-injection neutralization.
- **Light & Dark Themes:** Synchronized native `[theme.light]` and `[theme.dark]` palettes across Streamlit widgets, custom cards, transparent Plotly charts, and SVG timer rings.
- **Responsive & Accessible Design:** Mobile-friendly stacking (`360px`–`1440px+`), keyboard `:focus-visible` outlines, vector empty-state icons, explicit text labels alongside color badges, and `prefers-reduced-motion` support.

---

## Screenshots

*All screenshots below were captured against an isolated temporary demonstration SQLite database containing sample coursework and synthetic session records.*

| Light Dashboard (Desktop) | Dark Dashboard (Desktop) |
| :---: | :---: |
| ![Dashboard Light](docs/screenshots/dashboard-light.png) | ![Dashboard Dark](docs/screenshots/dashboard-dark.png) |

| Subjects & Syllabus | Smart Schedule & Timeline |
| :---: | :---: |
| ![Subjects Light](docs/screenshots/subjects-light.png) | ![Schedule Light](docs/screenshots/schedule-light.png) |

| Focus Zone Pomodoro | Progress Analytics |
| :---: | :---: |
| ![Focus Zone Light](docs/screenshots/focus-zone-light.png) | ![Progress Light](docs/screenshots/progress-light.png) |

| Mobile Focus Zone (`390px`) |
| :---: |
| ![Mobile Focus Zone](docs/screenshots/mobile-focus-zone.png) |

---

## Technology Stack

- **Runtime:** Python `3.11+` *(verified locally on Python `3.14.7`)*
- **UI Framework:** Streamlit (`1.68.0` verified; `st.navigation`, `st.Page`, `st.fragment`, native `[theme.light]` / `[theme.dark]`, custom CSS)
- **Database:** SQLite (`sqlite3`, Python standard library)
- **Data Processing:** Pandas
- **Charts & Visuals:** Plotly & inline SVG Pomodoro ring / vector icons
- **Calendar Export:** `icalendar` (`VCALENDAR` / UTC `VEVENT`)
- **Testing:** `pytest` & `streamlit.testing.v1.AppTest`

---

## Architecture

```mermaid
flowchart LR
    UI["Streamlit Multipage UI (app.py, pages/)"] --> Comp["Reusable Components (components/)"]
    UI --> State["Timer State Bridge (components/timer_state.py)"]
    UI --> DB["SQLite Layer (planner/database.py)"]
    UI --> Sched["Scheduler (planner/scheduler.py)"]
    UI --> Replan["Adaptive Replanner (planner/replanner.py)"]
    UI --> Prog["Analytics Engine (planner/progress.py)"]
    UI --> Exp["ICS & CSV Exporter (planner/exporter.py)"]
    State --> Pomo["Pomodoro Engine (planner/pomodoro.py)"]
    State --> DB
    Replan --> Sched
    DB --> SQLite[("data/planner.db")]
```

- **Streamlit Interface & Components (`app.py`, `pages/`, `components/`):** Six-page workspace (`Dashboard`, `Subjects`, `Schedule`, `Focus Zone`, `Progress`, `Settings`), centralized CSS tokens, theme-aware Plotly/SVG renderers, and active-timer session reconciliation.
- **Pure-Python Domain Engines (`planner/`):** Zero Streamlit coupling inside `models.py`, `scheduler.py`, `replanner.py`, `pomodoro.py`, `progress.py`, and `exporter.py`, allowing fast unit verification independent of UI state.
- **SQLite Persistence (`planner/database.py`):** Per-operation connections with `PRAGMA foreign_keys = ON`, parameterized queries, transactional rollbacks, and idempotent schema migrations.

---

## Scheduling Algorithm

1. **Eligibility & Horizon:** Active study days run from `start_date` through one day before the latest upcoming exam (`max_horizon_days = 365`). Weekly days off and examination days receive `0` minutes for that exam.
2. **Base Difficulty & Urgency Weight:** For each eligible subject on day $d$:
   $$\text{days\_remaining} = \max((\text{exam\_date} - d).\text{days}, 1), \quad \text{weight} = \text{difficulty} \times \frac{1}{\text{days\_remaining}}$$
3. **Revision Priority (`1.5x`):** When `days_remaining == 1`, a subject's effective weight receives a `1.5x` revision multiplier.
4. **60% Subject Allocation Cap:** When 2 or more subjects are eligible on the same day and `len(eligible) * floor(budget * 0.60) >= budget`, no single subject receives more than 60% of that day's budget; surplus weight redistributes iteratively across uncapped subjects. Single-subject days receive 100% of the daily budget.
5. **Largest-Remainder Rounding:** Continuous allocations are floored and leftover integer minutes are assigned using Hamilton largest-remainder rounding with deterministic tie-breaking `(earliest exam_date, subject_id)`.
6. **Adaptive Deficit Weighting (`planner/replanner.py`):** Evaluates completed days in `[today - 7d, today - 1d]` without altering historical records:
   $$\text{missed} = \max(0, \text{planned} - \text{actual}), \quad \text{deficit\_ratio} = \min\left(1.0, \frac{\text{missed}}{\text{planned}}\right), \quad \text{multiplier} = 1 + \text{deficit\_ratio}$$
   Replanning defaults to starting tomorrow (`today + 1d`); when starting today, already logged focus minutes reduce today's remaining allocatable budget.

---

## Database Schema

Stored locally in `data/planner.db` (configurable via `SSP_DB_PATH` for isolated testing):

- **`subjects`:** `id` (PK), `name` (case-insensitive unique index), `exam_date`, `difficulty` (`1`–`5`), `color`, `created_at`, `updated_at`.
- **`topics`:** `id` (PK), `subject_id` (`FK -> subjects.id ON DELETE CASCADE`), `name` (unique per subject), `is_completed`, `created_at`.
- **`plan`:** `id` (PK), `subject_id` (`FK -> subjects.id ON DELETE CASCADE`), `date`, `planned_minutes`, `UNIQUE(subject_id, date)`.
- **`sessions`:** `id` (PK), `subject_id` (`FK -> subjects.id ON DELETE CASCADE`), `start_time`, `duration_minutes`, `end_time`, `actual_seconds`, `planned_duration_seconds`, `completion_type`, `planned_date`, `session_uuid` (unique index for idempotent saves).
- **`settings`:** `key` (PK), `value` JSON/text pairs storing `UserSettings` preferences and schedule consistency fingerprints.

---

## Installation

Replace the repository URL placeholder once your remote repository is created.

### Windows (PowerShell)

```powershell
git clone https://github.com/<your-username>/smart-study-planner.git
cd smart-study-planner

python -m venv .venv
.\.venv\Scripts\Activate.ps1

pip install -r requirements.txt
# Optional for running tests:
pip install -r requirements-dev.txt

streamlit run app.py
```

### macOS / Linux

```bash
git clone https://github.com/<your-username>/smart-study-planner.git
cd smart-study-planner

python3 -m venv .venv
source .venv/bin/activate

pip install -r requirements.txt
# Optional for running tests:
pip install -r requirements-dev.txt

streamlit run app.py
```

---

## Usage

1. **Add subjects & exam dates** in **Subjects**.
2. **Add syllabus topics** and check items off as you study.
3. **Configure study availability, Pomodoro durations, and start time** in **Settings** *(use Streamlit's `⋮` menu -> **Theme** -> **Light / Dark / System** to change appearance)*.
4. **Generate a weighted study plan** in **Schedule**.
5. **Launch a Pomodoro block** from **Schedule** or **Focus Zone** and complete or finish sessions cleanly.
6. **Review adherence, heatmaps, and history** on **Dashboard** and **Progress**.
7. **Preview and apply Adaptive Replan** on **Schedule** whenever missed study days accumulate.
8. **Export** `.ics` calendar events and UTF-8 CSV reports from **Schedule**, **Progress**, or **Settings -> Data Export**.

---

## Known Limitations

- **Single-User Local Storage:** Uses one local SQLite file (`data/planner.db`) with no authentication, user accounts, or multi-user data isolation.
- **Browser-Session Pomodoro Execution:** Countdown progression and auto-completion require an active open browser session; closing the browser or restarting the server does not execute background timers.
- **Midnight Split Approximation:** Sessions crossing local midnight split `actual_seconds` proportionally across `[start_time, end_time]` local calendar spans; paused intervals crossing midnight are approximated proportionally because per-pause timestamps are not stored.
- **Historical Goal Evaluation:** Past goal success rates evaluate historical sessions against your current `UserSettings` daily target and weekly rest days.
- **Live Theme Switch Reload Behavior:** Switching Light/Dark in Streamlit's `⋮` menu re-themes native Streamlit chrome immediately, whereas server-derived custom card/Plotly theme tokens (`st.context.theme.type`) synchronize cleanly on page reload.
- **One-Way Calendar Export:** Exports standard UTC `.ics` files (`VEVENT`); two-way OAuth calendar sync and automatic `.ics` reimport conflict resolution are not implemented.
- **Public Cloud Ephemeral Filesystems:** Deploying as-is to ephemeral hosting without external persistent storage can lose `data/planner.db` on container restarts and would share one database across all visitors.

---

## Testing

```powershell
# Run full automated test suite (pure Python, SQLite, and Streamlit AppTest UI workflows)
.\.venv\Scripts\python.exe -m pytest -v

# Syntax / bytecode check
.\.venv\Scripts\python.exe -m compileall -q app.py planner components pages tests

# Verify runtime dependencies cleanly
.\.venv\Scripts\python.exe -m pip check
```

The automated test suite comprises **118 passing tests** across pure-Python engines, SQLite CRUD/migrations/transactions, iCalendar/CSV validation, accessibility/XSS checks, and Streamlit `AppTest` navigation/UI workflows (all using isolated temporary SQLite files via `SSP_DB_PATH`).

---

## Deployment Prerequisites

- **Local Desktop App:** Ready to use via `streamlit run app.py` with durable local persistence in `data/planner.db`.
- **Public Cloud Demonstration:** Requires Python `3.11+` (`requirements.txt` contains runtime-only dependencies, entry point `app.py`). Suitable only for non-sensitive demonstration unless persistent mounted storage and user isolation are added.
- **Multi-User Production:** Not currently multi-user ready — requires authentication, user-scoped storage (e.g., managed PostgreSQL), and persistent volumes before hosting private user data publicly.
