"""
workflows/email_processing.py — Workflow Mistral lisible du traitement email.

Ce workflow ne contient aucune action concrète : pas d'appel LLM direct, pas de
Supabase, pas d'AgentMail, pas de lecture fichier et pas de date système.
Il orchestre uniquement des activities visibles dans Mistral Studio.
"""

from datetime import timedelta

import mistralai.workflows as workflows

from src.models import EmailWorkflowInput, EmailWorkflowResult, ReplyAction

# Les modules d'activities importent AgentMail, Supabase et les SDK réseau.
# Ils ne sont jamais exécutés dans le workflow lui-même, mais Temporal/Mistral
# les inspecte au chargement. Ce bloc évite que le sandbox analyse leurs imports
# non déterministes tout en gardant les actions concrètes dans les activities.
with workflows.workflow.unsafe.imports_passed_through():
    from src.activities.email_processing import (
        answer_question_activity,
        ask_clarification_activity,
        check_email_idempotency_activity,
        classify_email_activity,
        find_active_menu_activity,
        generate_menu_activity,
        mark_email_processed_activity,
        modify_menu_activity,
        notify_no_active_draft_activity,
        persist_learning_candidates_activity,
        refuse_duplicate_generation_activity,
        save_menu_draft_activity,
        send_menu_proposal_email_activity,
        store_canteen_activity,
        validate_menu_activity,
    )


@workflows.workflow.define(
    name="email_processing_workflow",
    workflow_display_name="EmailProcessingWorkflow",
    workflow_description="Traitement email Ratatouille découpé en étapes métier visibles.",
    execution_timeout=timedelta(minutes=30),
)
class EmailProcessingWorkflow:
    """Orchestre le traitement d'un email entrant sans appeler process_reply()."""

    @workflows.workflow.entrypoint
    async def run(self, params: EmailWorkflowInput) -> EmailWorkflowResult:
        """Exécute le flux email-first complet pour un message donné."""
        reply_text = params.reply_text.strip()
        message_id = params.message_id.strip()
        sender_email_hash = params.sender_email_hash.strip()

        if not reply_text:
            raise ValueError("reply_text est vide.")
        if not message_id:
            raise ValueError("message_id est vide.")
        if not sender_email_hash:
            raise ValueError("sender_email_hash est vide.")

        is_duplicate = await check_email_idempotency_activity(message_id)
        if is_duplicate:
            return EmailWorkflowResult(
                action_type="skip_duplicate",
                classification=None,
                email_sent=False,
                supabase_updated=False,
                notes=f"Email déjà traité (message_id : {message_id}).",
                processed=True,
            )

        draft = await find_active_menu_activity(sender_email_hash)
        classification_result = await classify_email_activity(reply_text, draft)
        if isinstance(classification_result, dict):
            return EmailWorkflowResult(
                action_type=classification_result["status"],
                classification=None,
                email_sent=False,
                supabase_updated=False,
                notes=classification_result["notes"],
                processed=False,
            )

        classification = classification_result
        effective_classification = classification.classification
        summary_for_ambiguous = classification.summary

        if (
            effective_classification == "VALIDATION_EXPLICITE"
            and classification.confidence < 4
        ):
            effective_classification = "AMBIGU"
            summary_for_ambiguous = (
                f"Possible validation mais message peu clair "
                f"(confidence {classification.confidence}/5) : {classification.summary}"
            )

        if (
            effective_classification == "INFO_CANTINE"
            and not classification.canteen_info
        ):
            effective_classification = "AMBIGU"
            summary_for_ambiguous = (
                "Information de cantine reçue mais les jours ou les plats ne sont "
                f"pas clairs : {classification.summary}"
            )

        if draft is None:
            if effective_classification == "GENERATION_MENU":
                generation_result = await generate_menu_activity(
                    classification.requested_changes
                )
                if isinstance(generation_result, dict):
                    return EmailWorkflowResult(
                        action_type=generation_result["status"],
                        classification=effective_classification,
                        email_sent=False,
                        supabase_updated=False,
                        notes=generation_result["notes"],
                        processed=False,
                    )

                generated_draft = generation_result
                await save_menu_draft_activity(generated_draft)
                await send_menu_proposal_email_activity(generated_draft)
                action = ReplyAction(
                    action_type="generate_menu",
                    email_sent=True,
                    supabase_updated=True,
                    notes=(
                        "Menu généré à la demande pour la semaine du "
                        f"{generated_draft.week_start_date}."
                    ),
                )
            else:
                action = await notify_no_active_draft_activity(
                    classification,
                    effective_classification,
                )

        elif effective_classification == "GENERATION_MENU":
            action = await refuse_duplicate_generation_activity(draft)

        elif effective_classification == "VALIDATION_EXPLICITE":
            action = await validate_menu_activity(draft)

        elif effective_classification == "DEMANDE_MODIFICATION":
            action = await modify_menu_activity(draft, classification)

        elif effective_classification == "INFO_CANTINE":
            action = await store_canteen_activity(draft, classification)

        elif effective_classification == "QUESTION_SIMPLE":
            action = await answer_question_activity(draft)

        else:
            action = await ask_clarification_activity(draft, summary_for_ambiguous)

        await persist_learning_candidates_activity(
            classification,
            effective_classification,
        )

        # Toujours en dernier : si une étape métier échoue avant, l'email reste
        # retraitable. Aucune activity ne doit être ajoutée après celle-ci.
        processed = await mark_email_processed_activity(
            message_id=message_id,
            sender_email_hash=sender_email_hash,
            classification=effective_classification,
            workflow_result=action.notes,
        )

        return EmailWorkflowResult(
            action_type=action.action_type,
            classification=effective_classification,
            email_sent=action.email_sent,
            supabase_updated=action.supabase_updated,
            notes=action.notes,
            processed=processed["processed"],
        )
