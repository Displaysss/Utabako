from __future__ import annotations

from app.gui.context import AppContext
from app.gui.nav import page_def
from app.gui.pages.base import Page, PlaceholderPage


def build_page(page_id: str, ctx: AppContext) -> Page:
    if page_id == "queue":
        from app.gui.pages.queue import QueuePage

        return QueuePage(ctx)
    if page_id == "discover":
        from app.gui.pages.discover import DiscoverPage

        return DiscoverPage(ctx)
    if page_id == "search":
        from app.gui.pages.search import SearchPage

        return SearchPage(ctx)
    if page_id == "settings":
        from app.gui.pages.settings import SettingsPage

        return SettingsPage(ctx)
    if page_id == "library":
        from app.gui.pages.library import LibraryPage

        return LibraryPage(ctx)
    return PlaceholderPage(page_def(page_id), ctx)
