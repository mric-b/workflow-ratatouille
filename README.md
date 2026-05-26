# Ratatouille

Ratatouille is a deployed, email-first family meal planning assistant powered by Mistral Workflows. It turns a normal email thread into a stateful workflow: generate a draft weekly menu, modify it by reply, and validate it explicitly before persistence.

## Overview

Planning family meals by email sounds simple. The complexity is in the state: a generated menu should remain a draft until the user explicitly validates it, a targeted slot modification should not touch the rest of the week, and the same incoming email should never be processed twice.

Ratatouille handles that state through `email_processing_workflow`, displayed in Mistral Studio as `EmailProcessingWorkflow`. Each incoming email triggers a structured workflow execution with visible steps: idempotency check, intent classification, business branching, LLM calls only when needed, Supabase persistence, and an email reply.

## Live Deployment

Ratatouille is deployed and processing real AgentMail webhooks end-to-end on Railway.

The Railway container runs two processes in parallel using `src/discover.py`:

- the FastAPI webhook server, which receives incoming AgentMail events and verifies Svix signatures;
- the Mistral Workflow worker, which executes `EmailProcessingWorkflow` steps.

When AgentMail delivers an incoming email event to the public Railway endpoint, FastAPI verifies the Svix signature, normalizes the payload, extracts `reply_text`, `message_id`, and a hashed sender identifier, then starts `email_processing_workflow` asynchronously. The workflow worker then executes the activities defined by the workflow.

Railway provides the public HTTPS endpoint and injects the `PORT` environment variable used by the FastAPI server. The `GET /health` endpoint is used as the Railway health check.

## Example Email Flow

The full workflow in three messages:

**Email 1 - Generate a draft menu**

```text
User: "Prépare-moi un menu pour la semaine prochaine"
```

```text
Ratatouille: Voici ta proposition de menu pour la semaine prochaine :

Lundi midi : Quiche aux légumes
Lundi soir : Soupe de lentilles corail
Mardi midi : Déjeuner à la cantine
Mardi soir : Saumon vapeur, riz basmati
...

Réponds "ok" pour valider, ou dis-moi ce que tu veux modifier.
```

**Email 2 - Request a targeted modification**

```text
User: "Remplace le repas de mardi soir par quelque chose sans poisson"
```

```text
Ratatouille: Mardi soir modifié : Poulet rôti, haricots verts.
Le reste du menu est inchangé. Réponds "ok" pour valider.
```

**Email 3 - Validate**

```text
User: "ok"
```

```text
Ratatouille: Menu validé et enregistré. Bonne semaine !
```

At no point does the user need to open a browser or use an app.

## Key Features

- **Email-first UX**: the user only sends and replies to emails.
- **Human-in-the-loop validation**: a generated menu remains a draft until the user explicitly validates it.
- **Visible orchestration**: Mistral Studio shows each workflow step instead of a black-box script.
- **Intent-aware branching**: the workflow handles generation, modification, validation, canteen updates, questions, and ambiguity.
- **Safe webhook entrypoint**: FastAPI verifies Svix signatures before starting the workflow.
- **Persistent state**: Supabase stores drafts, validated menus, learnings, logs, and processed-email markers.
- **Privacy-conscious design**: sender emails are hashed before storage and real family data is never committed.

## Architecture

```text
┌─────────────────────┐
│ User email thread   │
│ generation / edit   │
│ validation          │
└──────────┬──────────┘
           │
           ▼
┌─────────────────────┐
│ AgentMail inbox     │
│ receives email      │
└──────────┬──────────┘
           │ webhook event
           ▼
┌─────────────────────┐
│ Railway             │
│ FastAPI /webhook    │
│ Svix verification   │
│ sender hash         │
│ workflow trigger    │
└──────────┬──────────┘
           │ execute_workflow_async
           ▼
┌───────────────────────────────────────────────────────────────┐
│ Mistral Workflows                                             │
│ EmailProcessingWorkflow                                       │
│                                                               │
│  idempotency -> draft lookup -> classification -> branching   │
│       -> business activity -> learning -> processed marker    │
└──────────┬──────────────────────┬─────────────────────┬───────┘
           │                      │                     │
           ▼                      ▼                     ▼
┌─────────────────────┐ ┌─────────────────────┐ ┌─────────────────────┐
│ Mistral LLM         │ │ Supabase            │ │ AgentMail API       │
│ classify / generate │ │ drafts / validated  │ │ reply emails        │
│ modify / answer     │ │ learnings / logs    │ │                     │
└─────────────────────┘ └─────────────────────┘ └─────────────────────┘
```

