"""
palier3_process_reply.py — Traitement d'une réponse utilisateur au menu (Palier 3A).

Ce script simule localement le traitement d'un email entrant, sans webhook ni FastAPI.
Il permet de valider toute la logique métier avant de brancher le vrai canal email.

Utilisation :
    uv run python -m src.palier3_process_reply "ok"
    uv run python -m src.palier3_process_reply "Mardi soir, remplace les pâtes par autre chose"
    uv run python -m src.palier3_process_reply "Lundi à la cantine ils ont mangé du poulet rôti"

Ce que fait ce script (6 étapes) :
    0. Lit le texte de réponse depuis les arguments CLI.
    1. Vérifie l'idempotence (l'email a-t-il déjà été traité ?).
    2. Charge le brouillon actif depuis Supabase.
    3. Classifie la réponse via Mistral LLM.
    4. Applique l'action correspondante (validation, log, stockage cantine, etc.).
    5. Marque l'email comme traité dans processed_emails.

Rappel : après un test de validation, le brouillon passe à 'validated'.
Pour tester un autre cas, relancer d'abord :
    uv run python -m src.palier1_friday_menu
"""

import hashlib
import logging
import sys
from datetime import date

from src.activities import agentmail
from src.activities import supabase_storage as storage
from src.activities.llm import classify_user_reply
from src.activities.menu_generation import generate_menu_draft_and_send_email
from src.config import USER_EMAIL
from src.handlers.reply_handlers import (
    handle_ambiguous,
    handle_canteen,
    handle_modification,
    handle_question,
    handle_validation,
)
from src.models import ReplyAction
from src.services.date_formatting import week_date_fr

# Configuration des logs : même format que palier1_friday_menu.py
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger(__name__)

# Hash fictif pour l'expéditeur en simulation locale (jamais une vraie adresse en clair)
_SENDER_HASH_SIMULATION = "manual_simulation"

# -----------------------------------------------------------------------
# Étape 1 — Génération du message_id simulé
# -----------------------------------------------------------------------

def _make_message_id(reply_text: str) -> str:
    """
    Génère un identifiant stable pour simuler un message_id AgentMail.

    Basé sur sha256(texte + date du jour) pour être :
    - stable dans la journée (même commande = même id → idempotence testée)
    - différent le lendemain (même commande = nouvel id → permet de retester)
    - distinct d'un vrai message_id AgentMail grâce au préfixe 'sim_'
    """
    digest = hashlib.sha256(
        f"{reply_text}{date.today().isoformat()}".encode()
    ).hexdigest()[:16]
    return f"sim_{digest}"


# -----------------------------------------------------------------------
# Orchestrateur réutilisable (CLI aujourd'hui, webhook demain)
# -----------------------------------------------------------------------

