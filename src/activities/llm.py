"""
activities/llm.py — Façade des activités LLM Mistral.

Ce module conserve les imports historiques utilisés par les scripts existants.
Les fonctions spécialisées sont progressivement déplacées dans des fichiers
dédiés plus lisibles.
"""

import logging

from mistralai.client import Mistral

from src.activities.llm_canteen_conflicts import detect_canteen_conflicts
from src.activities.llm_client import _MODEL_SMALL
from src.activities.llm_menu_generation import generate_menu
from src.activities.llm_menu_modification import apply_menu_modification
from src.activities.llm_reply_classification import classify_user_reply
from src.config import MISTRAL_API_KEY

logger = logging.getLogger(__name__)


def generate_test_message() -> str:
    """
    Génère une phrase de bienvenue courte via Mistral LLM.
    Utilisé uniquement pour valider la connexion au Palier 0.

    Retourne : la phrase générée (str).
    Lève : une exception si l'appel API échoue.
    """
    logger.info("Appel Mistral LLM pour générer un message de test...")

    client = Mistral(api_key=MISTRAL_API_KEY)

    response = client.chat.complete(
        model=_MODEL_SMALL,
        messages=[
            {
                "role": "user",
                "content": (
                    "Tu es Ratatouille, un agent de planification de menus familiaux. "
                    "Génère une phrase de bienvenue courte (une seule phrase, en français) "
                    "pour annoncer que tu es prêt à fonctionner."
                ),
            }
        ],
    )

    message_content = response.choices[0].message.content
    logger.info("Réponse LLM reçue avec succès.")

    return message_content
