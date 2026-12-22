import json
from pathlib import Path

DIR = Path(__file__).parent


def load_fixture(name: str) -> dict:
    return json.loads((DIR / name).read_text(encoding="utf-8"))
