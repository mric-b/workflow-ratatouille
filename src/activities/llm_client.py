"""
activities/llm_client.py — Client commun pour les appels Mistral.

Ce module regroupe uniquement les éléments techniques partagés par les
activités LLM : noms de modèles et appel JSON strict.
"""

import logging

from mistralai.client import Mistral

from src.config import MISTRAL_MODEL_CLASSIFICATION, MISTRAL_MODEL_GENERATION

logger = logging.getLogger(__name__)

# Modèle léger pour les tâches courtes (test de connexion, classification)
_MODEL_SMALL = MISTRAL_MODEL_CLASSIFICATION

# Modèle plus puissant pour la génération de menu (tâche complexe)
_MODEL_MEDIUM = MISTRAL_MODEL_GENERATION


def _call_mistral(
    client: Mistral,
    system_prompt: str,
    user_prompt: str,
    model: str = _MODEL_MEDIUM,
) -> str:
    """
    Effectue un appel Mistral et retourne le texte brut de la réponse.

    response_format={"type": "json_object"} force Mistral à produire du JSON pur,
    sans markdown, sans texte autour. C'est la façon recommandée d'obtenir
    des sorties structurées depuis un LLM.

    Le paramètre model permet d'utiliser un modèle différent selon la tâche :
    _MODEL_MEDIUM pour la génération de menu (tâche complexe),
    _MODEL_SMALL pour la classification d'email (tâche plus légère).
    """
    response = client.chat.complete(
        model=model,
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        response_format={"type": "json_object"},
    )

    content = response.choices[0].message.content
    logger.debug("Réponse LLM brute (%d caractères) reçue.", len(content))
    return content
