# USTEC dashboard and bridge · Local guide

## Requirements

Python, MetaTrader 5 and a browser dashboard

## Setup and review

Use Python 3 for the offline syntax check. Read the dashboard and bridge code side by side. Reserve terminal integration for an isolated demo configuration.

`python3 -m py_compile SMT_Improved_V1.4.py bridge.py`

## Verify the result

Trace one displayed field to the bridge response. Check how stale or missing data is identified before relying on the display.

## Before sharing

Keep webhook URLs and credentials private. Avoid live orders and real notifications during testing.

[Recorded checks](../PROJECT_STATUS.md)
