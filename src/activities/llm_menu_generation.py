"""
activities/llm_menu_generation.py — Génération de menu via Mistral.

Ce fichier contient uniquement la génération de proposition de menu complète
et les prompts associés.
"""

import json
import logging

from mistralai.client import Mistral

from src.activities.llm_client import _call_mistral
from src.activities.menu_rules_loader import load_menu_rules
from src.config import MISTRAL_API_KEY
from src.models import MenuProposal
from src.services.menu_slots import (
    format_slots_for_prompt,
    get_expected_slot_count,
    get_expected_slots,
)

logger = logging.getLogger(__name__)

def generate_menu(
    historique: str,
    apprentissages: list,
    brouillon_existant: dict | None,
    week_start_date: str,
    trigger_source: str = "manual",
    generation_constraints: list[str] | None = None,
) -> MenuProposal:
    """
    Génère une proposition de menu complète pour la semaine indiquée.

    Arguments :
        historique         : contenu brut de data/historique_menus.md
        apprentissages     : liste des apprentissages actifs (vide au palier 1)
        brouillon_existant : brouillon existant (dict) ou None si premier run
        week_start_date    : date du lundi au format ISO, ex. "2026-05-26"
        trigger_source     : origine de la génération ("email", "manual", "cron")
        generation_constraints : contraintes explicites de l'utilisateur

    Retourne : un objet MenuProposal validé par Pydantic.
    Lève : une exception si le LLM échoue deux fois de suite.
    """
    logger.info("Génération du menu pour la semaine du %s...", week_start_date)

    client = Mistral(api_key=MISTRAL_API_KEY)
    system_prompt = load_menu_rules()
    user_prompt = _build_generation_prompt(
        historique,
        apprentissages,
        brouillon_existant,
        week_start_date,
        trigger_source,
        generation_constraints or [],
    )

    # Premier appel
    raw_json = _call_mistral(client, system_prompt, user_prompt)

    # Tentative de parsing et validation Pydantic
    try:
        proposal = MenuProposal.model_validate_json(raw_json)
        logger.info("Menu généré et validé avec succès.")
        return proposal

    except Exception as err:
        first_error = err
        logger.warning(
            "Première tentative de parsing échouée : %s. Tentative de correction...",
            first_error,
        )

    # Deuxième tentative : on renvoie le JSON invalide + l'erreur au LLM
    # pour qu'il corrige uniquement la structure, sans régénérer le contenu.
    correction_prompt = _build_correction_prompt(raw_json, str(first_error))
    corrected_json = _call_mistral(client, system_prompt, correction_prompt)

    try:
        proposal = MenuProposal.model_validate_json(corrected_json)
        logger.info("Menu corrigé et validé avec succès.")
        return proposal

    except Exception as second_error:
        logger.error("Deuxième tentative de correction échouée : %s", second_error)
        raise RuntimeError(
            f"Le LLM n'a pas réussi à produire un JSON valide après deux tentatives.\n"
            f"Dernière erreur : {second_error}\n"
            f"→ Vérifie les logs pour voir le JSON brut renvoyé par Mistral."
        ) from second_error


