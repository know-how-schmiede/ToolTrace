from __future__ import annotations

VIEW_TYPES = [
    ("top", "Draufsicht"),
    ("front", "Vorderansicht"),
    ("side", "Seitenansicht"),
]
VIEW_KEYS = {key for key, _ in VIEW_TYPES}
VIEW_LABELS = dict(VIEW_TYPES)
DEFAULT_VIEW = "top"


def normalize_view(value: str | None) -> str:
    key = (value or "").strip().lower()
    return key if key in VIEW_KEYS else DEFAULT_VIEW
