"""
activities/supabase_storage.py — Persistance dans Supabase PostgreSQL (Palier 2+).

Remplace local_storage.py à partir du Palier 2.
Les signatures de fonctions sont identiques à local_storage.py pour que
le workflow n'ait besoin que de changer le module importé, pas sa logique.

Fonctions implémentées au Palier 2 (le minimum pour faire tourner le workflow) :
    - get_active_draft()            → lit le brouillon en cours
    - upsert_draft(draft)           → crée ou met à jour le brouillon
    - get_active_learnings()        → lit les apprentissages non expirés
    - get_recent_validated_menus()  → lit l'historique des menus validés

Fonctions à implémenter au Palier 3 (quand le webhook entrant sera actif) :
    - validate_draft_menu()
    - has_processed_email() / mark_email_processed()
    - upsert_learning()
    - add_menu_decision()
    - add_workflow_log()

Mapping DraftMenu ↔ table menus :
    DraftMenu.week_start_date           → menus.week_start_date
    DraftMenu.status                    → menus.status
    DraftMenu.menu_proposal.menu_propose          → menus.menu_json
    DraftMenu.menu_proposal.auto_evaluation       → menus.auto_evaluation_json
    DraftMenu.menu_proposal.journal_decisions     → menus.journal_decisions_json
    DraftMenu.menu_proposal.inspirations_externes → menus.inspirations_json
    (created_at et updated_at gérés par la base via DEFAULT et trigger)

Note : local_storage.py est conservé intact comme référence/fallback.
"""

import logging
from datetime import date, datetime, timezone

from supabase import create_client, Client

from src.config import SUPABASE_URL, SUPABASE_SERVICE_ROLE_KEY
from src.models import DraftMenu, MenuProposal

logger = logging.getLogger(__name__)

# Client Supabase unique pour tout le module.
# Initialisé au chargement — si SUPABASE_URL ou SUPABASE_SERVICE_ROLE_KEY
# sont absents, src/config.py plante avec un message clair avant d'arriver ici.
_client: Client = create_client(SUPABASE_URL, SUPABASE_SERVICE_ROLE_KEY)

# Liste explicite des statuts "brouillon actif" (tout sauf 'validated')
_ACTIVE_STATUSES = ["draft", "updated", "ready_for_validation"]


# -----------------------------------------------------------------------
# Helpers privés — conversion DraftMenu ↔ dict Supabase
# -----------------------------------------------------------------------

def _draft_to_db_payload(draft: DraftMenu) -> dict:
    """
    Convertit un DraftMenu Pydantic en dict prêt pour Supabase.

    On éclate menu_proposal en 4 colonnes JSONB distinctes,
    comme défini dans schema.sql section "TABLE : menus".
    created_at et updated_at ne sont pas inclus :
    - à l'INSERT, la base utilise DEFAULT now()
    - à l'UPDATE, le trigger trg_menus_updated_at met à jour updated_at
    """
    proposal = draft.menu_proposal
    return {
        "week_start_date": draft.week_start_date,
        "status": draft.status,
        # Les repas de la semaine configurée (list[MealSlot])
        "menu_json": [slot.model_dump() for slot in proposal.menu_propose],
        # Auto-évaluation sur 4 critères (AutoEvaluation)
        "auto_evaluation_json": proposal.auto_evaluation.model_dump(),
        # Journal des arbitrages non triviaux (list[JournalDecisionEntry])
        "journal_decisions_json": [entry.model_dump() for entry in proposal.journal_decisions],
        # Sources externes utilisées (list[str], ex. ["aucune"])
        "inspirations_json": proposal.inspirations_externes,
    }


def _row_to_draft(row: dict) -> DraftMenu:
    """
    Reconstruit un DraftMenu Pydantic depuis une ligne Supabase.

    Pydantic valide la structure au passage : si les colonnes JSONB
    contiennent des données malformées, une ValidationError est levée ici.
    Les timestamps viennent de la base (ISO 8601 avec fuseau horaire).
    """
    # Réassemblage de MenuProposal depuis les 4 colonnes JSONB
    menu_proposal = MenuProposal(
        menu_propose=row["menu_json"],
        auto_evaluation=row["auto_evaluation_json"],
        journal_decisions=row["journal_decisions_json"],
        inspirations_externes=row["inspirations_json"],
    )
    return DraftMenu(
        week_start_date=str(row["week_start_date"]),
        status=row["status"],
        menu_proposal=menu_proposal,
        # La base renvoie les timestamps en ISO 8601 ; str() garantit le type attendu
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
    )


# -----------------------------------------------------------------------
# Fonctions publiques — même interface que local_storage.py
# -----------------------------------------------------------------------

