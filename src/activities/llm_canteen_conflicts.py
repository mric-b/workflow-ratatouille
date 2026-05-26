"""
activities/llm_canteen_conflicts.py — Détection de conflits cantine via Mistral.

Ce fichier contient uniquement l'appel LLM qui compare les infos cantine
avec le brouillon de menu.
"""

import logging

from mistralai.client import Mistral

from src.activities.llm_client import _MODEL_SMALL, _call_mistral
from src.config import MISTRAL_API_KEY
from src.models import CanteenConflictReport, DraftMenu
from src.services.menu_slots import get_expected_slot_count, get_slots_by_day

logger = logging.getLogger(__name__)

# Jours reconnus pour la normalisation des clés de canteen_info.
# Toute autre valeur est ignorée lors de la détection.
# _DAY_TO_DINER_SLOT supprimé (3B-C compare tous les repas, pas uniquement les dîners).
_KNOWN_DAYS = frozenset(get_slots_by_day())


def _build_canteen_detection_system_prompt() -> str:
    """
    Prompt système court pour la détection de doublons cantine.

    N'injecte pas MENU_RULES en entier — le contexte nécessaire est minimal.
    La comparaison porte sur TOUS les repas du brouillon de la semaine,
    pas uniquement les dîners du même jour.
    """
    slot_count = get_expected_slot_count()
    return f"""Tu es un agent de planification de menus familiaux.

Ton rôle : comparer ce qu'a servi la cantine certains jours avec les {slot_count} repas
du brouillon de la semaine, et détecter les doublons sur TOUTE la semaine.

DÉFINITION D'UN DOUBLON :
Il y a doublon si ce que la cantine a servi ressemble à l'un des repas du brouillon.
Le conflit peut être avec un autre jour ou un autre moment de la journée.
Un doublon existe quand les deux plats partagent :
  - la même protéine principale (ex. poulet ≈ poulet rôti ≈ escalope de poulet)
  - OU le même féculent dominant (ex. pâtes ≈ spaghetti ≈ farfalle)
  - OU un libellé très proche (ex. gratin de courgettes ≈ gratin de légumes)

IMPORTANT :
  - Compare chaque info cantine avec les {slot_count} repas du brouillon.
  - Le conflit peut être un autre jour que celui de la cantine (ex. cantine lundi ≈ dîner mercredi).
  - Si les plats sont clairement différents (ex. poulet vs poisson vs légumes), ce n'est PAS un doublon.
  - En cas de doute, préfère NE PAS signaler de doublon.

RÈGLE ABSOLUE SUR LES SUGGESTIONS :
  - La cantine est une donnée externe fixe. L'utilisateur ne peut PAS modifier ce qui a été servi à la cantine.
  - Les suggestions doivent UNIQUEMENT proposer de modifier un repas du BROUILLON MAISON.
  - Ne jamais suggérer de remplacer, changer ou supprimer le plat servi à la cantine.
  - Exemple INTERDIT : "Remplacer le poulet de la cantine par un autre plat"
  - Exemple ATTENDU  : "Modifier mardi déjeuner dans le menu maison pour éviter le doublon avec la cantine"

SCHÉMA JSON ATTENDU (réponds UNIQUEMENT avec ce JSON, sans markdown) :
{{
  "has_conflicts": false,
  "conflicts": [],
  "suggestions": []
}}

Si des doublons sont trouvés, précise les deux côtés du conflit :
{{
  "has_conflicts": true,
  "conflicts": ["cantine lundi : poulet rôti \u2248 brouillon mardi dîner : poulet au curry"],
  "suggestions": ["Modifier mardi dîner dans le menu maison pour éviter le doublon avec la cantine"]
}}
"""


def _build_canteen_detection_user_prompt(
    draft: DraftMenu,
    normalized_canteen: dict[str, str],
) -> str:
    """
    Construit le prompt utilisateur pour la détection de doublons.

    Envoie tous les repas configurés du brouillon (pas uniquement les dîners) :
    le LLM doit comparer chaque info cantine avec toute la semaine.
    Reçoit `normalized_canteen` (clés déjà normalisées en jours français minuscules).
    """
    # Tous les repas du brouillon, dans l'ordre canonique
    menu_lines = "\n".join(
        f"  - {slot.slot} : {slot.plat}"
        for slot in draft.menu_proposal.menu_propose
    )

    # Jours de cantine renseignés par l'utilisateur
    canteen_lines = "\n".join(
        f"  - {jour} (cantine) : {plat}"
        for jour, plat in normalized_canteen.items()
    )

    slot_count = get_expected_slot_count()
    return f"""BROUILLON DE LA SEMAINE (semaine du {draft.week_start_date}) — {slot_count} repas prévus à la maison :
{menu_lines}

CE QUE LA CANTINE A SERVI (jours renseignés par l'utilisateur) :
{canteen_lines}

Compare chaque info cantine avec l'ensemble des {slot_count} repas du brouillon.
Le conflit peut être avec un autre jour que celui de la cantine.
Détecte les doublons selon les critères du prompt système.
Mentionner dans chaque conflit : le jour de cantine ET le slot du brouillon concerné.
RAPPEL : les suggestions doivent uniquement proposer de modifier un slot du brouillon maison — jamais de modifier le plat de la cantine.
Réponds UNIQUEMENT avec le JSON demandé, sans texte avant ni après.
"""


