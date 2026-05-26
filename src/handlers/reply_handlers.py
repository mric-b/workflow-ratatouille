"""
handlers/reply_handlers.py — Handlers des réponses utilisateur.

Chaque handler applique une classification déjà décidée par l'orchestrateur :
validation, modification, information cantine, question ou message ambigu.
"""

import logging

from src.activities import agentmail
from src.activities import supabase_storage as storage
from src.activities.llm import apply_menu_modification, detect_canteen_conflicts
from src.config import USER_EMAIL
from src.models import CanteenConflictReport, DraftMenu, EmailClassification, ReplyAction
from src.services.date_formatting import week_date_fr
from src.services.email_formatting import (
    format_modified_menu_body,
    format_pending_menu_reminder_body,
)
from src.services.slot_detection import (
    check_only_targeted_slots_changed,
    identify_targeted_slots,
    split_canteen_info_by_schedule,
)

logger = logging.getLogger(__name__)

# Identifiant interne du workflow pour les logs Supabase
_WORKFLOW_NAME = "EmailProcessingWorkflow"


def handle_validation(draft: DraftMenu) -> ReplyAction:
    """VALIDATION_EXPLICITE : valider le menu en base et envoyer un email de confirmation."""
    week_fr = week_date_fr(draft.week_start_date)

    storage.validate_draft_menu(draft.week_start_date)
    logger.info("Brouillon passé à 'validated' dans Supabase.")

    # Tracer la décision dans menu_decisions (après validate, car add_menu_decision_for_week
    # cherche parmi TOUS les statuts, pas seulement actifs)
    storage.add_menu_decision_for_week(
        draft.week_start_date,
        "VALIDATION_EXPLICITE reçue via simulation Palier 3A — menu validé par l'utilisateur.",
    )

    storage.add_workflow_log(
        _WORKFLOW_NAME,
        "validation_applied",
        payload_json={"week_start_date": draft.week_start_date},
        result_json={"status": "validated"},
    )

    subject = f"Menu validé — semaine du {week_fr}"
    body = (
        f"Menu de la semaine du {week_fr} bien enregistré.\n"
        "Bonne semaine !\n\n"
        "— Agent Ratatouille"
    )
    agentmail.send_email(to=USER_EMAIL, subject=subject, body=body)
    logger.info("Email de confirmation envoyé : '%s'.", subject)

    return ReplyAction(
        action_type="validate",
        email_sent=True,
        supabase_updated=True,
        notes=f"Menu semaine du {draft.week_start_date} validé et email de confirmation envoyé.",
    )


def _handle_modification_fallback(
    draft: DraftMenu,
    classification: EmailClassification,
) -> ReplyAction:
    """
    Fallback 3A : logger la demande de modification, brouillon inchangé.

    Utilisé quand la régénération ciblée (3B-B) ne peut pas s'appliquer :
    slots non identifiables, LLM en échec, ou vérification post-génération échouée.
    """
    week_fr = week_date_fr(draft.week_start_date)

    # Résumé des changements demandés pour les logs
    changements = classification.requested_changes or [classification.summary]
    changements_str = " | ".join(changements)

    storage.add_menu_decision_for_week(
        draft.week_start_date,
        f"DEMANDE_MODIFICATION reçue (différée) : {changements_str}",
    )

    storage.add_workflow_log(
        _WORKFLOW_NAME,
        "modification_deferred",
        payload_json={
            "week_start_date": draft.week_start_date,
            "requested_changes": changements,
            "summary": classification.summary,
        },
        result_json={"action": "deferred"},
    )

    subject = f"Modification reçue — semaine du {week_fr}"
    body = (
        f"J'ai bien reçu ta demande de modification :\n\n"
        f"{classification.summary}\n\n"
        f"Je n'ai pas pu appliquer la modification automatiquement. "
        f"Le brouillon de la semaine du {week_fr} n'a pas été modifié.\n\n"
        "— Agent Ratatouille"
    )
    agentmail.send_email(to=USER_EMAIL, subject=subject, body=body)
    logger.info("Email de confirmation de modification différée envoyé.")

    return ReplyAction(
        action_type="log_modification",
        email_sent=True,
        supabase_updated=False,
        notes=f"Modification différée (fallback) : {changements_str[:80]}.",
    )


