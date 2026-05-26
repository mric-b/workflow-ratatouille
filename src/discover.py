"""
discover.py — Point d'entrée du worker Mistral Workflows.

Un worker est le processus local qui se connecte à Mistral, enregistre les
workflows disponibles et attend les tâches à exécuter.

En production (Railway), ce script lance également le serveur FastAPI/uvicorn
en parallèle via asyncio.gather, dans le même process.
Le port est lu depuis la variable d'environnement PORT (injectée par Railway)
avec fallback sur 8000 en local.
"""

import asyncio
import logging
import os

import uvicorn
from dotenv import load_dotenv

# Le SDK Mistral Workflows lit certaines variables dès son import.
# On charge donc .env avant d'importer mistralai.workflows.
load_dotenv()

logger = logging.getLogger(__name__)


def _require_worker_environment() -> None:
    """
    Vérifie uniquement les variables nécessaires au démarrage du worker.

    DEPLOYMENT_NAME est un identifiant technique Mistral Workflows : il indique
    à quel deployment local le worker se rattache. Ce n'est pas une donnée
    métier Ratatouille.
    """
    missing = [
        name
        for name in ("MISTRAL_API_KEY", "DEPLOYMENT_NAME")
        if not os.environ.get(name)
    ]
    if missing:
        raise EnvironmentError(
            "Variable(s) d'environnement manquante(s) pour le worker : "
            + ", ".join(missing)
            + "\n→ Renseigne-les dans .env avant de lancer uv run python -m src.discover."
        )


async def main() -> None:
    """Démarre en parallèle le worker Mistral et le serveur FastAPI/uvicorn."""
    _require_worker_environment()

    # Import tardif volontaire : le SDK lit MISTRAL_API_KEY et DEPLOYMENT_NAME
    # dès son chargement, donc .env doit déjà être disponible.
    import mistralai.workflows as workflows
    from src.workflows.email_processing import EmailProcessingWorkflow
    from src.workflows.health_check import RatatouilleHealthCheckWorkflow

    # Port fourni par Railway via $PORT, fallback 8000 en local.
    port = int(os.environ.get("PORT", "8000"))

    # Configuration uvicorn : écoute sur toutes les interfaces réseau (obligatoire
    # pour que Railway puisse router le trafic vers le container).
    uvicorn_config = uvicorn.Config(
        "src.webhook_server:app",
        host="0.0.0.0",
        port=port,
        log_level="info",
    )
    uvicorn_server = uvicorn.Server(uvicorn_config)

    logger.info("Démarrage sur le port %d (worker Mistral + FastAPI).", port)

    # asyncio.gather lance les deux coroutines en parallèle.
    # Si l'une plante, l'exception remonte et tue l'autre (comportement par défaut).
    await asyncio.gather(
        uvicorn_server.serve(),
        workflows.run_worker([
            RatatouilleHealthCheckWorkflow,
            EmailProcessingWorkflow,
        ]),
    )


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logger.info("Worker Mistral Workflows arrêté par l'utilisateur.")
