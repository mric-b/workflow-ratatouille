# Demo Scenario

This document describes the 3-email contest demo for Ratatouille.

The goal is to show that the project is email-first, human-in-the-loop, and visible in Mistral Studio.

## Prerequisites

- The Mistral Workflow worker is running.
- The FastAPI webhook server is running.
- AgentMail webhook delivery is configured.
- Supabase contains the expected schema.
- Local `data/` files exist.

For local testing with public example data:

```bash
mkdir -p data
cp examples/data/MENU_RULES.md data/MENU_RULES.md
cp examples/data/historique_menus.md data/historique_menus.md
cp examples/data/menu_slots.example.json data/menu_slots.example.json
```

## Email 1: Generate A Draft Menu

Send:

```text
Prépare-moi un menu pour la semaine prochaine
```

Expected email reply:

- Ratatouille sends a proposed weekly menu.
- The reply contains 7 meal slots.
- The reply asks for validation or modifications.

Expected Supabase state:

- A draft menu exists.
- Its status is pending validation.
- The incoming message is marked as processed after the workflow completes.

Expected Mistral Studio observation:

- A new `EmailProcessingWorkflow` execution appears.
- The workflow includes idempotency check, active draft lookup, classification, generation, draft saving, proposal email sending, and processed-email marking.

## Email 2: Request A Targeted Modification

Reply:

```text
Remplace le repas de mardi soir par quelque chose sans poisson
```

Expected email reply:

- Ratatouille confirms that Tuesday dinner was changed.
- The other meal slots remain unchanged.

Expected Supabase state:

- The existing draft menu is updated.
- The Tuesday dinner slot changes.
- The menu is still not validated.

Expected Mistral Studio observation:

- A new `EmailProcessingWorkflow` execution appears.
- The workflow branches to `DEMANDE_MODIFICATION`.
- The modification activity is visible.

## Email 3: Validate The Menu

Reply:

```text
ok
```

Expected email reply:

- Ratatouille confirms that the menu is validated.

Expected Supabase state:

- The draft menu becomes validated.
- The processed email idempotency state is updated.

Expected Mistral Studio observation:

- A new `EmailProcessingWorkflow` execution appears.
- The workflow branches to `VALIDATION_EXPLICITE`.
- The validation activity and final processed-email marking are visible.

## What This Demo Shows

- The user only interacts through email.
- The workflow is visible in Mistral Studio.
- Mistral Workflows orchestrates several readable business steps.
- Activities perform the concrete work: LLM calls, Supabase updates, and email sending.
- The final menu is validated only after explicit human confirmation.

## External Inspirations Status

External inspirations are modeled but intentionally disabled in the V1 version.

The generated menus always store:

```json
["aucune"]
```

for `inspirations_externes`.