def handle_modification(
    draft: DraftMenu,
    classification: EmailClassification,
) -> ReplyAction:
    """
    DEMANDE_MODIFICATION (Palier 3B-B) : régénération ciblée du menu.

    Tente d'appliquer les changements demandés en ne touchant que les slots
    explicitement identifiés. Bascule sur le fallback 3A (log + email différé)
    si l'identification échoue, si le LLM produit un JSON invalide, ou si la
    vérification post-génération détecte des modifications non autorisées.
    """
    # Étape 1 : identifier les slots ciblés
    # On passe aussi classification.summary pour récupérer les mots-clés de créneau
    # (ex. "soir") que requested_changes aurait pu perdre lors de la classification.
    targeted_slots = identify_targeted_slots(
        classification.requested_changes, classification.summary
    )

    if not targeted_slots:
        logger.warning(
            "DEMANDE_MODIFICATION : slots non identifiables "
            "(requested_changes=%s, summary='%s') → fallback.",
            classification.requested_changes,
            classification.summary[:80],
        )
        return _handle_modification_fallback(draft, classification)

    logger.info("Slots ciblés identifiés : %s", sorted(targeted_slots))

    # Étape 2 : régénérer le menu via LLM (uniquement les slots ciblés)
    try:
        new_proposal = apply_menu_modification(
            draft,
            classification.requested_changes,
            targeted_slots,
        )
    except Exception as err:
        logger.warning("Régénération du menu échouée : %s → fallback.", err)
        return _handle_modification_fallback(draft, classification)

    # Étape 3 : vérifier que seuls les slots ciblés ont changé (et qu'au moins un a changé)
    # Garde-fou défensif : apply_menu_modification est censé garantir cela,
    # mais on conserve cette vérification pour éviter toute régression future.
    if not check_only_targeted_slots_changed(draft, new_proposal, targeted_slots):
        return _handle_modification_fallback(draft, classification)

    # Étape 4 : persister le brouillon modifié
    # Note : upsert_draft ne touche pas canteen_json (non inclus dans le payload)
    week_fr = week_date_fr(draft.week_start_date)
    new_draft = DraftMenu(
        week_start_date=draft.week_start_date,
        status="updated",
        menu_proposal=new_proposal,
        created_at=draft.created_at,
        updated_at=draft.updated_at,
    )
    storage.upsert_draft(new_draft)
    logger.info("Brouillon mis à jour dans Supabase (status='updated').")

    changements_str = " | ".join(
        classification.requested_changes or [classification.summary]
    )

    storage.add_menu_decision_for_week(
        draft.week_start_date,
        f"DEMANDE_MODIFICATION appliquée (3B-B) — slots : "
        f"{', '.join(sorted(targeted_slots))} : {changements_str[:80]}",
    )

    storage.add_workflow_log(
        _WORKFLOW_NAME,
        "modification_applied",
        payload_json={
            "week_start_date": draft.week_start_date,
            "targeted_slots": sorted(targeted_slots),
            "requested_changes": classification.requested_changes,
        },
        result_json={"status": "updated"},
    )

    # Étape 5 : envoyer l'email avec le menu modifié
    subject = f"Menu modifié — semaine du {week_fr}"
    body = format_modified_menu_body(draft, new_proposal, targeted_slots, week_fr)
    agentmail.send_email(to=USER_EMAIL, subject=subject, body=body)
    logger.info("Email avec le menu modifié envoyé : '%s'.", subject)

    return ReplyAction(
        action_type="apply_modification",
        email_sent=True,
        supabase_updated=True,
        notes=(
            f"Modification appliquée pour la semaine du {draft.week_start_date} "
            f"(slots : {', '.join(sorted(targeted_slots))})."
        ),
    )