def get_active_draft() -> DraftMenu | None:
    """
    Retourne le brouillon de menu en cours, ou None s'il n'y en a pas.

    "En cours" = status dans ('draft', 'updated', 'ready_for_validation').
    On prend le plus récent au cas où la contrainte SQL partielle
    uniq_active_draft_per_week aurait laissé passer un doublon.
    """
    try:
        response = (
            _client.table("menus")
            .select("*")
            .in_("status", _ACTIVE_STATUSES)
            .order("updated_at", desc=True)
            .limit(1)
            .execute()
        )
    except Exception as err:
        raise RuntimeError(
            f"Impossible de lire le brouillon actif depuis Supabase : {err}\n"
            "→ Vérifier SUPABASE_URL et SUPABASE_SERVICE_ROLE_KEY dans .env, "
            "et que la table 'menus' existe (exécuter schema.sql si ce n'est pas fait)."
        ) from err

    if not response.data:
        logger.info("Aucun brouillon actif trouvé dans Supabase.")
        return None

    draft = _row_to_draft(response.data[0])
    logger.info(
        "Brouillon existant chargé depuis Supabase — semaine du %s (statut : %s)",
        draft.week_start_date,
        draft.status,
    )
    return draft


def upsert_draft(draft: DraftMenu) -> None:
    """
    Crée ou met à jour le brouillon dans Supabase.

    Logique explicite "chercher puis insérer ou mettre à jour" :
        1. Chercher un menu actif pour la même week_start_date
        2. Si trouvé → UPDATE par id (updated_at mis à jour par le trigger SQL)
        3. Si non trouvé → INSERT (created_at et updated_at gérés par la base)

    La contrainte SQL uniq_active_draft_per_week dans schema.sql sert
    de filet de sécurité supplémentaire côté base de données.
    """
    payload = _draft_to_db_payload(draft)

    # Étape 1 : chercher un brouillon actif existant pour cette semaine
    try:
        existing = (
            _client.table("menus")
            .select("id")
            .eq("week_start_date", draft.week_start_date)
            .in_("status", _ACTIVE_STATUSES)
            .execute()
        )
    except Exception as err:
        raise RuntimeError(
            f"Impossible de vérifier l'existence d'un brouillon pour la semaine "
            f"du {draft.week_start_date} dans Supabase : {err}\n"
            "→ Vérifier SUPABASE_URL, SUPABASE_SERVICE_ROLE_KEY, et la table 'menus'."
        ) from err

    if existing.data:
        # Étape 2 : brouillon trouvé → UPDATE par id
        # On ne touche pas created_at ; updated_at est géré par le trigger
        menu_id = existing.data[0]["id"]
        try:
            _client.table("menus").update(payload).eq("id", menu_id).execute()
        except Exception as err:
            raise RuntimeError(
                f"Impossible de mettre à jour le brouillon (id={menu_id}) dans Supabase : {err}"
            ) from err
        logger.info(
            "Brouillon mis à jour dans Supabase — semaine du %s (statut : %s, id : %s)",
            draft.week_start_date,
            draft.status,
            menu_id,
        )
    else:
        # Étape 3 : pas de brouillon existant → INSERT
        try:
            _client.table("menus").insert(payload).execute()
        except Exception as err:
            raise RuntimeError(
                f"Impossible d'insérer le brouillon dans Supabase pour la semaine "
                f"du {draft.week_start_date} : {err}\n"
                "→ Vérifier que schema.sql a été exécuté dans Supabase."
            ) from err
        logger.info(
            "Brouillon inséré dans Supabase — semaine du %s (statut : %s)",
            draft.week_start_date,
            draft.status,
        )


def get_active_learnings() -> list:
    """
    Retourne les apprentissages actifs non expirés depuis Supabase.

    Filtres :
        - active = true           (non désactivé manuellement)
        - expires_at IS NULL      (apprentissage permanent)
          OU expires_at >= today  (pas encore expiré)

    Retourne une liste de dicts bruts (le modèle Pydantic LearningEntry
    sera créé au Palier 3 quand on écrira aussi dans cette table).
    Retourne [] si la table est vide — cas normal au Palier 2.
    """
    today = date.today().isoformat()  # ex. "2026-05-23"

    try:
        # .or_() accepte la syntaxe PostgREST : "col.op.val,col.op.val"
        # "is.null" cible les valeurs NULL ; "gte.<date>" filtre les non-expirés
        response = (
            _client.table("learnings")
            .select("*")
            .eq("active", True)
            .or_(f"expires_at.is.null,expires_at.gte.{today}")
            .order("updated_at", desc=True)
            .execute()
        )
    except Exception as err:
        raise RuntimeError(
            f"Impossible de lire les apprentissages actifs depuis Supabase : {err}\n"
            "→ Vérifier que la table 'learnings' existe (exécuter schema.sql)."
        ) from err

    learnings = response.data or []
    logger.info(
        "Apprentissages actifs chargés depuis Supabase : %d entrée(s).", len(learnings)
    )
    return learnings


