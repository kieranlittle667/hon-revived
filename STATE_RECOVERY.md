# Fork recovery and current upstream upgrade

This candidate combines upstream hOn 0.20.0 and pyhon 0.20.2 with the remaining
fork protections. The supported and locally tested HA target is 2026.12.0;
Python 3.11 or newer is required by the library. HACS metadata and the regression
workflow match the tested HA target.

## Why the fork is still needed

Upstream now includes connection-sensor synchronization, mode-based laundry
switches, pause/derived-state updates, option aliases and new settings handling.
It still does not include the fork's independent five-minute per-appliance REST
fallback, 30-second request bounds, per-device availability, startup network
retry and cleanup. Push and UI notifications cannot postpone that timer.
Telemetry refresh updates the settings command without resetting a pending
startProgram selection. Because this fork polls REST after startup, its revision
guard remains necessary to stop an older response overwriting a newer MQTT push.

The combined library incorporates the current threading and shutdown proposal in
[pyhon #23](https://github.com/mmalolepszy/pyhon-revived/pull/23), while retaining
malformed/new-parameter handling, shared-topic failure isolation and safe retries.
The separate [hOn #92](https://github.com/mmalolepszy/hon-revived/pull/92) recovery
proposal remains draft. [pyhon #22](https://github.com/mmalolepszy/pyhon-revived/pull/22)
is the earlier CI/type-repair proposal. These upstream PRs have not been merged.

## Validation and deployment

The local library suite passes 114 tests plus five subtests. The integration suite
passes 130 tests, including HA entities, settings, wine-cellar controls, existing
laundry identities, independent recovery, startup cancellation and cleanup.
Ruff, original library Flake8/Black limits, mypy and required Pylint checks pass.
The previous 14 integration typing errors are resolved. The library UTC timestamp
warnings are repaired; five warnings remain in HA/backoff dependencies.

Tests run on Windows against HA 2026.12.0. A separate local launcher provides
import-only Linux process-lock/resource guards which raise if exercised, and
preserves Windows asyncio's local socketpair under the offline socket blocker.
Linux startup/process behavior and hosted CI remain unrun until publication.
No live candidate deployment or appliance commands were performed.

All 60 existing hOn registry identities were reviewed against candidate entity
keys, including the four disabled diagnostic buttons. The user laundry IDs are
preserved. Upstream two-zone wine-cellar migrations intentionally reorganize
those zone entities; their dashboards/automations need separate review. Suggested
washer detergent doses now use percentages rather than raw levels 0 through 4.

Publish the exact library commit before the integration's immutable dependency
pin. Review hosted validation before requesting merge/deployment approval. Keep
the previous deployment available for rollback and verify the live entities,
washer/dryer scripts and notification automation after any separately approved
installation. A successful command response still does not prove an appliance
has started; require the reported machine state to confirm it.
