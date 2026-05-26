"""
activities/llm_reply_classification.py — Classification des réponses utilisateur.

Ce fichier contient uniquement l'appel LLM qui classe une réponse email
dans les catégories du Palier 3.
"""

import logging

from mistralai.client import Mistral

from src.activities.llm_client import _MODEL_SMALL, _call_mistral
from src.config import MISTRAL_API_KEY
from src.models import DraftMenu, EmailClassification

logger = logging.getLogger(__name__)


def classify_user_reply(
    reply_text: str,
    active_draft: DraftMenu | None,
) -> EmailClassification:
    """
    Classifie une réponse utilisateur en 6 catégories (EMAIL_WORKFLOW.md).

    Cette fonction ne modifie jamais le brouillon : elle classe uniquement.
    Le script appelant (palier3_process_reply.py) décide de l'action à partir
    du résultat.

    Retourne un objet EmailClassification validé par Pydantic.
    Lève RuntimeError si Mistral échoue deux fois de suite.
    """
    logger.info("Classification de la réponse utilisateur via Mistral...")

    client = Mistral(api_key=MISTRAL_API_KEY)
    system_prompt = _build_classification_system_prompt()
    user_prompt = _build_classification_user_prompt(reply_text, active_draft)

    # Premier appel
    raw_json = _call_mistral(client, system_prompt, user_prompt, model=_MODEL_SMALL)

    try:
        result = EmailClassification.model_validate_json(raw_json)
        logger.info(
            "Classification : %s (confidence %d/5) — %s",
            result.classification,
            result.confidence,
            result.summary,
        )
        return result

    except Exception as err:
        # Sauvegarde dans une variable locale ordinaire : en Python, les variables
        # d'exception (le "as err" dans except) sont supprimées à la fin du bloc except.
        # Sans cette sauvegarde, str(first_error) lèverait UnboundLocalError.
        first_error = err
        logger.warning(
            "Première tentative de parsing échouée : %s. Tentative de correction...",
            first_error,
        )

    # Deuxième tentative : on renvoie le JSON invalide + l'erreur pour correction
    correction_prompt = _build_classification_correction_prompt(raw_json, str(first_error))
    corrected_json = _call_mistral(client, system_prompt, correction_prompt, model=_MODEL_SMALL)

    try:
        result = EmailClassification.model_validate_json(corrected_json)
        logger.info(
            "Classification corrigée : %s (confidence %d/5).",
            result.classification,
            result.confidence,
        )
        return result

    except Exception as second_error:
        logger.error("Deuxième tentative de correction échouée : %s", second_error)
        raise RuntimeError(
            f"Le LLM n'a pas réussi à produire un JSON de classification valide après deux tentatives.\n"
            f"Dernière erreur : {second_error}"
        ) from second_error


