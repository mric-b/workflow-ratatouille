"""
activities/llm_menu_modification.py — Modification ciblée d'un menu via Mistral.

Ce fichier contient uniquement l'appel LLM qui modifie un brouillon existant
selon une demande utilisateur.
"""

import json
import logging
from collections.abc import Iterable
from datetime import date

from mistralai.client import Mistral
from pydantic import BaseModel, field_validator

from src.activities.llm_client import _call_mistral
from src.activities.menu_rules_loader import load_menu_rules
from src.config import MISTRAL_API_KEY
from src.models import DraftMenu, JournalDecisionEntry, JournalOption, MenuProposal
from src.services.menu_slots import get_expected_slots

logger = logging.getLogger(__name__)

# Instruction ajoutée au system prompt pour les modifications ciblées.
# Le LLM choisit uniquement le contenu métier ; Python garantit la structure finale.
_MODIFICATION_INSTRUCTION = """

---
CONSIGNE SPÉCIALE — MODIFICATION CIBLÉE :
Tu ne dois PAS produire un MenuProposal complet.
Tu dois seulement proposer le ou les nouveaux plats demandés.
Le code Python appliquera ensuite la modification au brouillon existant.
---
"""


class TargetedMealReplacement(BaseModel):
    """
    Réponse minimale attendue du LLM pour une modification ciblée.

    Le LLM fournit seulement le slot et le nouveau plat. Il ne construit jamais
    le MenuProposal complet, car cette structure est garantie côté Python.
    """

    slot: str
    nouveau_plat: str

    @field_validator("slot", "nouveau_plat")
    @classmethod
    def must_not_be_empty(cls, value: str) -> str:
        """Refuse les champs vides, qui déclencheraient une modification inutile."""
        stripped = value.strip()
        if not stripped:
            raise ValueError("Le champ ne peut pas être vide.")
        return stripped


def _replacement_json_example() -> str:
    """Construit un exemple minimal avec un slot issu de la configuration."""
    return json.dumps(
        {
            "replacements": [
                {
                    "slot": get_expected_slots()[0],
                    "nouveau_plat": "omelette, riz et carottes",
                }
            ]
        },
        ensure_ascii=False,
        indent=2,
    )


def _build_modification_prompt(
    draft: DraftMenu,
    requested_changes: list[str],
    targeted_slots: set[str],
) -> str:
    """
    Construit le prompt utilisateur pour la modification ciblée d'un menu.

    Le prompt donne le contexte complet de la semaine, mais demande uniquement
    un JSON minimal avec le ou les nouveaux plats à appliquer.
    """
    targeted_lines: list[str] = []
    other_lines: list[str] = []
    for meal in draft.menu_proposal.menu_propose:
        line = f"- {meal.slot} : {meal.plat}"
        if meal.slot in targeted_slots:
            targeted_lines.append(line)
        else:
            other_lines.append(line)

    changes_lines = "\n".join(f"  - {c}" for c in requested_changes)

    return f"""MENU ACTUEL (semaine du {draft.week_start_date}) :

SLOT(S) À MODIFIER, AVEC ANCIEN PLAT :
{chr(10).join(targeted_lines)}

LES AUTRES REPAS À CONSERVER STRICTEMENT INCHANGÉS :
{chr(10).join(other_lines)}

DEMANDE UTILISATEUR :
{changes_lines}

TA TÂCHE :
- Propose uniquement le nouveau plat pour chaque slot ciblé.
- Ne renvoie pas le menu complet.
- Ne renvoie pas auto_evaluation.
- Ne renvoie pas journal_decisions.
- Utilise exactement le nom du slot ciblé.

FORMAT JSON OFFICIEL À RESPECTER :
{_replacement_json_example()}

Réponds UNIQUEMENT avec le JSON, sans markdown, sans texte avant ni après.
"""


def _parse_replacements(raw_json: str) -> list[TargetedMealReplacement]:
    """
    Parse la réponse minimale du LLM.

    Le prompt impose {"replacements": [...]}. Le parser tolère aussi les deux
    variantes simples observables avec les LLM : objet direct ou liste directe.
    """
    try:
        parsed = json.loads(raw_json)
    except json.JSONDecodeError as err:
        raise ValueError(f"JSON de remplacement invalide : {err}") from err

    if isinstance(parsed, dict) and "replacements" in parsed:
        raw_replacements = parsed["replacements"]
    elif isinstance(parsed, dict) and {"slot", "nouveau_plat"}.issubset(parsed):
        raw_replacements = [parsed]
    elif isinstance(parsed, list):
        raw_replacements = parsed
    else:
        raise ValueError(
            "La réponse doit contenir une clé 'replacements' ou un remplacement simple."
        )

    if not isinstance(raw_replacements, list):
        raise ValueError("La clé 'replacements' doit contenir une liste.")

    return [
        TargetedMealReplacement.model_validate(item)
        for item in raw_replacements
    ]


def _build_replacement_correction_prompt(invalid_json: str, error_message: str) -> str:
    """
    Construit un prompt de correction court pour le JSON minimal.

    On ne redemande jamais un MenuProposal complet : le retry corrige uniquement
    la forme attendue de replacements.
    """
    return f"""Le JSON suivant est invalide pour la modification ciblée.

ERREUR :
{error_message}

JSON INVALIDE :
{invalid_json}

Réponds uniquement avec ce format JSON exact :
{_replacement_json_example()}

Ne renvoie pas le menu complet, pas de markdown, pas de texte autour.
"""


