"""
activities/health_check.py — Activity technique de vérification du worker.

Cette activity ne touche à aucun service externe. Elle sert uniquement à
prouver que Mistral Workflows peut exécuter une étape visible dans Studio.
"""

from datetime import timedelta

import mistralai.workflows as workflows


@workflows.activity(
    start_to_close_timeout=timedelta(seconds=30),
    retry_policy_max_attempts=1,
)
async def health_check_activity() -> dict[str, str]:
    """Retourne un statut minimal pour valider l'exécution du worker."""
    return {"status": "ok"}
