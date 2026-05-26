"""
palier1_friday_menu.py — Déclenchement manuel de génération de menu.

Ce script reste disponible comme outil de test local. Depuis le Palier 3D-C,
il délègue la génération, la sauvegarde et l'envoi email à des fonctions
séparées pour préparer la migration Mistral Workflows.

Utilisation :
    uv run python -m src.palier1_friday_menu

Ce que fait ce script :
    1. Génère un DraftMenu via src/services/menu_generation.py
    2. Sauvegarde le brouillon dans Supabase
    3. Envoie l'email de proposition à l'utilisateur

Critère de succès : un email "Proposition menu semaine du [date]" arrive dans la boîte,
et une ligne apparaît (ou est mise à jour) dans la table Supabase menus.
"""

import logging
import sys

from src.activities.menu_generation import generate_menu_draft_and_send_email

# Configuration des logs : affiche l'heure, le niveau et le message
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger(__name__)

def main() -> None:
    """Déclenche manuellement la génération via les briques 3D-C."""
    logger.info("=== Démarrage génération de menu — test manuel 3D-C ===")
    try:
        draft = generate_menu_draft_and_send_email(trigger_source="manual")
    except Exception as err:
        logger.error("Échec de la génération de menu : %s", err)
        sys.exit(1)

    logger.info("=== Génération terminée avec succès ===")
    logger.info("→ Semaine : %s", draft.week_start_date)
    logger.info("→ Brouillon sauvegardé dans Supabase")
    logger.info("→ Email de proposition envoyé")
    logger.info("→ Vérifie ta boîte mail pour voir la proposition de menu.")


if __name__ == "__main__":
    main()
