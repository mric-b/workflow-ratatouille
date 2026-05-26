"""
config.py — Chargement et validation des variables d'environnement.

Toutes les variables sont lues ici et nulle part ailleurs dans le code.
Si une variable obligatoire est absente, le programme s'arrête immédiatement
avec un message clair plutôt que d'échouer silencieusement plus tard.
"""

import os
import logging
from dotenv import load_dotenv

# Charge les variables depuis le fichier .env local (ignoré en production/Railway)
load_dotenv()

logger = logging.getLogger(__name__)


def _require(name: str) -> str:
    """Lit une variable d'environnement obligatoire. Lève une erreur claire si absente."""
    value = os.environ.get(name)
    if not value:
        raise EnvironmentError(
            f"Variable d'environnement manquante : {name}\n"
            f"→ Copie .env.example en .env et remplis la valeur."
        )
    return value


# Clé API Mistral (console.mistral.ai)
MISTRAL_API_KEY: str = _require("MISTRAL_API_KEY")

# Modèle utilisé pour classer les emails entrants.
# Valeur non bloquante : le défaut reste le petit modèle adapté aux tâches courtes.
MISTRAL_MODEL_CLASSIFICATION: str = os.getenv(
    "MISTRAL_MODEL_CLASSIFICATION",
    "mistral-small-latest",
)

# Modèle utilisé pour générer les menus.
# Valeur non bloquante : le défaut conserve le modèle moyen utilisé jusqu'ici.
MISTRAL_MODEL_GENERATION: str = os.getenv(
    "MISTRAL_MODEL_GENERATION",
    "mistral-medium-latest",
)

# Nom technique du deployment Mistral Workflows auquel le worker se rattache.
# Chargement NON BLOQUANT ici pour ne pas casser les scripts CLI historiques :
# src.discover.py le rend obligatoire uniquement au démarrage du worker.
DEPLOYMENT_NAME: str = os.getenv("DEPLOYMENT_NAME", "")

# Clé API AgentMail (app.agentmail.to)
AGENTMAIL_API_KEY: str = _require("AGENTMAIL_API_KEY")

# Identifiant de la boîte d'envoi AgentMail
AGENTMAIL_INBOX_ID: str = _require("AGENTMAIL_INBOX_ID")

# Adresse email destinataire (jamais en dur dans le code)
USER_EMAIL: str = _require("USER_EMAIL")

# URL du projet Supabase (ex. https://xxxxxxxxxxx.supabase.co)
# Se trouve dans : Project Settings → API → "Project URL"
SUPABASE_URL: str = _require("SUPABASE_URL")

# Clé service_role Supabase — bypass RLS, ne jamais exposer côté client
# Se trouve dans : Project Settings → API → "service_role"
SUPABASE_SERVICE_ROLE_KEY: str = _require("SUPABASE_SERVICE_ROLE_KEY")

# Sel pour hasher les adresses email des expéditeurs avant stockage en base.
# Chargement NON BLOQUANT : vaut "" si absent → les scripts CLI continuent de fonctionner.
# Le serveur webhook, lui, refuse de démarrer si cette valeur est vide (garde-fou dans webhook_server.py).
# Générer une valeur : python -c "import secrets; print(secrets.token_urlsafe(32))"
EMAIL_HASH_SALT: str = os.getenv("EMAIL_HASH_SALT", "")

# Secret de vérification des webhooks AgentMail (fourni par Svix dans la console AgentMail).
# Commence toujours par "whsec_". Chargement NON BLOQUANT pour ne pas casser le CLI.
# Le serveur webhook refuse de démarrer si cette valeur est vide (garde-fou dans webhook_server.py).
WEBHOOK_SECRET: str = os.getenv("WEBHOOK_SECRET", "")
