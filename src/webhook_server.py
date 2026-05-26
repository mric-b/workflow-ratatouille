"""
webhook_server.py — Serveur FastAPI (Palier 3D-G).

Ce fichier est un "tuyau d'entrée" : il reçoit les vrais webhooks AgentMail,
vérifie la signature Svix, extrait les données utiles, hashe l'expéditeur,
et déclenche EmailProcessingWorkflow. FastAPI ne prend aucune décision métier.

Chaîne de traitement :
  1. Lire le raw body (bytes) — nécessaire pour Svix
  2. Vérifier la signature Svix (svix-id, svix-timestamp, svix-signature)
     → 401 si invalide ou headers manquants
  3. Parser le payload validé (retourné directement par wh.verify())
  4. Filtrer event_type == "message.received" (sinon 200 ignored)
  5. Extraire message_id, sender, text
  6. Hasher l'email de l'expéditeur (SHA256 + sel)
  7. Déclencher email_processing_workflow sans attendre le résultat métier

Sigining secret AgentMail :
  Console AgentMail → Inboxes → Webhooks → "Signing Secret" (commence par whsec_)

Lancer le serveur en local :
    uv run uvicorn src.webhook_server:app --reload --port 8000
"""

import hashlib
import logging

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from mistralai.client import Mistral
from svix.webhooks import Webhook, WebhookVerificationError

from src import config

# Configuration du logger — même format que les autres modules du projet
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Garde-fous au démarrage
# Refuser de démarrer si l'un des deux secrets de sécurité est vide.
# Ces checks ne s'appliquent qu'au serveur webhook, jamais aux scripts CLI.
# ---------------------------------------------------------------------------
if not config.EMAIL_HASH_SALT:
    raise RuntimeError(
        "EMAIL_HASH_SALT vide — refus de démarrer le webhook.\n"
        "→ Génère une valeur et ajoute-la dans .env :\n"
        "  python -c \"import secrets; print(secrets.token_urlsafe(32))\""
    )

if not config.WEBHOOK_SECRET:
    raise RuntimeError(
        "WEBHOOK_SECRET vide — refus de démarrer le webhook.\n"
        "→ Récupère la valeur dans la console AgentMail :\n"
        "  Inboxes → Webhooks → Signing Secret (commence par whsec_)"
    )

if not config.DEPLOYMENT_NAME:
    raise RuntimeError(
        "DEPLOYMENT_NAME est requis pour lancer EmailProcessingWorkflow depuis le webhook.\n"
        "→ Ajoute par exemple DEPLOYMENT_NAME=ratatouille-local dans .env."
    )

# Instance Svix initialisée une seule fois au démarrage (réutilisée à chaque requête)
# On ne logge jamais WEBHOOK_SECRET, même tronqué.
_webhook_verifier = Webhook(config.WEBHOOK_SECRET)

# Client Mistral initialisé au démarrage pour déclencher les workflows.
# La clé API n'est jamais loggée.
_mistral_client = Mistral(api_key=config.MISTRAL_API_KEY)

# Création de l'application FastAPI
app = FastAPI(title="Ratatouille webhook", version="3D-G")


# ---------------------------------------------------------------------------
# Fonctions privées d'extraction et de hash
# ---------------------------------------------------------------------------

def _hash_sender(email: str) -> str:
    """
    Hash l'adresse email de l'expéditeur avec le sel EMAIL_HASH_SALT.

    Format : sha256((email.strip().lower() + salt).encode("utf-8")).hexdigest()
    L'email normalisé n'est jamais stocké ni loggé.
    """
    normalized = email.strip().lower()
    return hashlib.sha256(
        (normalized + config.EMAIL_HASH_SALT).encode("utf-8")
    ).hexdigest()


