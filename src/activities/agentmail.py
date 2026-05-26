"""
activities/agentmail.py — Envoi et gestion d'emails via AgentMail.

Pour le Palier 0 : une seule fonction pour envoyer un email.
Ce fichier sera enrichi aux paliers suivants (lecture, réponse, marquage comme lu).

Documentation API : https://docs.agentmail.to
"""

import logging
from agentmail import AgentMail
from src.config import AGENTMAIL_API_KEY, AGENTMAIL_INBOX_ID

logger = logging.getLogger(__name__)


def send_email(to: str, subject: str, body: str) -> None:
    """
    Envoie un email depuis la boîte AgentMail configurée.

    Arguments :
        to      : adresse email du destinataire
        subject : objet de l'email
        body    : corps de l'email en texte brut

    Lève : une exception si l'envoi échoue (réseau, clé invalide, etc.).
    """
    logger.info("Envoi d'un email à [destinataire masqué] — sujet : %s", subject)

    client = AgentMail(api_key=AGENTMAIL_API_KEY)

    client.inboxes.messages.send(
        AGENTMAIL_INBOX_ID,
        to=to,
        subject=subject,
        text=body,
    )

    logger.info("Email envoyé avec succès.")
