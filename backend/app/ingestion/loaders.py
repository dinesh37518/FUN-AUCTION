import csv
import json
from pathlib import Path
from typing import Any


def load_records_from_csv(file_path: str | Path) -> list[dict[str, Any]]:
    """Load structured row dictionaries from a UTF-8 CSV file."""
    path = Path(file_path)
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        return [dict(row) for row in reader]


def load_records_from_json(file_path: str | Path) -> list[dict[str, Any]]:
    """Load structured row dictionaries from a JSON array or {'records': [...]} file."""
    path = Path(file_path)
    with path.open("r", encoding="utf-8") as handle:
        payload = json.load(handle)

    if isinstance(payload, list):
        return [dict(item) for item in payload]
    if isinstance(payload, dict) and isinstance(payload.get("records"), list):
        return [dict(item) for item in payload["records"]]
    raise ValueError("JSON dataset must be a list of objects or a {'records': [...]} object.")