Responsibilities are deliberately separated:

- AgentMail receives incoming emails and sends outgoing replies.
- FastAPI exposes the `/webhook` endpoint, verifies Svix signatures, and starts the workflow.
- FastAPI starts `email_processing_workflow` without waiting for the business result.
- Mistral Workflows orchestrates the business steps as a structured, inspectable execution.
- Activities execute concrete actions: LLM calls, Supabase reads and writes, email sending.
- Supabase stores draft menus, validated menus, learnings, workflow logs, and idempotency state.

## Workflow Lifecycle

`EmailProcessingWorkflow` is designed to make the business flow readable in Mistral Studio.

1. **Webhook input**  
   FastAPI extracts `reply_text`, `message_id`, and `sender_email_hash`, then starts the workflow.

2. **Idempotency check**  
   The workflow checks whether the incoming `message_id` was already processed. Duplicate emails are skipped without side effects.

3. **Active draft lookup**  
   The workflow asks Supabase whether a draft menu is currently waiting for validation.

4. **Intent classification**  
   The workflow calls a classification activity. The LLM call is isolated inside an activity and does not run if the email is a duplicate.

5. **Branching**  
   The workflow chooses the business path according to the classified intent and the presence or absence of an active draft.

6. **LLM call only when needed**  
   Menu generation, targeted modification, and some answers use the LLM. Validation, duplicate refusal, no-active-draft notification, and idempotency logic do not require an LLM call.

7. **Supabase persistence**  
   Activities persist draft menus, validated menus, canteen information, learnings, workflow logs, and idempotency state.

8. **AgentMail reply**  
   Activities send the user-facing email reply: proposal, modification confirmation, validation confirmation, clarification, or no-active-draft explanation.

9. **Processed marker**  
   `mark_email_processed_activity` runs last. If a business step fails before that point, the email remains retryable.

## Supported Email Intents

| Intent | Example email | Workflow behavior |
|---|---|---|
| `GENERATION_MENU` | `Prépare-moi un menu pour la semaine prochaine` | Generates a draft menu when no active draft exists, then emails the proposal. |
| `DEMANDE_MODIFICATION` | `Remplace le repas de mardi soir par quelque chose sans poisson` | Modifies the targeted meal slot in the active draft and emails the update. |
| `VALIDATION_EXPLICITE` | `ok` | Validates the active draft and persists it as the final menu. |
| `INFO_CANTINE` | `Lundi à la cantine ils vont mangé des courgettes` | Stores canteen information and checks whether it creates menu conflicts. |
| `QUESTION_SIMPLE` | `Qu'est-ce qui est prévu mercredi soir ?` | Answers a simple question about the active draft without changing it. |
| `AMBIGU` | `merci` | Sends a clarification email and avoids modifying state. |

## Workflow Observability in Mistral Studio

Each incoming email creates one `EmailProcessingWorkflow` execution visible in Mistral Studio. The workflow steps are named activities rather than inline logic, so every execution is readable as a timeline.

For a generation email, the execution shows:

- idempotency check (skips if already processed);
- active draft lookup;
- intent classification as `GENERATION_MENU`;
- menu generation activity;
- draft saving activity;
- proposal email activity;
- processed marker.

For a modification email:

- active draft lookup;
- classification as `DEMANDE_MODIFICATION`;
- targeted slot modification activity;
- Supabase update;
- reply email;
- processed marker.

For a validation email:

- active draft lookup;
- classification as `VALIDATION_EXPLICITE`;
- validation activity;
- confirmation email;
- processed marker.

The result is a workflow trace that shows what happened, in what order, and at what step a failure occurred, rather than a single opaque `process_reply()` call.

## Persistence Model

Supabase is the private state store for the assistant.

- **Draft menus**: generated menus waiting for user validation.
- **Validated menus**: final menus after an explicit confirmation email.
- **Learnings**: user preferences or constraints detected from explicit user signals.
- **Workflow logs**: technical and business trace events used for debugging.
- **Processed emails**: idempotency state that prevents the same incoming email from being processed twice.

The repository contains `schema.sql` for the database structure, but real data lives in Supabase and is not committed.

## Meal Slot Configuration

