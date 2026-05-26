"""
activities/local_storage.py — Persistance locale dans local_state.json.

Au palier 1, tout l'état de l'agent est stocké dans un fichier JSON local.
Ce fichier est ignoré par git (données privées, jamais commitées).

Au palier 2, ce module sera remplacé par supabase_storage.py avec les mêmes
signatures de fonctions — le reste du code n'aura pas besoin de changer.

Structure du fichier local_state.json :
{
    "current_draft": { ... DraftMenu ... } ou null,
    "validated_menus": [ liste des menus validés ],
    "learnings": [ liste des apprentissages actifs ]
}
"""

import json
import logging
from pathlib import Path

from src.models import DraftMenu

logger = logging.getLogger(__name__)

# Chemin vers local_state.json à la racine du projet
# __file__ = ratatouille/src/activities/local_storage.py
# .parent.parent.parent = ratatouille/
_PROJECT_ROOT = Path(__file__).parent.parent.parent
_STATE_FILE = _PROJECT_ROOT / "local_state.json"


def _state_file_path() -> Path:
    """Retourne le chemin absolu vers local_state.json."""
    return _STATE_FILE


def load_state() -> dict:
    """
    Lit local_state.json et retourne son contenu.

    Si le fichier n'existe pas encore (premier lancement), retourne
    une structure vide mais valide pour ne pas casser le reste du code.
    """
    path = _state_file_path()

    if not path.exists():
        logger.info("Aucun fichier local_state.json trouvé — démarrage à zéro.")
        return {
            "current_draft": None,
            "validated_menus": [],
            "learnings": [],
        }

    with open(path, encoding="utf-8") as f:
        state = json.load(f)
        logger.info("État chargé depuis %s", path)
        return state


def save_state(state: dict) -> None:
    """
    Écrit l'état complet dans local_state.json.

    ensure_ascii=False permet de garder les accents lisibles dans le fichier.
    indent=2 rend le fichier lisible à l'œil nu.
    """
    path = _state_file_path()

    with open(path, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2, ensure_ascii=False)

    logger.info("État sauvegardé dans %s", path)


def get_active_draft() -> DraftMenu | None:
    """
    Retourne le brouillon de menu en cours, ou None s'il n'y en a pas.

    Un brouillon peut exister s'il a déjà été généré cette semaine
    (cas C du cron : brouillon complet à vérifier).
    """
    state = load_state()
    raw = state.get("current_draft")

    if raw is None:
        logger.info("Aucun brouillon existant.")
        return None

    draft = DraftMenu.model_validate(raw)
    logger.info("Brouillon existant chargé — semaine du %s (statut : %s)", draft.week_start_date, draft.status)
    return draft


def upsert_draft(draft: DraftMenu) -> None:
    """
    Crée ou met à jour le brouillon dans local_state.json.

    "Upsert" signifie "update or insert" : on écrase le brouillon précédent
    s'il existait, ou on en crée un nouveau.
    """
    state = load_state()

    # model_dump() convertit le modèle Pydantic en dict Python sérialisable en JSON
    state["current_draft"] = draft.model_dump()

    save_state(state)
    logger.info("Brouillon sauvegardé — semaine du %s (statut : %s)", draft.week_start_date, draft.status)


def get_active_learnings() -> list:
    """
    Retourne les apprentissages actifs (non expirés).

    Au palier 1 : retourne toujours une liste vide.
    Au palier 2, cette fonction lira les apprentissages depuis Supabase
    et filtrera ceux dont la date d'expiration est dépassée.
    """
    # Palier 1 : pas encore de gestion des apprentissages en JSON local
    return []


def get_recent_validated_menus(limit: int = 8) -> list:
    """
    Retourne les N derniers menus validés (pour éviter les répétitions).

    Au palier 1 : retourne toujours une liste vide (pas encore de validation).
    Au palier 2, cette fonction lira l'historique depuis Supabase.
    """
    # Palier 1 : pas encore de menus validés en base locale
    return []
