-- ============================================================
-- schema.sql — Schéma Supabase pour le projet Ratatouille
-- ============================================================
-- Ce fichier est versionné dans le repo public.
-- Il NE contient jamais de données réelles, de menus familiaux,
-- d'adresses email, ni de secrets.
-- ============================================================


-- ============================================================
-- EXTENSION pgcrypto
-- Fournit la fonction gen_random_uuid() pour les clés primaires.
-- Cette extension est activée par défaut dans Supabase.
-- ============================================================
CREATE EXTENSION IF NOT EXISTS "pgcrypto";


-- ============================================================
-- FONCTION set_updated_at()
-- Trigger PostgreSQL qui met à jour la colonne updated_at
-- automatiquement à chaque UPDATE sur une ligne.
-- Utilisé sur les tables "menus" et "learnings".
-- ============================================================
CREATE OR REPLACE FUNCTION set_updated_at()
RETURNS trigger AS $$
BEGIN
    NEW.updated_at = now();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;


-- ============================================================
-- TABLE : menus
-- Stocke les brouillons de menu (status != 'validated') et
-- les menus définitivement validés par l'utilisateur.
--
-- Le contenu du menu est stocké dans des colonnes JSONB séparées
-- pour un mapping direct avec les modèles Pydantic du code Python.
-- ============================================================
CREATE TABLE IF NOT EXISTS menus (
    -- Identifiant unique généré automatiquement
    id                   uuid        NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,

    -- Date du lundi de la semaine concernée (ex. '2026-05-25')
    -- Sert de clé "métier" pour retrouver le brouillon de la semaine
    week_start_date      date        NOT NULL,

    -- Statut du menu dans son cycle de vie :
    --   draft               → brouillon généré, non encore évalué
    --   updated             → brouillon modifié suite à retour utilisateur
    --   ready_for_validation → brouillon envoyé par email, en attente de "ok"
    --   validated           → menu confirmé par l'utilisateur (palier 3)
    status               text        NOT NULL
                         CHECK (status IN ('draft', 'updated', 'ready_for_validation', 'validated')),

    -- Les repas de la semaine sous forme de liste JSON
    -- Ex. : [{"slot": "Lundi dîner", "plat": "gratin de courgettes"}, ...]
    menu_json            jsonb       NOT NULL,

    -- Auto-évaluation du LLM sur 4 critères (variété, équilibre, simplicité, cantine)
    -- Ex. : {"variete": {"score": 4, "justification": "..."}, ...}
    auto_evaluation_json jsonb       NOT NULL,

    -- Journal des arbitrages non triviaux faits par le LLM lors de la génération
    journal_decisions_json jsonb     NOT NULL,

    -- Sources d'inspiration externes utilisées
    -- Au palier 1 et 2 : ["aucune"]
    inspirations_json    jsonb       NOT NULL,

    -- Informations de cantine envoyées par l'utilisateur (optionnel)
    -- Ex. : {"lundi": "poulet rôti et purée", "mardi": "pizza"}
    canteen_json         jsonb,

    -- Timestamps de cycle de vie
    created_at           timestamptz NOT NULL DEFAULT now(),
    updated_at           timestamptz NOT NULL DEFAULT now(),

    -- Rempli uniquement quand status = 'validated' (palier 3)
    validated_at         timestamptz,

    -- Cohérence status ↔ validated_at :
    --   si 'validated' → validated_at doit être renseigné
    --   sinon          → validated_at doit être null
    CONSTRAINT chk_validated_at_coherence CHECK (
        (status = 'validated' AND validated_at IS NOT NULL)
        OR
        (status != 'validated' AND validated_at IS NULL)
    )
);

-- Index pour retrouver rapidement le brouillon de la semaine en cours
CREATE INDEX IF NOT EXISTS idx_menus_week_start_date ON menus(week_start_date);
CREATE INDEX IF NOT EXISTS idx_menus_status           ON menus(status);

-- Contrainte d'unicité partielle : un seul brouillon actif par semaine.
-- Si la logique Python (select-then-insert-or-update) venait à échouer,
-- cette contrainte côté base empêche la duplication.
-- Les menus 'validated' sont exclus : on peut avoir plusieurs menus validés
-- sur des semaines différentes.
CREATE UNIQUE INDEX IF NOT EXISTS uniq_active_draft_per_week
    ON menus(week_start_date)
    WHERE status IN ('draft', 'updated', 'ready_for_validation');

-- Trigger : met à jour updated_at automatiquement à chaque UPDATE
DROP TRIGGER IF EXISTS trg_menus_updated_at ON menus;
CREATE TRIGGER trg_menus_updated_at
    BEFORE UPDATE ON menus
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();


