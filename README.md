# Appointment watcher

Checks the public Croatian consular booking calendar (Sydney consulate general,
citizenship acquisition service) every 10 minutes and sends a phone alert via
ntfy when a day before the deadline opens up.

It is read-only: it never books, changes or cancels anything.

- Change the deadline: edit `--deadline` in `.github/workflows/watch.yml`.
- Stop it: Actions tab → "Check for earlier appointment" → "..." → Disable workflow.
