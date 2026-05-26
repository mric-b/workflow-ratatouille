# Menu Rules Example

This is a fictional, generic rules file for public demos.

It is intentionally simple. It gives the LLM enough structure to generate a plausible weekly family menu without exposing private preferences.

## Goal

Generate a weekly family menu with 8 meals.

The menu should be practical, varied, and easy to cook on a normal week.

## Expected Meal Slots

The slots are defined in `data/menu_slots.json`.

## General Constraints

- Prefer simple home cooking.
- Avoid repeating the same main ingredient more than twice in the week.
- Avoid repeating the same starch more than twice in the week.
- Include vegetables in most meals.
- Keep weekday dinners simple.
- Keep weekend meals slightly more generous when useful.
- Avoid very spicy dishes.
- Avoid recipes that require rare ingredients.
- Do not assume external recipe scraping is available.

## Variety Guidelines

Across the week, try to include:

- at least one vegetarian meal;
- at least one fish or seafood meal;
- at least one poultry meal;
- at least one legume-based meal;
- several different vegetable families;
- varied formats such as gratin, soup, tray bake, pasta, rice bowl, salad, or stew.

## Canteen Awareness

If canteen information is provided, avoid serving a very similar dinner on the same day or the following day.

If no canteen information is provided, generate a balanced menu without inventing canteen meals.

## Modification Rules

When the user asks for a modification:

- only modify the explicitly targeted meal slot;
- keep all other meal slots unchanged;
- respect the user's constraint;
- keep the menu coherent as a whole.

## Validation Rules

A menu is only final after the user explicitly validates it.

Generation creates a draft. Modification updates a draft. Validation persists the final menu.

## External Inspirations

External inspirations are disabled in the V1 demo.

Always use:

```json
["aucune"]
```

for `inspirations_externes`.

Do not claim that recipes come from external websites.

## Expected Output Style

Use concise meal names.

For each meal, include:

- slot;
- dish name;
- short description;
- main ingredients.

The generated menu must remain realistic for a normal family week.