def _extract_sender_email(message: dict) -> str | None:
    """
    Extrait l'adresse email de l'expéditeur depuis le champ "from_" ou "from".

    AgentMail peut envoyer :
      - "from_": ["sender@example.com"]  (tableau, clé avec underscore)
      - "from": "sender@example.com"     (string, clé sans underscore)
    On gère les deux cas pour être robuste.
    """
    raw = message.get("from_") or message.get("from")
    if not raw:
        return None
    if isinstance(raw, list):
        return raw[0] if raw else None
    return str(raw)


def _extract_text(message: dict) -> str | None:
    """
    Extrait le corps texte du message.

    Priorité :
    1. "text"           — corps plain-text complet (peut être absent si payload > 1 Mo)
    2. "extracted_text" — texte extrait par AgentMail (nouveau contenu uniquement)

    "preview" est EXCLU volontairement : il est tronqué à ~100 caractères
    et ne doit pas déclencher une décision métier (validation, modification...).
    Si aucun de ces deux champs n'est utilisable, on retourne 400 en amont.

    Retourne None si aucun champ utilisable n'est trouvé.
    """
    for field in ("text", "extracted_text"):
        value = message.get(field)
        if value and str(value).strip():
            return str(value).strip()
    return None


# ---------------------------------------------------------------------------
# Route GET /health — vérification que le serveur tourne
# ---------------------------------------------------------------------------

@app.get("/health")
def health() -> dict:
    """Endpoint de santé. Retourne {"status": "ok"} si le serveur est démarré."""
    return {"status": "ok"}


# ---------------------------------------------------------------------------
# Route POST /webhook — point d'entrée des webhooks AgentMail réels
# ---------------------------------------------------------------------------

