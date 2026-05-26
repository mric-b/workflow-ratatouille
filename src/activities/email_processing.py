"""
activities/email_processing.py — Activities Mistral pour le traitement email.

Chaque fonction ci-dessous correspond à une étape visible dans Mistral Studio.
Le workflow orchestre l'ordre des appels ; les activities exécutent les actions
concrètes : Supabase, AgentMail, LLM, génération, ou handlers métier.
"""

from datetime import timedelta
import logging

import mistralai.workflows as workflows

from src.activities import agentmail
from src.activities import supabase_storage as storage
from src.activities.email_sending import (
    send_menu_proposal_email_activity as _send_menu_proposal_email,
)
from src.activities.llm_reply_classification import classify_user_reply
from src.activities.menu_generation import (
    generate_menu_draft_activity as _generate_menu_draft,
    save_menu_draft_activity as _save_menu_draft,
)
from src.config import USER_EMAIL
from src.handlers.reply_handlers import (
    handle_ambiguous,
    handle_canteen,
    handle_modification,
    handle_question,
    handle_validation,
)
from src.models import DraftMenu, EmailClassification, ReplyAction
from src.services.date_formatting import week_date_fr

logger = logging.getLogger(__name__)

_WORKFLOW_NAME = "EmailProcessingWorkflow"
_READ_TIMEOUT = timedelta(seconds=30)
_LLM_TIMEOUT = timedelta(minutes=3)
_SIDE_EFFECT_TIMEOUT = timedelta(minutes=2)


def _is_llm_rate_limit_error(err: Exception) -> bool:
    """
    Détecte les erreurs Mistral 429 sans logguer le prompt ni la réponse complète.

    On privilégie d'abord une exception typée du SDK installé, puis on garde
    des marqueurs texte en fallback pour rester robuste si le SDK évolue.
    """
    try:
        from mistralai.client.errors import SDKError

        if isinstance(err, SDKError) and getattr(err, "status_code", None) == 429:
            return True
    except ImportError:
        pass

    try:
        from mistralai.exceptions import MistralAPIStatusException

        if (
            isinstance(err, MistralAPIStatusException)
            and getattr(err, "status_code", None) == 429
        ):
            return True
    except ImportError:
        pass

    error_text = str(err)
    return (
        "Status 429" in error_text
        or '"raw_status_code":429' in error_text
        or "service_tier_capacity_exceeded" in error_text
    )


def _llm_rate_limited(operation: str) -> dict[str, str]:
    """Retour sérialisable commun quand Mistral refuse temporairement le modèle."""
    return {
        "status": "llm_rate_limited",
        "operation": operation,
        "notes": "Mistral LLM rate limited; no email sent and no state updated.",
    }


@workflows.activity(
    start_to_close_timeout=_READ_TIMEOUT,
    retry_policy_max_attempts=2,
)
async def check_email_idempotency_activity(message_id: str) -> bool:
    """Retourne True si l'email a déjà été traité."""
    return storage.has_processed_email(message_id)


@workflows.activity(
    start_to_close_timeout=_READ_TIMEOUT,
    retry_policy_max_attempts=2,
)
async def find_active_menu_activity(sender_email_hash: str) -> DraftMenu | None:
    """
    Charge le brouillon actif depuis Supabase.

    sender_email_hash est reçu dès maintenant pour préparer une future séparation
    multi-utilisateur. En V1, le stockage n'exploite pas encore cette valeur.
    """
    logger.info("Recherche du brouillon actif pour sender_hash=%.8s...", sender_email_hash)
    return storage.get_active_draft()


@workflows.activity(
    start_to_close_timeout=_LLM_TIMEOUT,
    retry_policy_max_attempts=2,
)
async def classify_email_activity(
    reply_text: str,
    active_draft: DraftMenu | None,
) -> EmailClassification | dict[str, str]:
    """Classifie l'email utilisateur via Mistral LLM."""
    try:
        return classify_user_reply(reply_text, active_draft)
    except Exception as err:
        if _is_llm_rate_limit_error(err):
            logger.warning(
                "Classification LLM rate limited (%s). Aucun email envoyé.",
                type(err).__name__,
            )
            return _llm_rate_limited("classification")
        raise


