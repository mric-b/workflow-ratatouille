"""
activities/menu_rules_loader.py — Chargement des règles métier de menu.

MENU_RULES.md est la source de vérité métier pour la génération et la
modification de menus. Ce module centralise sa lecture avec un cache simple.
"""

import logging
from pathlib import Path

logger = logging.getLogger(__name__)

# Cache module-level pour éviter de relire MENU_RULES.md à chaque appel
_menu_rules_cache: str | None = None

# Chemin vers le dossier data/ à la racine du projet
# __file__ = ratatouille/src/activities/menu_rules_loader.py
# .parent.parent.parent = ratatouille/
_DATA_DIR = Path(__file__).parent.parent.parent / "data"


def load_menu_rules() -> str:
    """
    Lit MENU_RULES.md une seule fois et met le contenu en cache.

    MENU_RULES.md est injecté comme prompt système dans les appels liés au menu.
    C'est la source de vérité métier — on ne le modifie jamais.
    """
    global _menu_rules_cache

    if _menu_rules_cache is None:
        rules_path = _DATA_DIR / "MENU_RULES.md"
        _menu_rules_cache = rules_path.read_text(encoding="utf-8")
        logger.info("MENU_RULES.md chargé (%d caractères).", len(_menu_rules_cache))

    return _menu_rules_cache
