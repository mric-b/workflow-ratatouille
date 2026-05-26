"""
services/menu_slots.py — Lecture centralisée des créneaux de repas.

Ce module est la seule couche qui lit data/menu_slots.json.
Le reste du code demande des listes déjà prêtes à utiliser, sans connaître
le chemin du fichier ni la forme exacte du JSON.
"""

import json
from functools import cache
from pathlib import Path
from typing import Any


_MENU_SLOTS_PATH: Path | None = None
_RELATIVE_MENU_SLOTS_PATH = "data/menu_slots.json"


def _menu_slots_path() -> Path:
    """Calcule le chemin avec une opération autorisée par le sandbox workflow."""
    if _MENU_SLOTS_PATH is not None:
        return _MENU_SLOTS_PATH
    return Path(__file__).parents[2] / _RELATIVE_MENU_SLOTS_PATH


def _normalize_slot_part(value: object, field_name: str, index: int) -> str:
    """Nettoie un champ day/meal et donne une erreur lisible s'il est absent."""
    if not isinstance(value, str):
        raise ValueError(
            f"Invalid menu slots configuration: slot #{index} field '{field_name}' "
            "must be a string."
        )

    normalized = value.strip().lower()
    if not normalized:
        raise ValueError(
            f"Invalid menu slots configuration: slot #{index} field '{field_name}' "
            "must not be empty."
        )
    return normalized


@cache
def _load_slots() -> list[tuple[str, str]]:
    """
    Charge le fichier privé une seule fois par process.

    Le cache évite de relire le fichier à chaque validation Pydantic ou à chaque
    détection de modification. Si le fichier change pendant que le serveur tourne,
    il faudra redémarrer le process pour prendre la nouvelle configuration.
    """
    menu_slots_path = _menu_slots_path()
    if not menu_slots_path.exists():
        raise FileNotFoundError(
            f"Missing menu slots configuration: {_RELATIVE_MENU_SLOTS_PATH}"
        )

    try:
        raw_config: Any = json.loads(menu_slots_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as err:
        raise ValueError(
            f"Invalid menu slots configuration: {_RELATIVE_MENU_SLOTS_PATH} "
            f"is not valid JSON ({err.msg})."
        ) from err

    if not isinstance(raw_config, dict) or "slots" not in raw_config:
        raise ValueError(
            "Invalid menu slots configuration: expected a JSON object with a "
            "'slots' list."
        )

    raw_slots = raw_config["slots"]
    if not isinstance(raw_slots, list) or not raw_slots:
        raise ValueError(
            "Invalid menu slots configuration: 'slots' must be a non-empty list."
        )

    slots: list[tuple[str, str]] = []
    for index, raw_slot in enumerate(raw_slots, start=1):
        if not isinstance(raw_slot, dict):
            raise ValueError(
                f"Invalid menu slots configuration: slot #{index} must be an object."
            )
        day = _normalize_slot_part(raw_slot.get("day"), "day", index)
        meal = _normalize_slot_part(raw_slot.get("meal"), "meal", index)
        slots.append((day, meal))

    return slots


def get_expected_slots() -> list[str]:
    """Retourne les créneaux attendus dans l'ordre canonique."""
    return [f"{day} {meal}" for day, meal in _load_slots()]


def get_expected_slot_count() -> int:
    """Retourne le nombre de repas attendus pour une semaine."""
    return len(get_expected_slots())


def get_slots_by_day() -> dict[str, list[str]]:
    """Regroupe les repas attendus par jour, dans l'ordre du fichier JSON."""
    slots_by_day: dict[str, list[str]] = {}
    for day, meal in _load_slots():
        slots_by_day.setdefault(day, []).append(meal)
    return slots_by_day


def format_slots_for_prompt() -> str:
    """Formate les créneaux en liste lisible pour le prompt de génération."""
    return "\n".join(f"- {slot}" for slot in get_expected_slots())
