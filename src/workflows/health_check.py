"""
workflows/health_check.py — Workflow technique minimal.

Le workflow orchestre uniquement l'appel à l'activity de santé. Toute action
exécutée reste dans src/activities/, conformément à la séparation Workflows.
"""

import mistralai.workflows as workflows

from src.activities.health_check import health_check_activity


@workflows.workflow.define(
    name="ratatouille_health_check",
    workflow_display_name="Ratatouille Health Check",
    workflow_description="Workflow technique minimal pour vérifier le worker local.",
)
class RatatouilleHealthCheckWorkflow:
    """Workflow minimal visible dans Mistral Studio pour valider 3D-E."""

    @workflows.workflow.entrypoint
    async def run(self) -> dict[str, str]:
        """Orchestre l'activity de santé et retourne son résultat."""
        return await health_check_activity()