def process_reply(
    reply_text: str,
    message_id: str,
    sender_email_hash: str = _SENDER_HASH_SIMULATION,
) -> ReplyAction:
    """
    Traite une réponse utilisateur et retourne l'action effectuée.

    Cette fonction ne dépend pas du CLI : elle ne lit pas sys.argv et n'appelle
    jamais sys.exit(). Un futur webhook pourra donc l'appeler directement.

    En cas d'erreur bloquante, elle lève une exception avec un message clair.
    Le CLI est responsable de transformer cette exception en code de sortie.
    """
    reply_text = reply_text.strip()
    if not reply_text:
        raise ValueError("Le texte de réponse est vide.")

    message_id = message_id.strip()
    if not message_id:
        raise ValueError("Le message_id est vide.")

    logger.info("=== Palier 3 — Traitement d'une réponse utilisateur ===")
    logger.info("Réponse utilisateur reçue (%d caractères).", len(reply_text))

    # -----------------------------------------------------------------------
    # ÉTAPE 1 — Idempotence
    # -----------------------------------------------------------------------
    logger.info("--- Étape 1 : Vérification de l'idempotence ---")

    logger.info("message_id : %s", message_id)

    if storage.has_processed_email(message_id):
        logger.info(
            "Email déjà traité (message_id : %s). Rien à faire.",
            message_id,
        )
        return ReplyAction(
            action_type="skip_duplicate",
            email_sent=False,
            supabase_updated=False,
            notes=f"Email déjà traité (message_id : {message_id}).",
        )

    logger.info("Pas encore traité — on continue.")

    # -----------------------------------------------------------------------
    # ÉTAPE 2 — Charger le brouillon actif
    # -----------------------------------------------------------------------
    logger.info("--- Étape 2 : Chargement du brouillon actif depuis Supabase ---")

    try:
        draft = storage.get_active_draft()
    except Exception as err:
        raise RuntimeError(f"Erreur lors de la lecture de Supabase : {err}") from err

    if draft is None:
        try:
            classification = classify_user_reply(reply_text, None)
        except Exception as err:
            raise RuntimeError(f"Échec de la classification Mistral : {err}") from err

        if classification.classification == "GENERATION_MENU":
            logger.info(
                "GENERATION_MENU détecté sans brouillon actif — génération à la demande."
            )

            try:
                # Si génération + sauvegarde réussissent mais que l'envoi email échoue,
                # l'email entrant n'est pas marqué traité. Au retry, le brouillon actif
                # empêchera l'écrasement ; UX améliorable plus tard via statut d'envoi.
                generated_draft = generate_menu_draft_and_send_email(
                    trigger_source="email",
                    requested_changes=classification.requested_changes,
                )
            except Exception as err:
                raise RuntimeError(
                    "Erreur pendant la génération du menu à la demande. "
                    "L'email n'a PAS été marqué comme traité ; il pourra être relancé "
                    f"après correction. Détail : {err}"
                ) from err

            action = ReplyAction(
                action_type="generate_menu",
                email_sent=True,
                supabase_updated=True,
                notes=(
                    "Menu généré à la demande pour la semaine du "
                    f"{generated_draft.week_start_date}."
                ),
            )

            logger.info(
                "Menu généré à la demande — semaine du %s.",
                generated_draft.week_start_date,
            )

            storage.add_workflow_log(
                "EmailProcessingWorkflow",
                "menu_generated_on_demand",
                payload_json={
                    "message_id": message_id,
                    "requested_changes": classification.requested_changes,
                },
                result_json={
                    "week_start_date": generated_draft.week_start_date,
                    "status": generated_draft.status,
                },
            )

            try:
                storage.mark_email_processed(
                    message_id=message_id,
                    sender_email_hash=sender_email_hash,
                    classification=classification.classification,
                    workflow_result=action.notes,
                )
            except Exception as err:
                logger.error("Impossible de marquer l'email comme traité : %s", err)

            return action

        raise RuntimeError(
            "Aucun brouillon actif en base. "
            "Lance d'abord : uv run python -m src.palier1_friday_menu"
        )

    logger.info(
        "Brouillon chargé — semaine du %s (statut : %s).",
        draft.week_start_date,
        draft.status,
    )

    # -----------------------------------------------------------------------
    # ÉTAPE 3 — Classification via Mistral
    # -----------------------------------------------------------------------
    logger.info("--- Étape 3 : Classification de la réponse via Mistral ---")

    try:
        classification = classify_user_reply(reply_text, draft)
    except Exception as err:
        raise RuntimeError(f"Échec de la classification Mistral : {err}") from err

    logger.info(
        "Résultat → classification : %s | confidence : %d/5 | summary : %s",
        classification.classification,
        classification.confidence,
        classification.summary,
    )

    if classification.learning_candidates:
        logger.info(
            "Signaux d'apprentissage détectés (%d candidat(s), persistance à l'étape 4.5 si confidence >= 4) : %s",
            len(classification.learning_candidates),
            classification.learning_candidates,
        )

    # -----------------------------------------------------------------------
    # ÉTAPE 4 — Dispatch par classification
    # -----------------------------------------------------------------------
    logger.info("--- Étape 4 : Application de l'action ---")

    # Garde 1 : VALIDATION_EXPLICITE mais confidence < 4 → traiter comme AMBIGU
    effective_classification = classification.classification
    summary_for_ambiguous = classification.summary

    if (
        effective_classification == "VALIDATION_EXPLICITE"
        and classification.confidence < 4
    ):
        logger.warning(
            "VALIDATION_EXPLICITE détectée mais confidence %d/5 < 4 → traitement comme AMBIGU. "
            "Le menu ne sera pas validé.",
            classification.confidence,
        )
        effective_classification = "AMBIGU"
        summary_for_ambiguous = (
            f"Possible validation mais message peu clair (confidence {classification.confidence}/5) : "
            f"{classification.summary}"
        )

    # Garde 2 : INFO_CANTINE mais canteen_info manquante → traiter comme AMBIGU
    if (
        effective_classification == "INFO_CANTINE"
        and not classification.canteen_info
    ):
        logger.warning(
            "INFO_CANTINE détectée mais canteen_info est vide ou null → traitement comme AMBIGU. "
            "L'utilisateur doit préciser quel jour et quel plat."
        )
        effective_classification = "AMBIGU"
        summary_for_ambiguous = (
            f"Information de cantine reçue mais les jours ou les plats ne sont pas clairs : "
            f"{classification.summary}"
        )

    # Dispatch
    try:
        if effective_classification == "GENERATION_MENU":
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
                "EmailProcessingWorkflow",
                "menu_generation_refused_active_draft",
                payload_json={
                    "message_id": message_id,
                    "active_week_start_date": draft.week_start_date,
                },
                result_json={"action": "no_overwrite"},
            )
            action = ReplyAction(
                action_type="skip_generation_active_draft",
                email_sent=True,
                supabase_updated=False,
                notes=(
                    "GENERATION_MENU reçu alors qu'un brouillon actif existe ; "
                    "aucun brouillon remplacé."
                ),
            )

        elif effective_classification == "VALIDATION_EXPLICITE":
            action = handle_validation(draft)

        elif effective_classification == "DEMANDE_MODIFICATION":
            action = handle_modification(draft, classification)

        elif effective_classification == "INFO_CANTINE":
            action = handle_canteen(draft, classification)

        elif effective_classification == "QUESTION_SIMPLE":
            action = handle_question(draft)

        else:  # AMBIGU (incluant les reclassifications des gardes ci-dessus)
            action = handle_ambiguous(draft, summary_for_ambiguous)

    except Exception as err:
        raise RuntimeError(
            "Erreur pendant l'application de l'action. "
            "L'email n'a PAS été marqué comme traité ; il pourra être relancé après correction. "
            f"Détail : {err}"
        ) from err

    # -----------------------------------------------------------------------
    # ÉTAPE 4.5 — Insertion des apprentissages (Palier 3B-A)
    # -----------------------------------------------------------------------
    # Conditions cumulatives :
    #   - Pas une validation (un "ok" ne contient pas de signal d'apprentissage utile)
    #   - confidence >= 4 (signal suffisamment sûr pour être persisté)
    #   - learning_candidates non vide
    # Un échec sur un candidat individuel ne bloque pas le workflow.
    if (
        effective_classification not in ("GENERATION_MENU", "VALIDATION_EXPLICITE")
        and classification.confidence >= 4
        and classification.learning_candidates
    ):
        logger.info("--- Étape 4.5 : Insertion des apprentissages ---")
        source = f"palier3_reply_{effective_classification}"
        inserted = 0
        for candidate in classification.learning_candidates[:3]:
            if len(candidate.strip()) < 5:
                logger.debug("Candidat ignoré (trop court, %d chars).", len(candidate.strip()))
                continue
            try:
                storage.insert_learning(candidate.strip(), source)
                inserted += 1
            except Exception as err:
                logger.warning(
                    "Insertion apprentissage échouée (%d chars) : %s",
                    len(candidate),
                    err,
                )
        if inserted:
            logger.info("%d apprentissage(s) inséré(s) dans learnings.", inserted)
        else:
            logger.info("Aucun apprentissage inséré (tous vides ou trop courts).")

    # -----------------------------------------------------------------------
    # ÉTAPE 5 — Marquer l'email comme traité (toujours en dernier)
    # -----------------------------------------------------------------------
    logger.info("--- Étape 5 : Marquage de l'email comme traité ---")

    try:
        storage.mark_email_processed(
            message_id=message_id,
            sender_email_hash=sender_email_hash,
            classification=effective_classification,
            workflow_result=action.notes,
        )
    except Exception as err:
        logger.error("Impossible de marquer l'email comme traité : %s", err)
        logger.error(
            "→ Le traitement a réussi, mais la prochaine exécution retraitera cet email. "
            "Inspecte la table processed_emails dans Supabase."
        )
        # On ne lève pas d'exception : le traitement principal a réussi,
        # cet échec est secondaire.

    return action


