from __future__ import annotations

from app.core.models import JobState
from app.core.service import JobRow, QueueStatus

_STATE_LABELS = {
    JobState.QUEUED: "Waiting",
    JobState.DOWNLOADING: "Downloading",
    JobState.TAGGING: "Tags",
    JobState.LYRICS: "Lyrics",
    JobState.SYNCING: "Syncing",
    JobState.EMBEDDING: "Writing file",
    JobState.DONE: "Done",
    JobState.FAILED: "Failed",
    JobState.CANCELLED: "Cancelled",
}


def state_label(state: str, waiting_retry: bool = False) -> str:
    try:
        st = JobState(state)
    except ValueError:
        return state.capitalize()
    if st == JobState.QUEUED and waiting_retry:
        return "Retrying soon"
    return _STATE_LABELS[st]


def format_speed(bytes_per_second: float | None) -> str:
    if not bytes_per_second or bytes_per_second <= 0:
        return ""
    value = float(bytes_per_second)
    for unit in ("B/s", "KB/s", "MB/s", "GB/s"):
        if value < 1024 or unit == "GB/s":
            return f"{value:.0f} {unit}" if unit == "B/s" else f"{value:.1f} {unit}"
        value /= 1024
    return ""


def format_eta(seconds: float | None) -> str:
    if seconds is None or seconds < 0:
        return ""
    s = int(round(seconds))
    m, s = divmod(s, 60)
    h, m = divmod(m, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def progress_text(row: JobRow) -> str:
    st = JobState(row.state)
    if st == JobState.DONE:
        note = "needs review" if row.needs_review else (f"{len(row.warnings)} warning(s)" if row.warnings else "")
        return note
    if st == JobState.FAILED or st == JobState.CANCELLED:
        return row.error if st == JobState.FAILED else ""
    if st == JobState.QUEUED:
        return row.message if row.waiting_retry and row.message else (row.error if row.waiting_retry else "")
    parts = []
    if row.percent:
        parts.append(f"{row.percent:.0f}%")
    elif row.message:
        parts.append(row.message)
    elif row.stage:
        parts.append(row.stage)
    speed = format_speed(row.speed)
    if speed:
        parts.append(speed)
    eta = format_eta(row.eta)
    if eta:
        parts.append(f"ETA {eta}")
    return "  ·  ".join(parts)


def bar_percent(row: JobRow) -> float | None:
    st = JobState(row.state)
    if st in (JobState.QUEUED, JobState.DONE, JobState.FAILED, JobState.CANCELLED):
        return None
    if st == JobState.DOWNLOADING:
        return 100.0 if row.stage == "converting" else (row.percent or 0.0)
    if st == JobState.SYNCING:
        return row.percent or 0.0
    return 100.0


def status_line(status: QueueStatus) -> str:
    text = status.summary()
    if status.failed:
        text += f"  ·  {status.failed} failed"
    if not status.owner:
        text += "  ·  queue is run by another Utabako"
    return text