@workflows.activity(
    start_to_close_timeout=timedelta(minutes=8),
    retry_policy_max_attempts=2,
)
async def generate_menu_activity(requested_changes: list[str]) -> DraftMenu | dict[str, str]:
    """Génère un brouillon sans sauvegarder ni envoyer d'email."""
    try:
        return _generate_menu_draft(
            trigger_source="email",
            requested_changes=requested_changes,
        )
    except Exception as err:
        if _is_llm_rate_limit_error(err):
            logger.warning(
                "Génération LLM rate limited (%s). Aucun email envoyé.",
                type(err).__name__,
            )
            return _llm_rate_limited("generation")
        raise


@workflows.activity(
    start_to_close_timeout=_SIDE_EFFECT_TIMEOUT,
    retry_policy_max_attempts=1,
)
async def save_menu_draft_activity(draft: DraftMenu) -> dict[str, str]:
    """
    Sauvegarde le brouillon dans Supabase.

    TODO 3D-G/3D-H : si cette activity réussit puis que l'envoi de proposition
    échoue, un retry complet peut retrouver un brouillon actif et refuser une
    nouvelle génération au lieu de renvoyer l'email. Ne pas modifier Supabase en
    3D-F ; un futur champ de suivi d'email pourra résoudre ce cas proprement.
    """
    _save_menu_draft(draft)
    return {"status": "saved", "week_start_date": draft.week_start_date}


@workflows.activity(
    start_to_close_timeout=_SIDE_EFFECT_TIMEOUT,
    retry_policy_max_attempts=1,
)
async def send_menu_proposal_email_activity(draft: DraftMenu) -> str:
    """Envoie l'email de proposition de menu via AgentMail."""
    return _send_menu_proposal_email(draft)


@workflows.activity(
    start_to_close_timeout=_SIDE_EFFECT_TIMEOUT,
    retry_policy_max_attempts=1,
)
async def refuse_duplicate_generation_activity(draft: DraftMenu) -> ReplyAction:
    """Répond qu'un brouillon actif existe déjà, sans l'écraser."""
    week_label = week_date_fr(draft.week_start_date)
    subject = "Brouillon de menu déjà en attente"
    body = (
        "J'ai bien reçu ta demande de nouveau menu.\n\n"
        f"Il existe déjà un brouillon actif pour la semaine du {week_label}. "
        "Je ne l'ai pas remplacé automatiquement pour éviter d'écraser une "
        "proposition en attente de validation.\n\n"
        "Tu peux répondre \"ok\" pour valider le brouillon actuel, ou demander "
        "une modification ciblée.\n\n"
        "— Agent Ratatouille"
    )
    agentmail.send_email(to=USER_EMAIL, subject=subject, body=body)
    storage.add_workflow_log(
        _WORKFLOW_NAME,
        "menu_generation_refused_active_draft",
        payload_json={"active_week_start_date": draft.week_start_date},
        result_json={"action": "no_overwrite"},
    )
    return ReplyAction(
        action_type="skip_generation_active_draft",
        email_sent=True,
        supabase_updated=False,
        notes=(
            "GENERATION_MENU reçu alors qu'un brouillon actif existe ; "
            "aucun brouillon remplacé."
        ),
    )


@workflows.activity(
    start_to_close_timeout=_SIDE_EFFECT_TIMEOUT,
    retry_policy_max_attempts=1,
)
async def notify_no_active_draft_activity(
    classification: EmailClassification,
    effective_classification: str,
) -> ReplyAction:
    """Répond proprement quand l'utilisateur écrit alors qu'aucun brouillon n'existe."""
    subject = "Aucun menu en attente"
    body = (
        "J'ai bien reçu ton message.\n\n"
        "Il n'y a actuellement aucun brouillon de menu en attente de validation. "
        "Je n'ai donc rien validé ni modifié.\n\n"
        "Tu peux m'écrire \"Prépare-moi un menu\" pour générer une nouvelle "
        "proposition.\n\n"
        "— Agent Ratatouille"
    )
    agentmail.send_email(to=USER_EMAIL, subject=subject, body=body)
    storage.add_workflow_log(
        _WORKFLOW_NAME,
        "no_active_draft_notification_sent",
        payload_json={
            "classification": effective_classification,
            "original_classification": classification.classification,
            "summary": classification.summary,
        },
        result_json={"action": "no_active_draft"},
    )
    return ReplyAction(
        action_type="notify_no_active_draft",
        email_sent=True,
        supabase_updated=False,
        notes=(
            "Message reçu sans brouillon actif ; email explicatif envoyé, "
            "aucune action métier appliquée."
        ),
    )


