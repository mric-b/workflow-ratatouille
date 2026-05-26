"""
activities/email_sending.py — Activities d'envoi d'emails métier.

Ces fonctions font les actions concrètes liées à AgentMail. Elles sont séparées
de la génération pour que Mistral Studio puisse montrer clairement :
générer le brouillon → sauvegarder → envoyer l'email.
"""

import logging
from datetime import date

from src.activities import agentmail
from src.config import USER_EMAIL
from src.models import DraftMenu
from src.services.date_formatting import week_date_fr

logger = logging.getLogger(__name__)


def _format_menu_proposal_body(draft: DraftMenu) -> str:
    """
    Formate le corps de l'email de proposition.

    L'email ne contient jamais `auto_evaluation` ni `journal_decisions` :
    ces champs restent internes à l'agent.
    """
    week_fr = week_date_fr(draft.week_start_date)
    lines = [f"Semaine du {week_fr}", ""]

    for meal in draft.menu_proposal.menu_propose:
        lines.append(f"- {meal.slot} : {meal.plat}")

    lines.append("")
    lines.append(
        "Tu peux répondre à cet email avec tes retours (modifications souhaitées, "
        "infos de cantine, questions) ou simplement écrire \"ok\" ou \"validé\" "
        "pour confirmer ce menu."
    )
    lines.append("")
    lines.append("— Agent Ratatouille")
    return "\n".join(lines)


def send_menu_proposal_email_activity(draft: DraftMenu) -> str:
    """
    Envoie l'email de proposition de menu.

    Retourne le sujet envoyé, utile pour les logs et les traces du futur
    workflow Mistral.
    """
    # week_date_fr attend une date ISO. Le `date.fromisoformat` ci-dessous sert
    # uniquement à valider que week_start_date est bien une date, avec une erreur
    # claire si une valeur non ISO arrive.
    date.fromisoformat(draft.week_start_date)
    subject = f"Proposition menu semaine du {week_date_fr(draft.week_start_date)}"
    body = _format_menu_proposal_body(draft)

    agentmail.send_email(
        to=USER_EMAIL,
        subject=subject,
        body=body,
    )
    logger.info("Email de proposition envoyé : '%s'.", subject)
    return subject