def _build_classification_system_prompt() -> str:
    """
    Construit le prompt système pour la classification d'une réponse utilisateur.

    Reprend les règles d'EMAIL_WORKFLOW.md de façon condensée (pas d'injection
    du fichier complet — trop verbeux pour une simple classification).
    """
    return """Tu es un agent de planification de menus familiaux.
Tu reçois un email de l'utilisateur : soit une demande de nouveau menu,
soit une réponse à une proposition de menu hebdomadaire.
Ton rôle est de classifier cet email dans exactement une des 6 catégories ci-dessous.

CATÉGORIES :

- GENERATION_MENU : l'utilisateur demande à créer une nouvelle proposition de menu.
  Exemples typiques : "prépare-moi un menu", "génère le menu de la semaine prochaine",
  "nouveau menu", "fais-moi le menu", "menu semaine prochaine".
  IMPORTANT : créer, générer ou préparer une nouvelle proposition = GENERATION_MENU.
  Si la demande contient des contraintes explicites, les mettre dans requested_changes.
  Exemples :
  - "fais-moi un menu sans gluten" → requested_changes contient "menu sans gluten"
  - "prépare un menu sans pâtes" → requested_changes contient "menu sans pâtes"
  - "menu rapide pour la semaine prochaine" → requested_changes contient "menu rapide"
  IMPORTANT : cette catégorie crée seulement un brouillon à proposer.
  Elle ne valide jamais un menu existant.

- VALIDATION_EXPLICITE : l'utilisateur approuve clairement le menu.
  Exemples typiques : "ok", "c'est bon", "validé", "tu peux enregistrer", "on garde ce menu".
  IMPORTANT : N'utilise cette catégorie QUE si le message est sans ambiguïté.
  Si le message contient une réserve, une question ou une nuance → classe AMBIGU ou DEMANDE_MODIFICATION.

- DEMANDE_MODIFICATION : l'utilisateur veut changer un ou plusieurs repas.
  Exemples : "remplace les pâtes mardi soir", "met du poisson vendredi", "change le dîner de lundi".

- INFO_CANTINE : l'utilisateur transmet ce que la cantine sert cette semaine.
  Exemples : "lundi à la cantine c'était poulet rôti", "mardi ils ont mangé pizza à l'école".
  Extraire dans canteen_info un dict JSON {"jour": "menu cantine"} pour chaque jour mentionné.
  Utiliser les jours en français minuscules : lundi, mardi, mercredi, jeudi, vendredi.
  Si les jours ne sont pas clairement identifiables → laisser canteen_info à null.

- QUESTION_SIMPLE : l'utilisateur pose une question sur le menu proposé.
  Rappeler, consulter ou demander à revoir un menu existant = QUESTION_SIMPLE.
  Exemples : "c'est quoi les pâtes du mardi ?", "Y-a-t-il du risotto ?",
  "rappelle-moi le menu", "c’est quoi le menu de la semaine",
  "on mange quoi mercredi midi", "tu peux me rappeler le menu ?".

- AMBIGU : le message ne rentre clairement dans aucune des 5 catégories ci-dessus.
  Exemples : "merci", "bof", "je vais y réfléchir", message très court ou sans contexte.

RÈGLES DE CONFIANCE (champ confidence, de 1 à 5) :
- 5 = certitude absolue (ex : "ok" → VALIDATION_EXPLICITE, confidence 5)
- 4 = très probable
- 3 = probable avec doute → envisager AMBIGU si le doute est fort
- 1-2 = incertitude élevée → classer AMBIGU de préférence

RÈGLES PAR CHAMP :
- requested_changes : liste des changements demandés. Vide [] si pas DEMANDE_MODIFICATION.
- canteen_info : dict {jour: menu} si INFO_CANTINE et jours identifiables, sinon null.
- learning_candidates : signaux de préférence détectés ("pas de quiche", "trop de pâtes", etc.). Vide [] si aucun.
- response_needed : true si l'agent doit répondre par email, false sinon.

SCHÉMA JSON ATTENDU (réponds UNIQUEMENT avec ce JSON, sans markdown) :
{
  "classification": "VALIDATION_EXPLICITE",
  "confidence": 5,
  "summary": "L'utilisateur valide le menu sans réserve.",
  "requested_changes": [],
  "canteen_info": null,
  "learning_candidates": [],
  "response_needed": true
}"""


def _build_classification_user_prompt(
    reply_text: str,
    active_draft: DraftMenu | None,
) -> str:
    """
    Construit le prompt utilisateur pour la classification d'une réponse email.

    Inclut un résumé compact du brouillon actif (8 plats + date) pour que le LLM
    puisse interpréter les demandes de modification en contexte.
    """
    if active_draft is not None:
        semaine = active_draft.week_start_date
        repas_lines = "\n".join(
            f"  - {slot.slot} : {slot.plat}"
            for slot in active_draft.menu_proposal.menu_propose
        )
        draft_section = f"MENU PROPOSÉ POUR LA SEMAINE DU {semaine} :\n{repas_lines}"
    else:
        draft_section = "MENU PROPOSÉ : aucun brouillon actif en base."

    return f"""{draft_section}

MESSAGE REÇU DE L'UTILISATEUR :
{reply_text}

Classifie ce message selon les règles du prompt système.
Réponds UNIQUEMENT avec le JSON demandé, sans texte avant ni après."""


def _build_classification_correction_prompt(invalid_json: str, error_message: str) -> str:
    """
    Construit le prompt de correction pour la deuxième tentative de classification.

    Distinct de _build_correction_prompt (qui parle de MenuProposal) :
    ici on mentionne EmailClassification et ses champs spécifiques.
    """
    return f"""Le JSON que tu as produit est invalide pour le schéma EmailClassification. Voici l'erreur :

ERREUR : {error_message}

JSON INVALIDE À CORRIGER :
{invalid_json}

Corrige UNIQUEMENT la structure JSON pour qu'elle respecte le schéma attendu :
{{
  "classification": "GENERATION_MENU" | "VALIDATION_EXPLICITE" | "DEMANDE_MODIFICATION" | "INFO_CANTINE" | "QUESTION_SIMPLE" | "AMBIGU",
  "confidence": <entier 1 à 5>,
  "summary": "<phrase>",
  "requested_changes": [],
  "canteen_info": null ou {{"jour": "menu"}},
  "learning_candidates": [],
  "response_needed": true ou false
}}

Ne change pas la classification ni l'analyse — corrige seulement la structure JSON.
Réponds UNIQUEMENT avec le JSON corrigé, sans markdown, sans texte autour.
"""
