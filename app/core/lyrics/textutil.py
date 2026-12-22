from __future__ import annotations

import re
import unicodedata


def search_title(title: str) -> str:
    m = re.match(r'^["“](.+?)["”]', title)
    if m:
        title = m.group(1)
    title = re.sub(r"\s*[\(\[][^)\]]*(feat|ft|w/|remix|remaster|ver|live)[^)\]]*[\)\]]", "", title, flags=re.I)
    title = re.sub(r"[-–]\s*[^-–]*Live\s*[-–]?", "", title, flags=re.I)
    title = re.sub(r"[「」]", "", title)
    return re.sub(r"\s+(ft\.|feat\.).*$", "", title, flags=re.I).strip()


def noaccent(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", text) if unicodedata.category(c) != "Mn")
