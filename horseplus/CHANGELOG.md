# Changelog

## 1.0.7

- Fix automatic booking failing with `'id'` after HorsePlus stopped returning `user.id` and `farm.id`. Login now reads `authentication.user.userId`, `personId`, and `selectedFarm.farmId`.
- Treat facility-calendar conflicts that use `momentRange` as occupied, and send `isTrialRun: false` on reserve, matching the current web app.
- Read horses embedded in the login payload, and show dashboard appointments that use `momentRange` instead of `timeFrame`.
- Update the HorsePlus app-version header to the current public web app build.

## 1.0.6

- Fix booking, facility calendar, and appointments requests for the current HorsePlus API using `momentRange.start` and `momentRange.end`.
- Include `personId` when fetching preferred reservation intervals.
- Update the HorsePlus app-version header to match the successful browser capture.
- Add offline regression tests for API payloads, empty booking responses, and availability conflicts.

## 1.0.0

- Initial release.
- Web UI (Dashboard, Schedules, Calendar) served via Home Assistant Ingress.
- Recurring auto-booking schedules with configurable retries, replacing cron.
- Telegram notifications for booking success/failure.
- All credentials configured via the add-on Configuration tab — no secrets in code.
- Full logging to the Home Assistant Log tab.
