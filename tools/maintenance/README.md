# Maintenance plans

The owner-authorized maintenance state: plan a closure, put the broadcast in production's own safe hold, and return
to the normal schedule only after the room checks. Design, acceptance and rollback:
`docs/design/MAINTENANCE_AND_HAZARDS.md`. The owner's page is **Venue → Maintenance** in the Control Center
(`tools/control_center/maintenance_pages.py`); the steps are §12 of `docs/runbooks/CONTROL_CENTER.md`.

| File | What it holds |
|---|---|
| `plans.py` | Plans (`planned` → `holding` → `restored`, or `cancelled`), the show nights each one closes, the closed-nights file the program schedule reads, reminders and the audit file. Nothing here talks to the broadcast. |
| `__main__.py` | Read-only CLI: `status` and `closed-nights`. |

```bash
cd ~/box2-programming-src && python3 -m tools.maintenance status
```

Files: `~/box2-programming/maintenance/plans.json`, `closed_nights.json` and `audit.jsonl`, mode 600 in a 0700
folder. The reason for a plan stays in `plans.json` only: it is not in the closed-nights file, the download for the
booking site or the audit file.

Rules:

* Beginning and returning are always the owner's actions. The plan's times only drive reminders.
* Returning needs the three room checks; during show hours it also needs an explicit "go public now".
* Cancelling a plan that is holding keeps the safe hold.
* A damaged file is reported and left as it is, never replaced.