@app.post("/webhook")
async def receive_webhook(request: Request) -> JSONResponse:
    """
    Reçoit un webhook AgentMail, vérifie la signature Svix, extrait les champs
    utiles et déclenche EmailProcessingWorkflow.

    Étape 1 — Lecture du raw body (bytes) : obligatoire pour Svix qui recalcule
               la signature sur le body exact tel qu'il est arrivé.
    Étape 2 — Vérification de la signature Svix via wh.verify().
               Retourne 401 si invalide, manquante, ou timestamp trop vieux.
    Étape 3 — Utilise le payload dict retourné par wh.verify() (déjà parsé).
    Étapes 4-7 — Filtrage, extraction, hash, lancement du workflow.

    Changement 3D-G :
    - Avant, le webhook appelait process_reply() et pouvait retourner
      "ignored/no_active_draft" si aucun brouillon n'existait.
    - Maintenant, tout email valide déclenche EmailProcessingWorkflow.
      Le workflow gère lui-même le cas sans brouillon actif via
      notify_no_active_draft_activity, et l'utilisateur reçoit un email explicatif.

    Logs autorisés : event_type, message_id, longueur du texte, hash tronqué.
    Interdits : WEBHOOK_SECRET, headers complets, payload complet, email en clair.
    """
    # --- Étape 1 : Lecture du raw body (bytes) --------------------------
    # On lit le body brut AVANT tout parsing pour que Svix puisse vérifier
    # la signature sur les données exactes reçues (pas de re-sérialisation).
    raw_body = await request.body()

    # --- Étape 2 : Vérification de la signature Svix --------------------
    # Les headers nécessaires : svix-id, svix-timestamp, svix-signature.
    # On passe uniquement les 3 headers utiles (jamais tous les headers).
    svix_headers = {
        "svix-id": request.headers.get("svix-id", ""),
        "svix-timestamp": request.headers.get("svix-timestamp", ""),
        "svix-signature": request.headers.get("svix-signature", ""),
    }

    # Si l'un des headers est absent, Svix lèvera WebhookVerificationError.
    # On l'anticipe pour logguer un message plus précis.
    if not all(svix_headers.values()):
        missing = [k for k, v in svix_headers.items() if not v]
        logger.warning("Webhook sans headers Svix : %s — rejeté 401.", missing)
        return JSONResponse(
            status_code=401,
            content={"error": "Headers Svix manquants.", "missing": missing},
        )

    try:
        # wh.verify() vérifie la signature ET retourne le payload déjà parsé en dict.
        # Lève WebhookVerificationError si :
        #   - signature invalide
        #   - timestamp trop vieux (> 5 min, protection anti-replay)
        #   - format de signature inconnu
        payload: dict = _webhook_verifier.verify(raw_body, svix_headers)
    except WebhookVerificationError as e:
        # On logge le type d'erreur mais PAS le détail complet (pourrait contenir des infos sensibles)
        logger.warning("Signature Svix invalide — rejeté 401 : %s", type(e).__name__)
        return JSONResponse(
            status_code=401,
            content={"error": "Signature webhook invalide ou expirée."},
        )

    # --- Étape 3 : Extraction de event_type (payload déjà validé) -------
    event_type = payload.get("event_type")
    if not event_type:
        logger.warning("Webhook validé sans event_type — rejeté 400.")
        return JSONResponse(status_code=400, content={"error": "Champ manquant : event_type."})

    # --- Étape 4 : Filtre d'événements ---------------------------------
    # Égalité STRICTE : message.received.spam, .blocked, .unauthenticated exclus.
    if event_type != "message.received":
        logger.info("Événement ignoré — event_type=%s", event_type)
        return JSONResponse(
            status_code=200,
            content={"status": "ignored", "reason": "not message.received"},
        )

    # --- Étape 5 : Extraction des champs métier --------------------------
    message = payload.get("message")
    if not message or not isinstance(message, dict):
        logger.warning("Webhook message.received sans bloc 'message' — rejeté 400.")
        return JSONResponse(status_code=400, content={"error": "Champ manquant : message."})

    message_id = message.get("message_id")
    if not message_id:
        logger.warning("Webhook message.received sans message_id — rejeté 400.")
        return JSONResponse(status_code=400, content={"error": "Champ manquant : message_id."})

    # --- Étape 6 : Extraction de l'expéditeur et hash SHA256 -----------
    sender_email = _extract_sender_email(message)
    if not sender_email:
        logger.warning("Webhook message_id=%s sans expéditeur exploitable — rejeté 400.", message_id)
        return JSONResponse(status_code=400, content={"error": "Champ manquant : expéditeur (from_ / from)."})

    sender_hash = _hash_sender(sender_email)

    reply_text = _extract_text(message)
    if not reply_text:
        logger.warning("Webhook message_id=%s sans corps texte exploitable — rejeté 400.", message_id)
        return JSONResponse(status_code=400, content={"error": "Champ manquant : text / extracted_text (preview non accepté)."})

    # --- Log sécurisé ---------------------------------------------------
    logger.info(
        "Webhook validé — event_type=%s | message_id=%s | text_len=%d | sender_hash=%.8s...",
        event_type,
        message_id,
        len(reply_text),
        sender_hash,
    )

    # --- Étape 7 : Déclenchement non bloquant du workflow Mistral -------
    workflow_input = {
        "reply_text": reply_text,
        "message_id": message_id,
        "sender_email_hash": sender_hash,
    }

    try:
        # On utilise l'API async du SDK pour ne pas bloquer l'event loop FastAPI.
        # wait_for_result=False : AgentMail reçoit vite 200, le workflow continue
        # ensuite côté Mistral/worker.
        response = await _mistral_client.workflows.execute_workflow_async(
            workflow_identifier="email_processing_workflow",
            input=workflow_input,
            wait_for_result=False,
            deployment_name=config.DEPLOYMENT_NAME,
        )
    except Exception as err:
        logger.error(
            "Impossible de lancer EmailProcessingWorkflow — message_id=%s : %s — %.300s",
            message_id,
            type(err).__name__,
            err,
        )
        return JSONResponse(
            status_code=500,
            content={"status": "error", "reason": "workflow_start_failed"},
        )

    logger.info(
        "Workflow lancé — message_id=%s | execution_id=%s",
        message_id,
        response.execution_id,
    )

    return JSONResponse(
        status_code=200,
        content={
            "status": "accepted",
            "workflow": "email_processing_workflow",
            "execution_id": response.execution_id,
        },
    )
