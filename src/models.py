"""
models.py — Modèles de données Pydantic pour Ratatouille.

Ces modèles définissent la structure exacte des données échangées avec le LLM Mistral
et stockées dans local_state.json (palier 1) ou Supabase (palier 2+).

Pydantic est une bibliothèque qui permet de définir des structures de données avec
vérification automatique : si le LLM renvoie un JSON mal formé, Pydantic le détecte
immédiatement avec un message d'erreur clair.
"""

from typing import Literal

from pydantic import BaseModel, Field, field_validator

from src.services.menu_slots import get_expected_slot_count, get_expected_slots


class MealSlot(BaseModel):
    """Un repas : un créneau configuré et un plat."""

    slot: str   # ex. créneau jour + repas
    plat: str   # ex. "gratin de pommes de terre"

    @field_validator("slot")
    @classmethod
    def normalize_slot(cls, value: str) -> str:
        """Normalise la casse pour comparer les créneaux de façon stable."""
        return value.strip().lower()


class AutoEvaluationCriterion(BaseModel):
    """Un critère d'auto-évaluation noté de 1 à 5 avec une phrase de justification."""

    # ge=1 et le=5 : Pydantic rejette toute valeur hors de cet intervalle
    score: int = Field(ge=1, le=5)
    justification: str


class AutoEvaluation(BaseModel):
    """
    Auto-évaluation du menu sur 4 critères (MENU_RULES section 15).

    Le LLM doit évaluer lui-même sa proposition avant de la soumettre.
    Si un critère est inférieur à 3, le LLM doit réviser mentalement avant d'envoyer.
    """

    # Diversité des féculents, légumes et types de plats sur la semaine
    variete: AutoEvaluationCriterion

    # Cohérence déjeuners protéinés / dîners simples mais complets
    equilibre: AutoEvaluationCriterion

    # Intitulés courts, plats faciles, niveau adapté aux enfants
    simplicite: AutoEvaluationCriterion

    # Absence de doublon ou forte proximité avec la cantine connue
    coherence_cantine: AutoEvaluationCriterion


class JournalOption(BaseModel):
    """
    Une option envisagée par l'agent lors d'un arbitrage.
    Format défini dans MENU_RULES section 14.4.
    """

    option: str
    # Literal restreint les valeurs acceptées : toute autre chaîne lève une erreur Pydantic
    statut: Literal["retenu", "rejeté"]
    raison: str


class JournalDecisionEntry(BaseModel):
    """
    Une entrée dans le journal de décisions de l'agent.
    Fidèle au format structurel de MENU_RULES section 14.4.

    Ce journal trace les arbitrages non triviaux : choix entre plusieurs options,
    rejet d'une inspiration, conflit avec un apprentissage, etc.
    """

    date: str                                # ex. "2026-05-23"
    declencheur: str                         # ce qui a déclenché la décision
    observation: str                         # ce que l'agent a observé
    options_envisagees: list[JournalOption]  # les options considérées
    decision: str                            # la décision retenue

    # Trois issues possibles, définies dans MENU_RULES section 14.2
    type_sortie: Literal["agir", "proposer_a_l_utilisateur", "ne_rien_faire"]

    # Niveau de confiance de l'agent dans sa décision
    confiance: Literal["haute", "moyenne", "faible"]

    apprentissage_mobilise: str | None       # id de l'apprentissage mobilisé, ou null