# -----------------------------------------------------------------------
# Helper privé — résolution d'id par week_start_date
# -----------------------------------------------------------------------

def _get_active_menu_id(week_start_date: str) -> str:
    """
    Retourne l'id Supabase du brouillon actif pour une semaine donnée.

    "Actif" = status dans ('draft', 'updated', 'ready_for_validation').
    Lève RuntimeError si aucun brouillon actif n'est trouvé pour cette semaine.

    Utilisé par validate_draft_menu et add_menu_decision_for_week qui ont besoin
    de l'id mais ne reçoivent pas de DraftMenu (qui ne porte pas l'id Supabase).
    """
    try:
        response = (
            _client.table("menus")
            .select("id")
            .eq("week_start_date", week_start_date)
            .in_("status", _ACTIVE_STATUSES)
            .limit(1)
            .execute()
        )
    except Exception as err:
        raise RuntimeError(
            f"Impossible de résoudre l'id du brouillon actif pour la semaine "
            f"du {week_start_date} : {err}"
        ) from err

    if not response.data:
        raise RuntimeError(
            f"Aucun brouillon actif trouvé pour la semaine du {week_start_date}.\n"
            "→ Lance d'abord : uv run python -m src.palier1_friday_menu"
        )

    return response.data[0]["id"]


# -----------------------------------------------------------------------
# Fonctions Palier 3 — traitement des réponses email
# -----------------------------------------------------------------------

def validate_draft_menu(week_start_date: str) -> None:
    """
    Passe le brouillon actif de la semaine à status='validated' et renseigne validated_at.

    Logique :
        1. Résoudre l'id via _get_active_menu_id (cherche dans les statuts actifs).
        2. UPDATE menus SET status='validated', validated_at=now() WHERE id=?

    On passe par l'id explicite pour ne pas heurter la contrainte SQL
    uniq_active_draft_per_week (qui n'indexe que les statuts actifs —
    une fois mis à 'validated', la ligne n'est plus dans la contrainte).

    Lève RuntimeError si aucun brouillon actif n'existe pour cette semaine.
    """
    menu_id = _get_active_menu_id(week_start_date)

    validated_at = datetime.now(timezone.utc).isoformat()

    try:
        _client.table("menus").update({
            "status": "validated",
            "validated_at": validated_at,
        }).eq("id", menu_id).execute()
    except Exception as err:
        raise RuntimeError(
            f"Impossible de valider le menu (id={menu_id}) pour la semaine "
            f"du {week_start_date} dans Supabase : {err}"
        ) from err

    logger.info(
        "Menu validé dans Supabase — semaine du %s (id : %s).",
        week_start_date,
        menu_id,
    )


def update_draft_canteen(week_start_date: str, canteen_info: dict) -> None:
    """
    Met à jour menus.canteen_json sur le brouillon actif de la semaine.

    Le statut du menu ne change pas : l'info cantine n'est pas une validation.
    Le champ canteen_json est défini dans schema.sql comme JSONB nullable.

    Lève RuntimeError si aucun brouillon actif n'existe pour cette semaine.
    """
    menu_id = _get_active_menu_id(week_start_date)

    try:
        _client.table("menus").update({
            "canteen_json": canteen_info,
        }).eq("id", menu_id).execute()
    except Exception as err:
        raise RuntimeError(
            f"Impossible de mettre à jour canteen_json (id={menu_id}) pour la semaine "
            f"du {week_start_date} dans Supabase : {err}"
        ) from err

    logger.info(
        "Info cantine stockée dans Supabase — semaine du %s (jours : %s).",
        week_start_date,
        list(canteen_info.keys()),
    )


def add_menu_decision_for_week(week_start_date: str, decision_text: str) -> None:
    """
    Ajoute une ligne dans menu_decisions pour tracer une décision liée au menu actif.

    Recherche le menu par week_start_date parmi TOUS les statuts (pas seulement actifs)
    pour fonctionner aussi après validation (validate_draft_menu → status='validated').
    Prend le menu le plus récemment mis à jour pour cette semaine.

    Lève RuntimeError si aucun menu n'existe pour cette semaine.
    """
    try:
        response = (
            _client.table("menus")
            .select("id")
            .eq("week_start_date", week_start_date)
            .order("updated_at", desc=True)
            .limit(1)
            .execute()
        )
    except Exception as err:
        raise RuntimeError(
            f"Impossible de trouver un menu pour la semaine du {week_start_date} : {err}"
        ) from err

    if not response.data:
        raise RuntimeError(
            f"Aucun menu trouvé pour la semaine du {week_start_date} dans Supabase.\n"
            "→ Lance d'abord : uv run python -m src.palier1_friday_menu"
        )

    menu_id = response.data[0]["id"]

    try:
        _client.table("menu_decisions").insert({
            "menu_id": menu_id,
            "decision_text": decision_text,
        }).execute()
    except Exception as err:
        raise RuntimeError(
            f"Impossible d'insérer dans menu_decisions pour le menu {menu_id} : {err}"
        ) from err

    logger.info(
        "Décision tracée dans menu_decisions — semaine du %s : %s",
        week_start_date,
        decision_text[:80],
    )


