from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class PageDef:
    id: str
    label: str
    shortcut: str
    built_in_step: str
    blurb: str


PAGES: tuple[PageDef, ...] = (
    PageDef("search", "Search", "Ctrl+1", "9.1", "Find a song by name or paste a link."),
    PageDef("discover", "Discover", "Ctrl+2", "10.1", "Recommendations, charts and VocaDB lists."),
    PageDef("queue", "Queue", "Ctrl+3", "9.3", "Downloads in progress, waiting and finished."),
    PageDef("library", "Library", "Ctrl+4", "10.4", "Your finished songs, their lyrics and their quality badges."),
    PageDef("settings", "Settings", "Ctrl+5", "9.4", "Folders, lyrics mode, embed format, sync and models."),
)

DEFAULT_PAGE = "search"


def page_ids() -> list[str]:
    return [p.id for p in PAGES]


def page_def(page_id: str) -> PageDef:
    for p in PAGES:
        if p.id == page_id:
            return p
    raise KeyError(page_id)


def valid_page(page_id: object) -> str:
    return page_id if isinstance(page_id, str) and page_id in page_ids() else DEFAULT_PAGE


def neighbour(page_id: str, step: int) -> str:
    ids = page_ids()
    return ids[(ids.index(valid_page(page_id)) + step) % len(ids)]