def _build_decision_entry(
    slot: str,
    old_plat: str,
    new_plat: str,
    requested_changes: list[str],
) -> JournalDecisionEntry:
    """Construit une entrée journal_decisions valide sans solliciter le LLM."""
    trigger = " | ".join(requested_changes) if requested_changes else "demande utilisateur"
    return JournalDecisionEntry(
        date=date.today().isoformat(),
        declencheur=f"DEMANDE_MODIFICATION : {trigger}",
        observation=f"{slot} contenait « {old_plat} » et l'utilisateur a demandé un remplacement ciblé.",
        options_envisagees=[
            JournalOption(
                option=f"Garder {old_plat}",
                statut="rejeté",
                raison="L'utilisateur a explicitement demandé de remplacer ce plat.",
            ),
            JournalOption(
                option=f"Remplacer par {new_plat}",
                statut="retenu",
                raison="Le plat proposé respecte le créneau ciblé et le contexte de la semaine.",
            ),
        ],
        decision=f"Remplacement de {slot} par {new_plat}",
        type_sortie="agir",
        confiance="haute",
        apprentissage_mobilise=None,
    )


def apply_menu_modification(
    draft: DraftMenu,
    requested_changes: list[str],
    targeted_slots: Iterable[str],
) -> MenuProposal:
    """
    Modifie le brouillon selon les changements demandés, au minimum strict.

    Le LLM renvoie seulement les nouveaux plats. Python copie le brouillon
    existant, applique les remplacements ciblés et construit journal_decisions.

    Lève RuntimeError si la modification ne peut pas être appliquée
    (l'appelant conserve alors le fallback existant).
    """
    # Normalisation simple : l'appelant fournit aujourd'hui un set, mais accepter
    # tout Iterable évite une erreur fragile si le handler évolue vers une liste.
    targeted_slots = {slot.strip() for slot in targeted_slots if slot.strip()}

    logger.info(
        "Régénération ciblée du menu (semaine du %s) — %d changement(s) demandé(s).",
        draft.week_start_date,
        len(targeted_slots),
    )

    client = Mistral(api_key=MISTRAL_API_KEY)

    # Le système contient les règles complètes ; le prompt utilisateur contient
    # le menu complet et le format minimal officiel attendu.
    system_prompt = load_menu_rules() + _MODIFICATION_INSTRUCTION
    user_prompt = _build_modification_prompt(draft, requested_changes, targeted_slots)

    raw_json = _call_mistral(client, system_prompt, user_prompt)

    try:
        replacements = _parse_replacements(raw_json)
    except Exception as err:
        first_error = err
        logger.warning(
            "Première tentative de parsing du remplacement échouée : %s. "
            "Tentative de correction...",
            first_error,
        )
        correction_prompt = _build_replacement_correction_prompt(
            raw_json,
            str(first_error),
        )
        corrected_json = _call_mistral(client, system_prompt, correction_prompt)

        try:
            replacements = _parse_replacements(corrected_json)
        except Exception as second_error:
            raise RuntimeError(
                "Le LLM n'a pas réussi à produire un JSON minimal valide après "
                f"deux tentatives. Dernière erreur : {second_error}"
            ) from second_error

    replacements_by_slot = {replacement.slot: replacement for replacement in replacements}
    if len(replacements_by_slot) != len(replacements):
        raise RuntimeError("La réponse contient plusieurs remplacements pour le même slot.")

    received_slots = set(replacements_by_slot)
    missing_slots = targeted_slots - received_slots
    unexpected_slots = received_slots - targeted_slots
    if missing_slots or unexpected_slots:
        raise RuntimeError(
            "Les remplacements proposés ne correspondent pas exactement aux slots ciblés. "
            f"Attendu={sorted(targeted_slots)} ; reçu={sorted(received_slots)} ; "
            f"manquant={sorted(missing_slots)} ; hors_cible={sorted(unexpected_slots)}."
        )

    proposal = draft.menu_proposal.model_copy(deep=True)
    original_by_slot = {
        meal.slot: meal.plat for meal in draft.menu_proposal.menu_propose
    }

    decision_entries: list[JournalDecisionEntry] = []
    for meal in proposal.menu_propose:
        replacement = replacements_by_slot.get(meal.slot)
        if replacement is None:
            continue

        old_plat = original_by_slot[meal.slot]
        if replacement.nouveau_plat == old_plat:
            raise RuntimeError(
                f"Le remplacement proposé pour {meal.slot} est identique au plat actuel."
            )

        meal.plat = replacement.nouveau_plat
        decision_entries.append(
            _build_decision_entry(
                slot=meal.slot,
                old_plat=old_plat,
                new_plat=replacement.nouveau_plat,
                requested_changes=requested_changes,
            )
        )

    # Conserver l'historique existant et ajouter uniquement la décision appliquée.
    proposal.journal_decisions = proposal.journal_decisions + decision_entries

    logger.info("Menu modifié localement et validé avec succès.")
    return proposal
