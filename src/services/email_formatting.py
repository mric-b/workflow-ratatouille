"""
services/email_formatting.py — Formatage des emails.
"""

from src.models import DraftMenu, MenuProposal


def format_pending_menu_reminder_body(draft: DraftMenu, week_fr: str) -> str:
    """
    Formate le rappel du menu en attente.

    Cette fonction lit uniquement le brouillon déjà chargé en mémoire.
    Elle ne modifie rien en base : elle transforme simplement les repas
    du brouillon en texte lisible pour l'email de réponse.
    """
    lines = [
        f"Voici le menu en attente pour la semaine du {week_fr} :",
        "",
    ]

    for meal in draft.menu_proposal.menu_propose:
        lines.append(f"- {meal.slot} : {meal.plat}")

    lines.extend(
        [
            "",
            "Tu peux répondre :",
            "- OK pour valider",
            "- ou me demander une modification",
            "",
            "— Agent Ratatouille",
        ]
    )
    return "\n".join(lines)


def format_modified_menu_body(
    original: DraftMenu,
    new_proposal: MenuProposal,
    targeted_slots: set[str],
    week_fr: str,
) -> str:
    """
    Formate le corps de l'email de confirmation de modification.

    Le menu affiché vient de new_proposal, c'est-à-dire la proposition qui vient
    d'être sauvegardée dans Supabase par le handler. Le créneau réellement
    modifié est signalé pour que l'utilisateur le repère immédiatement.
    """
    original_by_slot = {
        m.slot: m.plat for m in original.menu_proposal.menu_propose
    }

    lines = [
        "Modification bien prise en compte.",
        "",
        f"Voici le menu mis à jour pour la semaine du {week_fr} :",
        "",
    ]
    for meal in new_proposal.menu_propose:
        if (
            meal.slot in targeted_slots
            and original_by_slot.get(meal.slot) != meal.plat
        ):
            lines.append(f"- {meal.slot} : {meal.plat}  ← modifié")
        else:
            lines.append(f"- {meal.slot} : {meal.plat}")

    lines.extend(
        [
            "",
            "Tu peux répondre :",
            "- OK pour valider",
            "- ou me demander une autre modification",
            "",
            "— Agent Ratatouille",
        ]
    )
    return "\n".join(lines)