@workflows.activity(
    start_to_close_timeout=_SIDE_EFFECT_TIMEOUT,
    retry_policy_max_attempts=1,
)
async def validate_menu_activity(draft: DraftMenu) -> ReplyAction:
    """Valide le brouillon actif."""
    return handle_validation(draft)


@workflows.activity(
    start_to_close_timeout=timedelta(minutes=5),
    retry_policy_max_attempts=1,
)
async def modify_menu_activity(
    draft: DraftMenu,
    classification: EmailClassification,
) -> ReplyAction:
    """Applique ou diffère une modification demandée."""
    return handle_modification(draft, classification)


@workflows.activity(
    start_to_close_timeout=timedelta(minutes=4),
    retry_policy_max_attempts=1,
)
async def store_canteen_activity(
    draft: DraftMenu,
    classification: EmailClassification,
) -> ReplyAction:
    """Stocke l'info cantine et signale les conflits éventuels."""
    return handle_canteen(draft, classification)


@workflows.activity(
    start_to_close_timeout=_SIDE_EFFECT_TIMEOUT,
    retry_policy_max_attempts=1,
)
async def answer_question_activity(draft: DraftMenu) -> ReplyAction:
    """Répond à une question simple sans modifier le brouillon."""
    return handle_question(draft)


@workflows.activity(
    start_to_close_timeout=_SIDE_EFFECT_TIMEOUT,
    retry_policy_max_attempts=1,
)
async def ask_clarification_activity(draft: DraftMenu, summary: str) -> ReplyAction:
    """Demande une clarification sans modifier le brouillon."""
    return handle_ambiguous(draft, summary)


@workflows.activity(
    start_to_close_timeout=_SIDE_EFFECT_TIMEOUT,
    retry_policy_max_attempts=1,
)
async def persist_learning_candidates_activity(
    classification: EmailClassification,
    effective_classification: str,
) -> dict[str, int]:
    """Persiste les apprentissages détectés, avec les mêmes gardes que process_reply()."""
    # Note 3D-F:
    # Contrairement au chemin historique process_reply(), le workflow peut persister
    # des apprentissages même lorsqu'aucun brouillon actif n'existe. C'est volontaire :
    # une préférence utilisateur reste utile même hors menu en cours.
    if (
        effective_classification in ("GENERATION_MENU", "VALIDATION_EXPLICITE")
        or classification.confidence < 4
        or not classification.learning_candidates
    ):
        return {"inserted": 0}

    # Note 3D-F:
    # Le workflow utilise le préfixe email_workflow_* pour distinguer les apprentissages
    # issus du nouveau chemin Mistral Workflows de ceux issus du chemin historique
    # process_reply() / palier3_reply_*. À réévaluer en 3D-G quand le webhook basculera.
    source = f"email_workflow_{effective_classification}"
    inserted = 0
    for candidate in classification.learning_candidates[:3]:
        learning_text = candidate.strip()
        if len(learning_text) < 5:
            continue
        try:
            storage.insert_learning(learning_text, source)
            inserted += 1
        except Exception as err:
            logger.warning("Insertion apprentissage échouée : %s", err)
    return {"inserted": inserted}


@workflows.activity(
    start_to_close_timeout=_SIDE_EFFECT_TIMEOUT,
    retry_policy_max_attempts=1,
)
async def mark_email_processed_activity(
    message_id: str,
    sender_email_hash: str,
    classification: str,
    workflow_result: str,
) -> dict[str, bool]:
    """Marque l'email comme traité. Cette activity doit rester la dernière étape."""
    storage.mark_email_processed(
        message_id=message_id,
        sender_email_hash=sender_email_hash,
        classification=classification,
        workflow_result=workflow_result,
    )
    return {"processed": True}