def _build_canteen_conflict_correction_prompt(invalid_json: str, error_message: str) -> str:
    """
    Prompt de correction spécifique à CanteenConflictReport.

    Distinct de _build_classification_correction_prompt : les schémas sont différents.
    Rappelle les 3 champs obligatoires et leurs types.
    """
    return f"""Le JSON que tu as produit est invalide pour le schéma CanteenConflictReport. Voici l'erreur :

ERREUR : {error_message}

JSON INVALIDE À CORRIGER :
{invalid_json}

SCHÉMA ATTENDU :
{{
  "has_conflicts": true ou false,
  "conflicts": ["..."],
  "suggestions": ["..."]
}}

Règle : has_conflicts doit être un booléen, conflicts et suggestions des listes de chaînes.
Si aucun conflit → has_conflicts=false, conflicts=[], suggestions=[].
Corrige UNIQUEMENT la structure JSON — ne change pas l'analyse.
Réponds UNIQUEMENT avec le JSON corrigé, sans markdown, sans texte autour.
"""


def detect_canteen_conflicts(
    draft: DraftMenu,
    canteen_info: dict,
) -> CanteenConflictReport:
    """
    Compare l'info cantine avec tous les repas du brouillon de la semaine et détecte les doublons.

    Ne modifie rien — classe et propose uniquement.

    Normalise les clés de canteen_info en jours français minuscules avant comparaison.
    Les jours non reconnus (hors lundi–vendredi) sont ignorés silencieusement.

    Lève RuntimeError si le LLM échoue deux fois de suite.
    L'appelant doit attraper cette exception et basculer sur l'email simple (fallback gracieux).
    """
    # --- Normalisation des clés de canteen_info ---
    # Exemples acceptés : "Lundi", "LUNDI", "lundi " → "lundi"
    # Exemples ignorés  : "monday", "12", "" → silencieusement exclus
    normalized: dict[str, str] = {}
    for raw_key, plat in canteen_info.items():
        key = raw_key.strip().lower()
        value = str(plat).strip()
        if key in _KNOWN_DAYS and value:
            normalized[key] = value

    if not normalized:
        # Aucun jour reconnu → pas de comparaison utile
        logger.info(
            "detect_canteen_conflicts : aucun jour reconnu dans canteen_info (%s). "
            "Retourne has_conflicts=False sans appel LLM.",
            list(canteen_info.keys()),
        )
        return CanteenConflictReport(has_conflicts=False, conflicts=[], suggestions=[])

    logger.info(
        "Détection de doublons cantine (semaine du %s) — %d jour(s) : %s.",
        draft.week_start_date,
        len(normalized),
        list(normalized.keys()),
    )

    client = Mistral(api_key=MISTRAL_API_KEY)
    system_prompt = _build_canteen_detection_system_prompt()
    user_prompt = _build_canteen_detection_user_prompt(draft, normalized)

    # Premier appel
    raw_json = _call_mistral(client, system_prompt, user_prompt, model=_MODEL_SMALL)

    try:
        report = CanteenConflictReport.model_validate_json(raw_json)
        logger.info(
            "Détection terminée : has_conflicts=%s (%d conflit(s)).",
            report.has_conflicts,
            len(report.conflicts),
        )
        return report
    except Exception as err:
        first_error = err
        logger.warning(
            "Première tentative de parsing échouée : %s. Tentative de correction...",
            first_error,
        )

    # Deuxième tentative : prompt de correction spécifique à CanteenConflictReport
    correction_prompt = _build_canteen_conflict_correction_prompt(raw_json, str(first_error))
    corrected_json = _call_mistral(client, system_prompt, correction_prompt, model=_MODEL_SMALL)

    try:
        report = CanteenConflictReport.model_validate_json(corrected_json)
        logger.info(
            "Détection (corrigée) : has_conflicts=%s (%d conflit(s)).",
            report.has_conflicts,
            len(report.conflicts),
        )
        return report
    except Exception as second_error:
        logger.error("Deuxième tentative de correction échouée : %s", second_error)
        raise RuntimeError(
            f"Le LLM n'a pas réussi à produire un CanteenConflictReport valide après deux tentatives.\n"
            f"Dernière erreur : {second_error}"
        ) from second_error