class MenuProposal(BaseModel):
    """
    La proposition complète de menu générée par le LLM.

    Contient tous les repas configurés dans l'ordre canonique, l'auto-évaluation sur 4 critères,
    le journal des décisions importantes et les inspirations externes utilisées.
    """

    # Les repas de la semaine, dans l'ordre exact défini par data/menu_slots.json
    menu_propose: list[MealSlot]

    # Auto-évaluation interne du LLM (non envoyée dans l'email)
    auto_evaluation: AutoEvaluation

    # Journal des arbitrages importants (non envoyé dans l'email)
    journal_decisions: list[JournalDecisionEntry]

    # Sources externes utilisées ("aucune" au palier 1, pas de scraping)
    inspirations_externes: list[str]

    @field_validator("menu_propose")
    @classmethod
    def must_have_expected_ordered_meals(cls, v: list[MealSlot]) -> list[MealSlot]:
        """Vérifie que le LLM a proposé les créneaux configurés, dans l'ordre."""
        expected_slots = get_expected_slots()
        expected_count = get_expected_slot_count()
        if len(v) != expected_count:
            raise ValueError(
                f"Le menu doit contenir exactement {expected_count} repas, "
                f"mais {len(v)} ont été fournis."
            )
        for i, (meal, expected_slot) in enumerate(zip(v, expected_slots)):
            if meal.slot != expected_slot:
                raise ValueError(
                    f"Créneau {i + 1} invalide : attendu '{expected_slot}', reçu '{meal.slot}'."
                )
        return v

    @field_validator("inspirations_externes")
    @classmethod
    def must_be_aucune_at_palier1(cls, v: list[str]) -> list[str]:
        """
        Au palier 1 (pas de scraping), la liste doit valoir exactement ["aucune"].
        Ce validateur sera assoupli au palier 2 quand le scraping 
        sera activé.
        """
        if v != ["aucune"]:
            raise ValueError(
                f"inspirations_externes doit valoir [\"aucune\"] au palier 1, reçu : {v}."
            )
        return v


class EmailClassification(BaseModel):
    """
    Résultat de la classification par Mistral d'une réponse email utilisateur.

    Le LLM classe le message dans l'une des 6 catégories définies dans EMAIL_WORKFLOW.md,
    extrait les informations structurées pertinentes (changements demandés, info cantine),
    et signale si une réponse email est nécessaire.

    Note Palier 3A : learning_candidates est extrait mais non persisté en base.
    """

    # La catégorie du message — valeurs définies dans EMAIL_WORKFLOW.md
    classification: Literal[
        "GENERATION_MENU",
        "VALIDATION_EXPLICITE",
        "DEMANDE_MODIFICATION",
        "INFO_CANTINE",
        "QUESTION_SIMPLE",
        "AMBIGU",
    ]

    # Niveau de confiance du LLM dans sa classification (1 = très incertain, 5 = certain)
    confidence: int = Field(ge=1, le=5)

    # Résumé en une phrase du message reçu (utilisé dans les emails de réponse)
    summary: str

    # Liste des changements demandés — rempli uniquement pour DEMANDE_MODIFICATION
    # Le validator ci-dessous normalise les formats alternatifs renvoyés par le LLM.
    requested_changes: list[str] = Field(default_factory=list)

    # Info cantine extraite sous forme {jour: menu} — rempli uniquement pour INFO_CANTINE
    # Exemple : {"lundi": "poulet rôti", "mardi": "pizza"}
    canteen_info: dict | None = None

    # Signaux de préférence détectés — extraits pour le Palier 3B, non persistés au 3A
    learning_candidates: list[str] = Field(default_factory=list)

    # Hint LLM : l'agent doit-il envoyer un email en retour ?
    response_needed: bool

    @field_validator("requested_changes", mode="before")
    @classmethod
    def normalize_requested_changes(cls, v: object) -> list[str]:
        """
        Normalise requested_changes quelle que soit la forme renvoyée par le LLM.

        Le LLM peut produire :
          - list[str]  → inchangé (cas normal)
          - list[dict] → chaque dict est converti en phrase lisible
          - str        → encapsulé dans une liste
          - null/None  → liste vide
        """
        if v is None:
            return []
        if isinstance(v, str):
            return [v]
        if isinstance(v, list):
            result: list[str] = []
            for item in v:
                if isinstance(item, str):
                    result.append(item)
                elif isinstance(item, dict):
                    # Tente d'assembler les clés courantes en une phrase lisible.
                    # Ordre de priorité : jour/créneau → repas → changement demandé
                    parts: list[str] = []
                    for key in ("day", "slot", "jour", "meal", "plat", "change", "action", "description"):
                        val = item.get(key)
                        if val:
                            parts.append(str(val))
                    result.append(" : ".join(parts) if parts else str(item))
            return result
        return []


