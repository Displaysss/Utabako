from __future__ import annotations

import re

PROPERTIES = frozenset({
    "alternate-background-color", "background", "border", "border-bottom", "border-left", "border-radius", "border-top-left-radius", "border-top-right-radius", "border-right", "border-top",
    "color", "font-family", "font-size", "font-weight", "gridline-color", "height", "margin", "max-height", "max-width", "min-height",
    "min-width", "outline", "padding", "selection-background-color", "selection-color", "text-align", "width",
})
WIDGETS = frozenset({
    "QMainWindow", "QDialog", "QFrame", "QLabel", "QPushButton", "QLineEdit", "QPlainTextEdit", "QTextEdit", "QTableView", "QHeaderView",
    "QTableCornerButton", "QComboBox", "QCheckBox", "QAbstractItemView", "QComboBoxPrivateContainer", "QSpinBox", "QListWidget", "QProgressBar", "QScrollBar", "QSlider", "QStatusBar", "QToolButton", "QToolTip", "QMenu",
})
STATES = frozenset({"hover", "pressed", "checked", "focus", "disabled", "selected", "vertical", "horizontal", "first", "last"})
SUBCONTROLS = frozenset({"groove", "handle", "add-line", "sub-line", "add-page", "sub-page", "chunk", "item", "section", "separator", "drop-down", "indicator"})
UNIT = "px"

_COMMENT = re.compile(r"/\*.*?\*/", re.DOTALL)
_RULE = re.compile(r"([^{}]+)\{([^{}]*)\}")
_ATTRIBUTE = re.compile(r'\[[A-Za-z_]\w*="[^"]*"\]')
_COLOR_FUNC = re.compile(r"\b(rgba?)\(([^)]*)\)", re.IGNORECASE)
_HEX = re.compile(r"#[0-9a-fA-F]+")
_QUOTED = re.compile(r'"[^"]*"')
_NUMBER = re.compile(r"(?<![\w.#-])(-?\d+(?:\.\d+)?)([A-Za-z%]*)")


def lint(sheet: str) -> list[str]:
    problems: list[str] = []
    text = _COMMENT.sub("", sheet)
    if "{{" in text or "}}" in text:
        problems.append("a placeholder is left unfilled")
    if text.count("{") != text.count("}"):
        problems.append("the braces do not match")
    rest = _RULE.sub("", text)
    if rest.strip():
        problems.append(f"text outside any rule: {rest.strip()[:40]!r}")
    for selector_text, body in _RULE.findall(text):
        selectors = [s.strip() for s in selector_text.split(",")]
        for selector in selectors:
            problems += _check_selector(selector)
        where = selectors[0]
        for declaration in body.split(";"):
            if declaration.strip():
                problems += _check_declaration(declaration, where)
    return problems


def _check_selector(selector: str) -> list[str]:
    if not selector:
        return ["an empty selector"]
    out: list[str] = []
    for part in re.split(r"[\s>]+", selector):
        bad_attribute = _ATTRIBUTE.sub("", part)
        head, *pseudo = re.split(r"(::?)", bad_attribute)
        name = head.split("#")[0]
        if name and name != "*" and name not in WIDGETS:
            out.append(f"{selector!r}: unknown widget {name!r}")
        if "#" in head and not re.fullmatch(r"[A-Za-z_]\w*", head.split("#", 1)[1]):
            out.append(f"{selector!r}: bad object name in {head!r}")
        for sep, word in zip(pseudo[0::2], pseudo[1::2]):
            allowed = SUBCONTROLS if sep == "::" else STATES
            if word not in allowed:
                out.append(f"{selector!r}: unknown {'sub-control' if sep == '::' else 'state'} {word!r}")
        if "[" in bad_attribute or "]" in bad_attribute:
            out.append(f"{selector!r}: attribute selector must look like [name=\"value\"]")
    return out


def _check_declaration(declaration: str, where: str) -> list[str]:
    if ":" not in declaration:
        return [f"{where}: declaration without a colon: {declaration.strip()[:40]!r}"]
    prop, value = (x.strip() for x in declaration.split(":", 1))
    prop = prop.lower()
    if prop not in PROPERTIES:
        return [f"{where}: unknown property {prop!r}"]
    if not value:
        return [f"{where}: {prop} has no value"]
    out: list[str] = []
    for func, args in _COLOR_FUNC.findall(value):
        parts = [p.strip() for p in args.split(",")]
        expected = 4 if func.lower() == "rgba" else 3
        if len(parts) != expected or not all(re.fullmatch(r"\d{1,3}", p) and int(p) <= 255 for p in parts):
            out.append(f"{where}: {prop}: {func}({args}) needs {expected} whole numbers from 0 to 255 (alpha too, not a fraction)")
    for h in _HEX.findall(value):
        if len(h) not in (4, 7):
            out.append(f"{where}: {prop}: colour {h} must be #rgb or #rrggbb (an 8-digit hex means something else in Qt than in CSS)")
    plain = _QUOTED.sub("", _HEX.sub("", _COLOR_FUNC.sub("", value)))
    for number, unit in _NUMBER.findall(plain):
        if unit and unit != UNIT:
            out.append(f"{where}: {prop}: unit {unit!r} in {number}{unit} (only {UNIT})")
        elif not unit and float(number) != 0 and prop != "font-weight":
            out.append(f"{where}: {prop}: {number} has no unit")
    return out