-- ============================================================
-- TABLE : menu_decisions
-- Journal des arbitrages importants liés à un menu.
-- Une ligne par décision non triviale (conflit, apprentissage mobilisé, etc.)
--
-- Au palier 2, les journal_decisions sont stockés dans menus.journal_decisions_json.
-- Cette table servira au palier 3 pour les décisions liées au traitement des emails.
-- ============================================================
CREATE TABLE IF NOT EXISTS menu_decisions (
    id            uuid        NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,

    -- Référence vers le menu concerné
    -- ON DELETE CASCADE : si le menu est supprimé, ses décisions le sont aussi
    menu_id       uuid        NOT NULL REFERENCES menus(id) ON DELETE CASCADE,

    -- Texte libre décrivant la décision prise
    decision_text text        NOT NULL,

    created_at    timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_menu_decisions_menu_id ON menu_decisions(menu_id);


-- ============================================================
-- TABLE : learnings
-- Préférences et contraintes apprises à partir des retours email.
--
-- Un apprentissage commence avec force='faible', occurrences=1.
-- Il monte en force au fil des confirmations :
--   1 occurrence → faible
--   2 occurrences → moyenne
--   3+ occurrences → forte
--
-- Un apprentissage peut être désactivé (active=false) sans être supprimé,
-- ou expiré automatiquement via expires_at.
-- ============================================================
CREATE TABLE IF NOT EXISTS learnings (
    id           uuid        NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,

    -- Ce que l'agent a observé (ex. "quiche aux épinards peu appréciée")
    observation  text,

    -- La règle inférée (ex. "éviter les quiches aux légumes verts marqués")
    learning     text        NOT NULL,

    -- Portée de l'apprentissage (ex. "dîners", "toute la semaine")
    scope        text,

    -- Force de la préférence : faible / moyenne / forte
    strength     text        NOT NULL
                 CHECK (strength IN ('faible', 'moyenne', 'forte')),

    -- Nombre de fois que ce signal a été confirmé
    occurrences  integer     NOT NULL DEFAULT 1,

    -- Source initiale (ex. "retour utilisateur email")
    source       text,

    -- Date d'expiration : si NULL, l'apprentissage est permanent
    expires_at   date,

    -- Permet de désactiver un apprentissage sans le supprimer
    -- get_active_learnings() filtre active=true ET expires_at non dépassé
    active       boolean     NOT NULL DEFAULT true,

    created_at   timestamptz NOT NULL DEFAULT now(),
    updated_at   timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_learnings_active     ON learnings(active);
CREATE INDEX IF NOT EXISTS idx_learnings_expires_at ON learnings(expires_at);

-- Trigger : met à jour updated_at automatiquement à chaque UPDATE
DROP TRIGGER IF EXISTS trg_learnings_updated_at ON learnings;
CREATE TRIGGER trg_learnings_updated_at
    BEFORE UPDATE ON learnings
    FOR EACH ROW EXECUTE FUNCTION set_updated_at();


-- ============================================================
-- TABLE : processed_emails
-- Table d'idempotence pour les emails entrants.
--
-- Avant tout traitement d'un email, le code vérifie que son message_id
-- n'est pas déjà présent dans cette table.
-- À la fin du traitement réussi, une ligne est insérée.
-- Ainsi, un email ne peut jamais être traité deux fois.
--
-- IMPORTANT : l'adresse email de l'expéditeur n'est JAMAIS stockée en clair.
-- On stocke uniquement un hash SHA-256 : sha256(email + EMAIL_HASH_SALT).
-- ============================================================
CREATE TABLE IF NOT EXISTS processed_emails (
    id                 uuid        NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,

    -- Identifiant unique de l'email (fourni par AgentMail dans le payload webhook)
    -- UNIQUE garantit l'idempotence même en cas de réception en double
    message_id         text        NOT NULL UNIQUE,

    -- Hash de l'adresse email expéditrice (jamais en clair)
    -- sha256(email + EMAIL_HASH_SALT) depuis les variables d'environnement
    sender_email_hash  text        NOT NULL,

    -- Type de classification LLM : VALIDATION_EXPLICITE, DEMANDE_MODIFICATION,
    -- INFO_CANTINE, QUESTION_SIMPLE, AMBIGU
    classification     text,

    -- Résumé du traitement effectué (pour debug et audit)
    workflow_result    text,

    processed_at       timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_processed_emails_message_id ON processed_emails(message_id);


-- ============================================================
-- TABLE : workflow_logs
-- Logs techniques pour debug et monitoring.
-- Chaque événement important du workflow est enregistré ici.
-- ============================================================
CREATE TABLE IF NOT EXISTS workflow_logs (
    id             uuid        NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,

    -- Nom du workflow (ex. "FridayMenuWorkflow", "EmailProcessingWorkflow")
    workflow_name  text        NOT NULL,

    -- Type d'événement (ex. "start", "menu_generated", "email_sent", "error")
    event_type     text        NOT NULL,

    -- Données d'entrée ou contexte de l'événement
    payload_json   jsonb,

    -- Résultat ou output de l'événement (NULL si erreur ou non applicable)
    result_json    jsonb,

    created_at     timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_workflow_logs_workflow_name ON workflow_logs(workflow_name);
CREATE INDEX IF NOT EXISTS idx_workflow_logs_created_at   ON workflow_logs(created_at DESC);


-- ============================================================
-- ROW LEVEL SECURITY (RLS)
-- ============================================================
-- RLS est activé sur toutes les tables.
-- Aucune policy n'est définie : seul le role 'service_role' peut lire/écrire.
-- Le backend Python (Railway) utilise SUPABASE_SERVICE_ROLE_KEY qui bypass RLS.
-- Les roles 'anon' et 'authenticated' ne peuvent rien faire (sécurité par défaut).
-- ============================================================
ALTER TABLE menus            ENABLE ROW LEVEL SECURITY;
ALTER TABLE menu_decisions   ENABLE ROW LEVEL SECURITY;
ALTER TABLE learnings        ENABLE ROW LEVEL SECURITY;
ALTER TABLE processed_emails ENABLE ROW LEVEL SECURITY;
ALTER TABLE workflow_logs    ENABLE ROW LEVEL SECURITY;

-- ============================================================
-- PRIVILÈGES API
-- ============================================================
-- Le backend utilise SUPABASE_SERVICE_ROLE_KEY.
-- Le rôle service_role bypass RLS, mais il doit quand même avoir
-- les privilèges SQL classiques sur les tables et séquences.
-- ============================================================
GRANT USAGE ON SCHEMA public TO service_role;

GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE
    menus,
    menu_decisions,
    learnings,
    processed_emails,
    workflow_logs
TO service_role;

GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO service_role;
