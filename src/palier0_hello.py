"""
palier0_hello.py — Test de validation du Palier 0.

Ce script vérifie que les deux connexions essentielles fonctionnent :
  1. Mistral LLM : génère une phrase de bienvenue
  2. AgentMail   : envoie cette phrase par email au destinataire configuré

Critère de succès : un email "Ratatouille — test Palier 0" arrive dans la boîte de réception.

Utilisation :
    uv run python src/palier0_hello.py
"""

import logging
import sys
from src.config import USER_EMAIL
from src.activities.llm import generate_test_message
from src.activities.agentmail import send_email

# Configuration des logs : affiche l'heure, le niveau et le message
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger(__name__)


def main() -> None:
    """Orchestre le test Palier 0 : LLM → email."""
    logger.info("=== Démarrage du test Palier 0 ===")

    # Étape 1 : générer un message via Mistral LLM
    try:
        message = generate_test_message()
    except Exception as err:
        logger.error("Échec de l'appel Mistral LLM : %s", err)
        logger.error("→ Vérifie que MISTRAL_API_KEY est correcte dans ton .env")
        sys.exit(1)

    logger.info("Message généré : %s", message)

    # Étape 2 : envoyer l'email via AgentMail
    email_body = (
        f"Bonjour,\n\n"
        f"{message}\n\n"
        f"Ce message confirme que la connexion Mistral + AgentMail fonctionne correctement.\n"
        f"Le Palier 0 est validé.\n\n"
        f"— Agent Ratatouille"
    )

    try:
        send_email(
            to=USER_EMAIL,
            subject="Ratatouille — test Palier 0",
            body=email_body,
        )
    except Exception as err:
        logger.error("Échec de l'envoi AgentMail : %s", err)
        logger.error(
            "→ Vérifie que AGENTMAIL_API_KEY et AGENTMAIL_INBOX_ID sont corrects dans ton .env"
        )
        sys.exit(1)

    logger.info("=== Test Palier 0 terminé avec succès ===")
    logger.info("→ Vérifie ta boîte mail pour l'email 'Ratatouille — test Palier 0'")


if __name__ == "__main__":
    main()