# -----------------------------------------------------------------------
# Orchestrateur CLI
# -----------------------------------------------------------------------

def main() -> None:
    """Lit l'argument CLI puis délègue le traitement à process_reply()."""

    # -----------------------------------------------------------------------
    # ÉTAPE 0 — Lecture de l'argument CLI
    # -----------------------------------------------------------------------
    if len(sys.argv) < 2 or not " ".join(sys.argv[1:]).strip():
        print(
            "Usage : uv run python -m src.palier3_process_reply \"<texte de réponse>\"\n\n"
            "Exemples :\n"
            "  uv run python -m src.palier3_process_reply \"ok\"\n"
            "  uv run python -m src.palier3_process_reply \"Remplace les pâtes mardi\"\n"
            "  uv run python -m src.palier3_process_reply \"Lundi à la cantine ils ont mangé du poulet\"\n",
            file=sys.stderr,
        )
        sys.exit(2)

    # Jointure de tous les arguments pour tolérer l'oubli des guillemets
    reply_text = " ".join(sys.argv[1:]).strip()
    message_id = _make_message_id(reply_text)

    try:
        action = process_reply(reply_text, message_id, _SENDER_HASH_SIMULATION)
    except Exception as err:
        logger.error("Erreur bloquante pendant le traitement : %s", err)
        sys.exit(1)

    # -----------------------------------------------------------------------
    # RÉCAPITULATIF CLI
    # -----------------------------------------------------------------------
    logger.info("=== Palier 3 terminé avec succès ===")
    logger.info("→ Action effectuée : %s", action.action_type)
    logger.info("→ Email envoyé : %s", "oui" if action.email_sent else "non")
    logger.info("→ Supabase modifié : %s", "oui" if action.supabase_updated else "non")
    logger.info("→ Notes : %s", action.notes)


if __name__ == "__main__":
    main()
