"""
services/menu_generation.py — Génération d'un brouillon de menu.

Ce module prépare un DraftMenu complet, mais ne l'enregistre pas et n'envoie
aucun email. Cette séparation est volontaire :
- génération = produire le brouillon ;
- persistance = sauvegarder dans Supabase ;
- email = envoyer la proposition.

Ce découpage prépare la migration Mistral Workflows : le futur workflow pourra
afficher chaque étape séparément dans Mistral Studio.
"""

import logging
from datetime import date, datetime, timedelta
from pathlib import Path

from src.activities import supabase_storage as storage
from src.activities.llm import generate_menu
from src.models import DraftMenu

logger = logging.getLogger(__name__)

_DATA_DIR = Path(__file__).parent.parent.parent / "data"


def next_monday(today: date | None = None) -> date:
    """
    Retourne le lundi de la semaine prochaine.

    Si `today` n'est pas fourni, on utilise la date système. Ce calcul restera
    dans une activity lors de la migration Mistral Workflows, jamais directement
    dans le workflow.
    """
    reference_day = today or date.today()
    days_until_monday = (7 - reference_day.weekday()) % 7
    if days_until_monday == 0:
        days_until_monday = 7
    return reference_day + timedelta(days=days_until_monday)


def _load_menu_history() -> str:
    """Lit l'historique brut utilisé comme contexte par le LLM."""
    history_path = _DATA_DIR / "historique_menus.md"
    try:
        history = history_path.read_text(encoding="utf-8")
    except FileNotFoundError as err:
        raise RuntimeError("Fichier data/historique_menus.md introuvable.") from err

    logger.info("Historique chargé (%d caractères).", len(history))
    return history


def _log_auto_evaluation(draft: DraftMenu) -> None:
    """Logge l'auto-évaluation sans bloquer la génération."""
    criteria = {
        "variete": draft.menu_proposal.auto_evaluation.variete,
        "equilibre": draft.menu_proposal.auto_evaluation.equilibre,
        "simplicite": draft.menu_proposal.auto_evaluation.simplicite,
        "coherence_cantine": draft.menu_proposal.auto_evaluation.coherence_cantine,
    }

    for name, criterion in criteria.items():
        level = "OK" if criterion.score >= 3 else "ATTENTION"
        log = logger.info if criterion.score >= 3 else logger.warning
        log(
            "Auto-évaluation %s : %d/5 — %s (%s)",
            name,
            criterion.score,
            level,
            criterion.justification,
        )


def generate_menu_draft(
    trigger_source: str,
    requested_week: str | None = None,
    requested_changes: list[str] | None = None,
) -> DraftMenu:
    """
    Génère un brouillon complet sans sauvegarde ni email.

    Arguments :
        trigger_source     : origine métier ("email", "manual", "cron").
        requested_week     : date ISO du lundi demandé. Si absent, lundi suivant.
        requested_changes  : contraintes explicites de l'utilisateur
                             (ex. "menu sans pâtes").

    Retourne :
        DraftMenu avec status="ready_for_validation".

    Note de garde métier :
        Cette fonction ne vérifie pas si un brouillon actif existe déjà. Le
        garde métier doit être fait par l'appelant, notamment dans le handler
        `GENERATION_MENU` de `process_reply()` : si un brouillon actif existe,
        ne pas appeler cette fonction et répondre à l'utilisateur sans écraser
        le brouillon.
    """
    week_start_date = requested_week or next_monday().isoformat()
    constraints = requested_changes or []

    logger.info(
        "Préparation d'un brouillon de menu — semaine du %s, déclencheur=%s.",
        week_start_date,
        trigger_source,
    )

    history = _load_menu_history()
    learnings = storage.get_active_learnings()
    existing_draft = storage.get_active_draft()
    existing_draft_dict = existing_draft.model_dump() if existing_draft else None

    if existing_draft:
        logger.info(
            "Brouillon existant trouvé — semaine du %s (statut : %s).",
            existing_draft.week_start_date,
            existing_draft.status,
        )
    else:
        logger.info("Aucun brouillon actif — génération complète.")

    menu = generate_menu(
        historique=history,
        apprentissages=learnings,
        brouillon_existant=existing_draft_dict,
        week_start_date=week_start_date,
        trigger_source=trigger_source,
        generation_constraints=constraints,
    )

    now = datetime.now().isoformat()
    draft = DraftMenu(
        week_start_date=week_start_date,
        status="ready_for_validation",
        menu_proposal=menu,
        created_at=now,
        updated_at=now,
    )
    _log_auto_evaluation(draft)
    return draft