Meal slots are configured in `data/menu_slots.json`.
Use `data/menu_slots.example.json` as a template.
If the weekly structure changes, update only `data/menu_slots.json`.

## Why Mistral Workflows

Ratatouille is not a one-shot prompt-response interaction. Each incoming email may require:

- checking whether the message was already processed;
- loading the active draft from Supabase;
- classifying the user's intent with an LLM;
- branching between generation, modification, validation, canteen update, question, and ambiguity;
- deciding whether an LLM call is necessary at all;
- persisting the updated state;
- sending a reply email;
- marking the message as processed only after success.

A monolithic script could implement the same logic, but it would make the lifecycle harder to inspect, retry, and debug. Mistral Workflows makes the lifecycle durable, inspectable, and easier to reason about. `EmailProcessingWorkflow` decides which step comes next, while activities perform concrete work: LLM calls, Supabase operations, and AgentMail replies.

Mistral Studio shows a readable execution timeline for every processed email.

## Current Scope

Included in V1:

- email-first menu generation;
- email-based targeted modification;
- explicit email validation;
- `EmailProcessingWorkflow` visible in Mistral Studio;
- Supabase persistence for drafts, validated menus, learnings, logs, and processed emails;
- AgentMail replies;
- Svix-secured webhook verification;
- Deployed architecture with worker and FastAPI running together in the private Railway instance;;
- fictional public example data.

Not included in V1:

- CRON-based automatic weekly generation;
- `FridayMenuWorkflow`;
- real web scraping or external recipe sources;
- external inspirations in generated menus;
- web UI or multi-user onboarding;
- public one-click deployment configuration;
- advanced production hardening.

## Local Development

Local development runs the same two processes as production on your machine.

Install dependencies:

```bash
uv sync
```

Create local data files from the public examples:

```bash
mkdir -p data
cp examples/data/MENU_RULES.md data/MENU_RULES.md
cp examples/data/historique_menus.md data/historique_menus.md
```

Copy the environment template and fill in real values:

```bash
cp .env.example .env
```

Start the worker and the webhook server together:

```bash
uv run python -m src.discover
```

This starts both the Mistral Workflow worker and the FastAPI server in parallel on port 8000.

Check the server is running:

```bash
curl http://localhost:8000/health
```

To receive real incoming AgentMail emails locally, the FastAPI server must be publicly reachable over HTTPS. Use a tunnel tool and point the AgentMail webhook to the tunnel URL ending with `/webhook`. In production, Railway provides the public HTTPS endpoint directly and no tunnel is needed.

## Environment Variables

Secrets must be configured as environment variables and must never be committed.

The project uses the variables documented in `.env.example`:

```text
MISTRAL_API_KEY
MISTRAL_MODEL_CLASSIFICATION
MISTRAL_MODEL_GENERATION
DEPLOYMENT_NAME
AGENTMAIL_API_KEY
AGENTMAIL_INBOX_ID
SUPABASE_URL
SUPABASE_SERVICE_ROLE_KEY
USER_EMAIL
EMAIL_HASH_SALT
WEBHOOK_SECRET
```

Use `.env.example` as the source of truth for descriptions and recommended local defaults. The real `.env` file must stay private.

## Example Data

Real personal files are not committed.

The public examples live under:

- `examples/data/MENU_RULES.md`
- `examples/data/historique_menus.md`

For local development, copy them to `data/`:

```bash
mkdir -p data
cp examples/data/MENU_RULES.md data/MENU_RULES.md
cp examples/data/historique_menus.md data/historique_menus.md
```

The `data/` directory is ignored by Git. It is intended to hold private local rules and history.

## Security and Privacy

- Secrets are environment variables only; the real `.env` file is ignored by Git.
- FastAPI verifies Svix signatures before accepting any webhook payload.
- Sender email addresses are hashed before storage; raw addresses are never persisted.
- Logs avoid full email content, full webhook payloads, full headers, and secrets.
- Real `data/` files are ignored by Git.
- Public example files use fictional data.

## V1 Boundaries and Future Work

Ratatouille V1 intentionally focuses on the deployed email-first workflow. The scope is deliberately narrow to keep the orchestration readable and the codebase auditable.

External inspirations are modeled but intentionally disabled. Generated menus always store `["aucune"]` for `inspirations_externes`. This keeps the workflow deterministic and avoids scraping complexity.

Future work may include scheduled weekly generation, optional recipe inspiration from configured external sources, and a web interface for managing family preferences.
