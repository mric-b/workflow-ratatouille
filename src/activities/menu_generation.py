"""
activities/menu_generation.py — Activities de génération et persistance menu.

Ces activities découpent la génération en étapes visibles :
1. générer un DraftMenu ;
2. sauvegarder le brouillon ;
3. envoyer l'email de proposition.

La fonction `generate_menu_draft_and_send_email` est temporaire. Elle sert de
pont jusqu'au Palier 3D-D, sans recréer un gros bloc monolithique.
"""

import logging

from src.activities import supabase_storage as storage
from src.activities.email_sending import send_menu_proposal_email_activity
from src.models import DraftMenu
from src.services.menu_generation import generate_menu_draft

logger = logging.getLogger(__name__)


def generate_menu_draft_activity(
    trigger_source: str,
    requested_week: str | None = None,
    requested_changes: list[str] | None = None,
) -> DraftMenu:
    """
    Activity de génération : produit un brouillon, sans sauvegarde ni email.
    """
    return generate_menu_draft(
        trigger_source=trigger_source,
        requested_week=requested_week,
        requested_changes=requested_changes,
    )


def save_menu_draft_activity(draft: DraftMenu) -> None:
    """
    Activity de persistance : sauvegarde le brouillon dans Supabase.
    """
    storage.upsert_draft(draft)
    logger.info(
        "Brouillon sauvegardé — semaine du %s (statut : %s).",
        draft.week_start_date,
        draft.status,
    )


def generate_menu_draft_and_send_email(
    trigger_source: str,
    requested_week: str | None = None,
    requested_changes: list[str] | None = None,
) -> DraftMenu:
    """
    Orchestration temporaire pour 3D-D.

    Elle appelle les sous-fonctions séparées, dans l'ordre métier actuel :
    générer → sauvegarder → envoyer. Le futur EmailProcessingWorkflow reprendra
    ces mêmes étapes comme activities distinctes.
    """
    draft = generate_menu_draft_activity(
        trigger_source=trigger_source,
        requested_week=requested_week,
        requested_changes=requested_changes,
    )
    save_menu_draft_activity(draft)
    send_menu_proposal_email_activity(draft)
    return draft