def handle_canteen(
    draft: DraftMenu,
    classification: EmailClassification,
) -> ReplyAction:
    """INFO_CANTINE : stocker, détecter doublons et incohérences planning (3B-C), envoyer l'email."""
    week_fr = week_date_fr(draft.week_start_date)
    canteen_info = classification.canteen_info  # garanti dict non vide par main()

    # --- Étape 1 : Stocker l'info cantine (inchangé) ---
    storage.update_draft_canteen(draft.week_start_date, canteen_info)

    # --- Étape 2 : Séparer les infos cantine exploitables des incohérences planning ---
    # comparable_canteen : jours sans déjeuner maison prévu → comparer avec brouillon
    # schedule_conflicts : jours où un déjeuner maison existe déjà dans le brouillon
    comparable_canteen, schedule_conflicts = split_canteen_info_by_schedule(
        draft, canteen_info
    )

    if schedule_conflicts:
        logger.info(
            "%d incohérence(s) de planning cantine détectée(s) : %s",
            len(schedule_conflicts),
            schedule_conflicts,
        )

    # --- Étape 3 : Détecter les doublons sur les jours exploitables uniquement ---
    # Si comparable_canteen est vide → on n'appelle pas le LLM.
    # En cas d'échec LLM → fallback email simple (pas de plantage).
    conflict_report: CanteenConflictReport | None = None
    if comparable_canteen:
        try:
            conflict_report = detect_canteen_conflicts(draft, comparable_canteen)
        except Exception as err:
            logger.warning(
                "Détection de doublons cantine échouée (fallback email simple) : %s", err
            )

    has_conflicts = conflict_report is not None and conflict_report.has_conflicts
    conflict_count = len(conflict_report.conflicts) if conflict_report else 0
    schedule_conflict_count = len(schedule_conflicts)

    # --- Étape 4 : Logs Supabase ---
    jours_canteen = list(canteen_info.keys())
    decision_parts = [f"INFO_CANTINE stockée — jours : {jours_canteen}"]
    if has_conflicts:
        decision_parts.append(f"{conflict_count} doublon(s)")
    if schedule_conflicts:
        decision_parts.append(f"{schedule_conflict_count} incohérence(s) planning")
    storage.add_menu_decision_for_week(draft.week_start_date, " — ".join(decision_parts))

    storage.add_workflow_log(
        _WORKFLOW_NAME,
        "canteen_info_stored",
        payload_json={
            "week_start_date": draft.week_start_date,
            "canteen_info_keys": jours_canteen,
        },
        result_json={
            "action": "canteen_json_updated",
            "has_conflicts": has_conflicts,
            "conflict_count": conflict_count,
            "schedule_conflict_count": schedule_conflict_count,
        },
    )

    # --- Étape 5 : Construction de l'email ---
    subject = f"Info cantine reçue — semaine du {week_fr}"
    sections: list[str] = []

    # En-tête toujours présent
    sections.append(f"Information cantine bien reçue pour la semaine du {week_fr}.")

    # Section incohérences planning
    if schedule_conflicts:
        sc_lines = "\n".join(f"  • {c}" for c in schedule_conflicts)
        sections.append(
            "⚠️  À vérifier — certaines infos cantine semblent contradictoires avec le brouillon\n"
            "  (un déjeuner maison est déjà prévu ces jours-là) :\n"
            f"{sc_lines}"
        )

    # Section doublons (LLM)
    if has_conflicts and conflict_report is not None:
        doublon_lines = "\n".join(f"  • {c}" for c in conflict_report.conflicts)
        suggestion_lines = "\n".join(f"  • {s}" for s in conflict_report.suggestions)
        sections.append(
            "⚠️  Attention — doublon(s) détecté(s) avec le menu prévu :\n"
            f"{doublon_lines}\n\n"
            f"Suggestions de remplacement :\n"
            f"{suggestion_lines}"
        )

    # Rappel final si au moins un avertissement
    if has_conflicts or schedule_conflicts:
        sections.append(
            "Le menu n'a pas été modifié automatiquement.\n"
            "Réponds à cet email pour demander un changement si tu le souhaites."
        )

    sections.append("— Agent Ratatouille")
    body = "\n\n".join(sections)

    agentmail.send_email(to=USER_EMAIL, subject=subject, body=body)

    logger.info(
        "Info cantine traitée : %d doublon(s), %d incohérence(s) planning.",
        conflict_count,
        schedule_conflict_count,
    )

    return ReplyAction(
        action_type="store_canteen",
        email_sent=True,
        supabase_updated=True,
        notes=(
            f"Info cantine stockée — semaine du {draft.week_start_date} — "
            f"{conflict_count} doublon(s), {schedule_conflict_count} incohérence(s) planning."
        ),
    )


def handle_question(draft: DraftMenu) -> ReplyAction:
    """
    QUESTION_SIMPLE : rappeler le menu complet en attente.

    Correction volontairement minimale : on ne tente pas de répondre finement
    à la question avec un nouvel appel LLM. On renvoie simplement les repas
    du brouillon actif déjà chargé, sans modifier ce brouillon.
    """
    week_fr = week_date_fr(draft.week_start_date)

    storage.add_workflow_log(
        _WORKFLOW_NAME,
        "question_received",
        payload_json={"week_start_date": draft.week_start_date},
        result_json={"action": "pending_menu_reminder_sent"},
    )

    subject = f"Question — menu de la semaine du {week_fr}"
    body = format_pending_menu_reminder_body(draft, week_fr)
    agentmail.send_email(to=USER_EMAIL, subject=subject, body=body)
    logger.info("Email de rappel du menu envoyé (question simple, brouillon inchangé).")

    return ReplyAction(
        action_type="answer_question",
        email_sent=True,
        supabase_updated=False,
        notes="Question reçue — menu en attente rappelé, brouillon inchangé.",
    )


def handle_ambiguous(draft: DraftMenu, summary: str) -> ReplyAction:
    """
    AMBIGU (ou validation low-confidence) : demander une reformulation.
    Le brouillon n'est pas modifié.
    """
    week_fr = week_date_fr(draft.week_start_date)

    storage.add_workflow_log(
        _WORKFLOW_NAME,
        "ambiguous_message",
        payload_json={"week_start_date": draft.week_start_date, "summary": summary},
        result_json={"action": "clarification_requested"},
    )

    subject = f"Précision nécessaire — semaine du {week_fr}"
    body = (
        f"Ton message n'était pas complètement clair pour moi :\n\n"
        f"{summary}\n\n"
        "Peux-tu préciser s'il s'agit :\n"
        "- d'une validation (réponds \"ok\" ou \"validé\")\n"
        "- d'une demande de modification de repas\n"
        "- d'une information de cantine\n"
        "- d'une question sur le menu\n\n"
        f"Je n'ai pas modifié le brouillon de la semaine du {week_fr}.\n\n"
        "— Agent Ratatouille"
    )
    agentmail.send_email(to=USER_EMAIL, subject=subject, body=body)
    logger.info("Email de demande de clarification envoyé.")

    return ReplyAction(
        action_type="ask_clarification",
        email_sent=True,
        supabase_updated=False,
        notes=f"Message ambigu — clarification demandée : {summary[:80]}.",
    )
