"""
services/slot_detection.py — Détection des slots de menu et planning cantine.
"""

import logging

from src.models import DraftMenu, MenuProposal
from src.services.menu_slots import get_slots_by_day

logger = logging.getLogger(__name__)

# Mots-clés indiquant le créneau du soir
_DINER_KEYWORDS: frozenset[str] = frozenset({"soir", "dîner", "diner"})
# Mots-clés indiquant le créneau du midi (cantine exclue — ambigu)
_DEJEUNER_KEYWORDS: frozenset[str] = frozenset({"midi", "déjeuner", "dejeuner"})

def _get_slot_names_by_day() -> dict[str, dict[str, str]]:
    """Transforme la configuration en mapping pratique pour la détection."""
    return {
        day: {meal: f"{day} {meal}" for meal in meals}
        for day, meals in get_slots_by_day().items()
    }


def identify_targeted_slots(
    requested_changes: list[str],
    summary: str,
) -> set[str]:
    """
    Identifie les slots de menu ciblés à partir des changements demandés et du résumé.

    Combine requested_changes + summary dans un seul texte pour maximiser le contexte.
    Le LLM de classification peut perdre "soir" dans requested_changes mais le conserver
    dans summary — utiliser les deux sources corrige ce problème.

    Règles :
    - Jour avec un seul slot possible → ce slot est toujours ciblé.
    - Jour avec plusieurs slots :
        - soir / dîner trouvé dans le texte combiné, mais pas midi / déjeuner → slot dîner.
        - midi / déjeuner trouvé, mais pas soir / dîner → slot déjeuner.
        - Aucun ou les deux → ambiguïté → ce jour ne contribue aucun slot.

    Retourne un ensemble vide si aucun slot ne peut être identifié sans ambiguïté.
    """
    # Texte unifié, en minuscules, pour simplifier la recherche de mots-clés
    combined = " ".join(requested_changes + [summary]).lower()

    # Présence globale des indicateurs de créneau dans le texte combiné
    has_diner = any(kw in combined for kw in _DINER_KEYWORDS)
    has_dejeuner = any(kw in combined for kw in _DEJEUNER_KEYWORDS)

    targeted: set[str] = set()

    for day, creneau_map in _get_slot_names_by_day().items():
        if day not in combined:
            continue

        if len(creneau_map) == 1:
            # Un seul repas configuré ce jour-là : pas d'ambiguïté.
            targeted.update(creneau_map.values())
        else:
            # Plusieurs repas configurés ce jour-là : il faut un indice de moment.
            if has_diner and not has_dejeuner:
                targeted.add(creneau_map["dîner"])
            elif has_dejeuner and not has_diner:
                targeted.add(creneau_map["déjeuner"])
            # Sinon (les deux présents ou aucun) : ambiguïté → ce jour ignoré

    return targeted


def check_only_targeted_slots_changed(
    original: DraftMenu,
    new_proposal: MenuProposal,
    targeted_slots: set[str],
) -> bool:
    """
    Vérifie que la régénération n'a touché que les slots autorisés.

    Retourne True si ET SEULEMENT SI :
    - Aucun slot non ciblé n'a changé.
    - Au moins un slot ciblé a effectivement changé (pas de régénération à vide).

    Retourne False dans tous les autres cas → le workflow déclenche le fallback 3A.
    """
    original_by_slot = {
        m.slot: m.plat for m in original.menu_proposal.menu_propose
    }
    new_by_slot = {m.slot: m.plat for m in new_proposal.menu_propose}

    at_least_one_changed = False

    for slot_name, new_plat in new_by_slot.items():
        original_plat = original_by_slot.get(slot_name, "")
        changed = original_plat != new_plat

        if slot_name in targeted_slots:
            if changed:
                at_least_one_changed = True
        else:
            # Slot non ciblé : toute modification est inacceptable
            if changed:
                logger.warning(
                    "Slot non ciblé modifié par le LLM : '%s' ('%s' → '%s') → fallback.",
                    slot_name, original_plat[:40], new_plat[:40],
                )
                return False

    if not at_least_one_changed:
        logger.warning("Aucun slot ciblé n'a effectivement changé → fallback.")

    return at_least_one_changed


def split_canteen_info_by_schedule(
    draft: DraftMenu,
    canteen_info: dict,
) -> tuple[dict[str, str], list[str]]:
    """
    Sépare canteen_info selon qu'un déjeuner maison est ou non prévu ce jour-là.

    Retourne :
        comparable_canteen  : jours sans déjeuner maison prévu → à comparer pour doublons.
        schedule_conflicts  : jours avec déjeuner maison prévu → incohérence de planning.

    N'utilise pas de liste de jours codée en dur.
    Inspecte uniquement les slots présents dans draft.menu_proposal.menu_propose.
    Normalise les clés de canteen_info (mêmes règles que detect_canteen_conflicts).
    """
    # Slots déjeuner du brouillon, en minuscules, pour comparaison insensible à la casse
    lunch_slots = {
        slot.slot.lower()
        for slot in draft.menu_proposal.menu_propose
        if "déjeuner" in slot.slot.lower()
    }

    comparable_canteen: dict[str, str] = {}
    schedule_conflicts: list[str] = []

    for raw_key, plat in canteen_info.items():
        jour = raw_key.strip().lower()
        value = str(plat).strip()
        # Ignorer les jours non configurés ou les valeurs vides (cohérent avec llm.py)
        if jour not in get_slots_by_day():
            continue
        if not value:
            continue

        expected_lunch_slot = f"{jour} déjeuner"
        if expected_lunch_slot.lower() in lunch_slots:
            # Ce jour a un déjeuner maison prévu → la cantine est contradictoire
            schedule_conflicts.append(
                f"{jour.capitalize()} : cantine renseignée alors que « {expected_lunch_slot} »"
                f" existe dans le brouillon"
            )
        else:
            comparable_canteen[jour] = value

    return comparable_canteen, schedule_conflicts
