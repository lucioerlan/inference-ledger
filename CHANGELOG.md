# Release notes

## 0.2.0

- Added a reader-scoped model cost breakdown with version-pinned pagination.
- Added an integrity alert and an attribution latency histogram. Existing deployments use the same tables, runtime grants and key roles.
- The reconciliation example now compares an earlier export with the current day after a late usage event.

Review covered source and deployment files only. Exercise the [database cases](tests/test_database.py) and verify the new alert before deploying.