def _build_generation_prompt(
    historique: str,
    apprentissages: list,
    brouillon_existant: dict | None,
    week_start_date: str,
    trigger_source: str,
    generation_constraints: list[str],
) -> str:
    """
    Construit le prompt utilisateur pour la génération du menu.

    Inclut le contexte complet (historique, apprentissages, brouillon),
    les créneaux requis, et les consignes de format JSON strict.
    """
    # Résumé du brouillon existant (ou indication qu'il n'y en a pas)
    if brouillon_existant is not None:
        brouillon_section = (
            "BROUILLON EXISTANT (cas C — à vérifier et consolider) :\n"
            + json.dumps(brouillon_existant, ensure_ascii=False, indent=2)
        )
    else:
        brouillon_section = "BROUILLON EXISTANT : aucun (cas A — générer une proposition complète)."

    # Apprentissages actifs (vide au palier 1)
    if apprentissages:
        apprentissages_section = (
            "APPRENTISSAGES ACTIFS (préférences et contraintes apprises) :\n"
            + json.dumps(apprentissages, ensure_ascii=False, indent=2)
        )
    else:
        apprentissages_section = "APPRENTISSAGES ACTIFS : aucun pour l'instant."

    if generation_constraints:
        constraints_section = (
            "CONTRAINTES EXPLICITES DE LA DEMANDE UTILISATEUR :\n"
            + "\n".join(f"- {constraint}" for constraint in generation_constraints)
        )
    else:
        constraints_section = "CONTRAINTES EXPLICITES DE LA DEMANDE UTILISATEUR : aucune."

    slot_count = get_expected_slot_count()
    formatted_slots = format_slots_for_prompt()

    # Exemple JSON compact pour montrer le format exact attendu.
    # Les slots viennent du fichier de configuration privé.
    exemple_json = json.dumps(
        {
            "menu_propose": [
                {"slot": slot, "plat": "exemple plat"}
                for slot in get_expected_slots()
            ],
            "auto_evaluation": {
                "variete": {"score": 4, "justification": "..."},
                "equilibre": {"score": 5, "justification": "..."},
                "simplicite": {"score": 5, "justification": "..."},
                "coherence_cantine": {"score": 4, "justification": "..."},
            },
            "journal_decisions": [
                {
                    "date": "2026-05-23",
                    "declencheur": "...",
                    "observation": "...",
                    "options_envisagees": [
                        {"option": "...", "statut": "retenu", "raison": "..."},
                        {"option": "...", "statut": "rejeté", "raison": "..."},
                    ],
                    "decision": "...",
                    "type_sortie": "agir",
                    "confiance": "haute",
                    "apprentissage_mobilise": None,
                }
            ],
            "inspirations_externes": ["aucune"],
        },
        ensure_ascii=False,
        indent=2,
    )

    return f"""Tu dois générer une proposition de menu pour la semaine du {week_start_date} (lundi).

Tu dois générer exactement {slot_count} repas.
Créneaux attendus, dans cet ordre :
{formatted_slots}

{brouillon_section}

HISTORIQUE DES MENUS RÉCENTS (pour éviter les répétitions) :
{historique}

{apprentissages_section}

{constraints_section}

CONSIGNES IMPÉRATIVES :
- Réponds UNIQUEMENT avec du JSON strict, sans aucun markdown, sans texte avant ni après.
- Respecte EXACTEMENT le schéma JSON ci-dessous.
- Le champ "menu_propose" doit contenir exactement {slot_count} entrées avec les slots dans l'ordre indiqué.
- Le champ "inspirations_externes" doit valoir ["aucune"] (pas de scraping web au palier 1).
- Aucun critère d'auto-évaluation ne doit avoir un score inférieur à 3.
  Si ta première idée aurait une note inférieure à 3, révise-la mentalement AVANT de produire le JSON.
- Pour le journal_decisions, documente les arbitrages non triviaux (voir MENU_RULES section 14.3).
  Si tous les choix étaient évidents, une seule entrée suffit.
- Dans journal_decisions, utilise ce déclencheur : "{trigger_source}".

SCHÉMA JSON ATTENDU :
{exemple_json}
"""


def _build_correction_prompt(invalid_json: str, error_message: str) -> str:
    """
    Construit le prompt de correction pour la deuxième tentative.

    Le but est de corriger uniquement la structure JSON, sans modifier
    le contenu du menu (les plats, les scores, les décisions).
    """
    return f"""Le JSON que tu as produit est invalide. Voici l'erreur de validation :

ERREUR : {error_message}

JSON INVALIDE À CORRIGER :
{invalid_json}

Corrige UNIQUEMENT la structure JSON pour qu'elle respecte le schéma attendu.
Ne change pas le contenu du menu (les plats restent les mêmes).
Réponds UNIQUEMENT avec le JSON corrigé, sans markdown, sans texte autour.
"""
