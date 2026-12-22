from __future__ import annotations

import re
from pathlib import Path
from typing import Mapping

from app.gui.theme.tokens import Theme

TEMPLATE_PATH = Path(__file__).with_name("template.qss")

_PLACEHOLDER = re.compile(r"\{\{\s*([a-z][a-z0-9_]*)\s*\}\}")


class ThemeError(ValueError):
    pass


def placeholders(template: str) -> set[str]:
    return set(_PLACEHOLDER.findall(template))


def render(template: str, variables: Mapping[str, str]) -> str:
    missing = sorted(placeholders(template) - set(variables))
    if missing:
        raise ThemeError("the template needs values that were not given: " + ", ".join(missing))
    for name, value in variables.items():
        if "{{" in str(value):
            raise ThemeError(f"the value of {name!r} contains a placeholder")
    return _PLACEHOLDER.sub(lambda m: str(variables[m.group(1)]), template)


def load_template(path: Path | str | None = None) -> str:
    return Path(path or TEMPLATE_PATH).read_text(encoding="utf-8")


def stylesheet(theme: Theme, template: str | None = None) -> str:
    return render(template if template is not None else load_template(), theme.variables)
