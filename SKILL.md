---
name: washtime-booking-regression
description: Verify WashTime authentication and booking behavior, including two simultaneous users competing for one slot, cancellation, and persistence.
---

# WashTime booking regression skill

Use when updating booking, accounts, schema, dates, frontend contract, or deployment config.

## Preconditions

- Python >=3.10 is available.
- Install dependencies: `python -m pip install -r requirements-dev.txt`.
- Use a dedicated temporary SQLite database for automated tests. Never overwrite user data.

## Procedure

1. In the project root, run: `python -m pytest -q`.
2. Verify all collected tests pass. Record **the actual number of passing tests**, timestamp, commands and any failures in `docs/TEST_REPORT.md`.
3. Verify the core use case manually or with browser automation:
   - Create account A, then book a future slot.
   - Create account B: the same machine and time must be unavailable.
   - Logout and re-login as A: booking must persist.
   - Cancel A's future booking: B can now book it.
4. Verify the interface says **«Тестовая оплата: 0 ₽»** and contains no collection of card details.
5. Check that invalid/missing CSRF token returns 403, unauthenticated booking returns 401, and simultaneous requests return one 201 + one 409.
6. If tests fail, investigate and fix; re-run the full suite. Do not mark tests as passed without output.

## Output

A factual short report: version/date, test commands, number passed/failed, browser checks, any unresolved failures, and what was fixed. Preserve logs/screenshots where possible. Never fabricate user interviews or MCP/tool usage.