def has_processed_email(message_id: str) -> bool:
    """
    Retourne True si ce message_id a déjà été traité (idempotence).

    Consulte la table processed_emails avant tout traitement d'un email.
    Un email déjà traité ne doit jamais être retraité (CONTEXT.md §10).
    """
    try:
        response = (
            _client.table("processed_emails")
            .select("id")
            .eq("message_id", message_id)
            .limit(1)
            .execute()
        )
    except Exception as err:
        raise RuntimeError(
            f"Impossible de vérifier processed_emails pour message_id={message_id} : {err}"
        ) from err

    return len(response.data) > 0


def mark_email_processed(
    message_id: str,
    sender_email_hash: str,
    classification: str,
    workflow_result: str,
) -> None:
    """
    Marque un email comme traité dans processed_emails.

    Doit être appelé EN DERNIER dans le workflow, après le succès de toutes les
    autres étapes. Si une erreur survient avant, l'email peut être retraité
    (comportement intentionnel — idempotence en cas d'échec partiel).

    Lève RuntimeError si le message_id existe déjà (contrainte UNIQUE en base).
    """
    try:
        _client.table("processed_emails").insert({
            "message_id": message_id,
            "sender_email_hash": sender_email_hash,
            "classification": classification,
            "workflow_result": workflow_result,
        }).execute()
    except Exception as err:
        raise RuntimeError(
            f"Impossible d'insérer dans processed_emails pour message_id={message_id} : {err}\n"
            "→ Si message_id déjà présent, c'est un doublon inattendu (a dû passer has_processed_email)."
        ) from err

    logger.info(
        "Email marqué comme traité dans processed_emails — message_id : %s, classification : %s.",
        message_id,
        classification,
    )


def add_workflow_log(
    workflow_name: str,
    event_type: str,
    payload_json: dict | None = None,
    result_json: dict | None = None,
) -> None:
    """
    Enregistre un événement technique dans workflow_logs (debug et monitoring).

    Ne lève pas d'exception si l'insertion échoue : les logs sont non critiques,
    on ne veut pas interrompre le workflow principal pour un log raté.
    """
    try:
        _client.table("workflow_logs").insert({
            "workflow_name": workflow_name,
            "event_type": event_type,
            "payload_json": payload_json,
            "result_json": result_json,
        }).execute()
    except Exception as err:
        # Log dégradé : on signale l'échec mais on n'interrompt pas le workflow
        logger.warning(
            "Impossible d'écrire dans workflow_logs (événement : %s / %s) : %s",
            workflow_name,
            event_type,
            err,
        )


def insert_learning(learning_text: str, source: str) -> None:
    """
    Insère un signal d'apprentissage dans la table learnings.
    Pas de dédoublonnage au Palier 3B-A : insertion directe.

    Champs remplis :
        learning    = learning_text
        strength    = 'faible'
        occurrences = 1
        source      = source
        active      = true

    Colonnes nullable laissées à null : observation, scope, expires_at.
    """
    try:
        _client.table("learnings").insert({
            "learning": learning_text,
            "strength": "faible",
            "occurrences": 1,
            "source": source,
            "active": True,
        }).execute()
    except Exception as err:
        raise RuntimeError(
            f"Impossible d'insérer dans learnings "
            f"({len(learning_text)} caractères, source : '{source}') : {err}"
        ) from err

    logger.info(
        "Apprentissage inséré dans learnings : %d caractères (source : %s).",
        len(learning_text),
        source,
    )


def get_recent_validated_menus(limit: int = 8) -> list:
    """
    Retourne les N derniers menus validés depuis Supabase.

    Utilisé comme historique pour éviter les répétitions lors de la génération.
    Les menus validés ont validated_at NOT NULL (garanti par la contrainte SQL
    chk_validated_at_coherence dans schema.sql).
    Retourne [] si aucun menu n'est encore validé — cas normal au Palier 2.
    """
    try:
        response = (
            _client.table("menus")
            .select("*")
            .eq("status", "validated")
            .order("validated_at", desc=True)
            .limit(limit)
            .execute()
        )
    except Exception as err:
        raise RuntimeError(
            f"Impossible de lire les menus validés depuis Supabase : {err}\n"
            "→ Vérifier que la table 'menus' existe (exécuter schema.sql)."
        ) from err

    menus = response.data or []
    logger.info(
        "Menus validés récents chargés depuis Supabase : %d entrée(s).", len(menus)
    )
    return menus