class ReplyAction(BaseModel):
    """
    Action effectuée par le script palier3_process_reply après classification.

    Sert d'objet de retour structuré pour les logs et la trace dans workflow_logs.
    """

    # Ce que le script a décidé de faire
    action_type: Literal[
        "validate",           # VALIDATION_EXPLICITE confirmée : menu passé à 'validated'
        "apply_modification", # DEMANDE_MODIFICATION appliquée : brouillon mis à jour (3B-B)
        "log_modification",   # DEMANDE_MODIFICATION : loggée, brouillon inchangé (fallback)
        "store_canteen",      # INFO_CANTINE : stockée dans canteen_json
        "answer_question",    # QUESTION_SIMPLE : email neutre envoyé
        "generate_menu",                 # GENERATION_MENU : brouillon créé et proposition envoyée
        "skip_generation_active_draft",  # GENERATION_MENU : brouillon actif, génération refusée
        "ask_clarification",             # AMBIGU ou validation low-confidence : demande de reformulation
        "notify_no_active_draft",         # Réponse reçue sans brouillon actif exploitable
        "skip_duplicate",     # Email déjà traité (idempotence)
    ]

    email_sent: bool       # True si un email de confirmation a été envoyé
    supabase_updated: bool # True si la table menus a été modifiée
    notes: str             # Explication courte (1 phrase) pour les logs


class DraftMenu(BaseModel):
    """
    Le brouillon de menu tel qu'il est persisté dans local_state.json.

    Au palier 1, le statut est toujours "ready_for_validation" après génération.
    Au palier 3, ce brouillon sera lu par EmailProcessingWorkflow pour validation.
    """

    # Date du lundi de la semaine concernée, au format ISO (ex. "2026-05-25")
    week_start_date: str

    # Statut du brouillon, limité aux valeurs définies dans le BRIEF
    status: Literal["draft", "updated", "ready_for_validation", "validated"]

    # La proposition complète générée par le LLM
    menu_proposal: MenuProposal

    # Timestamps ISO pour traçabilité
    created_at: str
    updated_at: str


class CanteenConflictReport(BaseModel):
    """
    Résultat de la détection de doublons entre le brouillon et le menu cantine.

    Le LLM compare les infos cantine exploitables avec tous les repas du brouillon
    de la semaine. Si un doublon est détecté (même protéine, même féculent,
    ou libellé très proche), has_conflicts est True et les listes sont remplies.

    Note : ce modèle ne déclenche jamais de modification du brouillon.
    Les suggestions restent dans l'email uniquement.
    """

    # True si au moins un conflit a été détecté
    has_conflicts: bool

    # Descriptions de chaque conflit, ex. :
    # ["créneau menu : poulet rôti aux herbes ≈ cantine : poulet rôti"]
    conflicts: list[str]

    # Suggestions de remplacement pour les slots en conflit, ex. :
    # ["Remplacer le créneau concerné par une soupe de légumes"]
    suggestions: list[str]


class EmailWorkflowInput(BaseModel):
    """
    Entrée manuelle du workflow Mistral de traitement email.

    Le webhook continuera d'utiliser process_reply() jusqu'au palier 3D-G.
    En 3D-F, ce modèle sert à lancer EmailProcessingWorkflow depuis Studio
    ou via le SDK sans passer par FastAPI.
    """

    reply_text: str
    message_id: str
    sender_email_hash: str = "manual_workflow"


class EmailWorkflowResult(BaseModel):
    """
    Résumé sérialisable retourné par EmailProcessingWorkflow.

    On garde volontairement une structure courte pour que Mistral Studio affiche
    clairement l'action métier sans exposer le contenu complet des emails.

    processed vaut True si l'email était déjà traité ou si le workflow vient
    de le marquer comme traité. Il reste False si le workflow s'arrête avant le
    marquage final, par exemple en cas de LLM rate limited.
    """

    action_type: str
    classification: str | None = None
    email_sent: bool
    supabase_updated: bool
    notes: str
    processed: bool = False
