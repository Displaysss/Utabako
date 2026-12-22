from __future__ import annotations


def tray_message(before, after) -> str | None:
    if before is None:
        return None
    failed = after.failed - before.failed
    finished = not before.idle and after.idle
    if failed > 0:
        text = "A song failed." if failed == 1 else f"{failed} songs failed."
        return f"Queue finished. {text}" if finished else text
    return "Queue finished." if finished else None
