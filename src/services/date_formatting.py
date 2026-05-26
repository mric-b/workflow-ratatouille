"""
services/date_formatting.py — Formatage des dates en français.
"""

from datetime import date

_MOIS_FR = {
    1: "janvier", 2: "février", 3: "mars", 4: "avril",
    5: "mai", 6: "juin", 7: "juillet", 8: "août",
    9: "septembre", 10: "octobre", 11: "novembre", 12: "décembre",
}


def week_date_fr(week_start_date: str) -> str:
    """Convertit une date ISO (ex. '2026-05-25') en 'lundi 25 mai 2026'."""
    d = date.fromisoformat(week_start_date)
    return f"{d.day} {_MOIS_FR[d.month]} {d.year}"
