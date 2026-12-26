# USTEC dashboard and bridge · Project brief

This project pairs versioned Python strategy scripts with a local bridge and HTML dashboard. It includes a walkthrough for understanding the terminal setup.

## User story

As a maintainer, I want to identify which script and dashboard exchange state before testing them.

## Scope

Review strategy → Inspect bridge → Read dashboard

Keep webhook URLs and credentials private. Avoid live orders and real notifications during testing.

## Acceptance checks

- [ ] Trace one displayed field to the bridge response.
- [ ] Check how stale or missing data is identified before relying on the display.
