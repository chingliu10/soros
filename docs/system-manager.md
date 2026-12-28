# SOROS System Manager V1

## First deployment to the existing Windows VPS

Drain strategy runs through the dashboard first. Pull this release using the existing deployment process, then close the old manually started Node dashboard. Do not close MT5 or stop the existing worker merely to install Manager. Confirm `.env`, Git, Node, PostgreSQL and installed Node dependencies are available. Double-click **scripts/install-manager.cmd** in the repository using the same Windows user as MT5. If task registration is denied, run the installer as administrator in that same account. The installer migrates the database, registers the hidden logon task, and starts it. Confirm local port is accessible and check System Manager from the usual SOROS web URL.

The dashboard task runs in the interactive Windows session. Closing the installer or browser does not stop it; disconnecting RDP normally leaves the session running. Signing out, forced session termination or a server reboot can stop it. It starts again at user logon (not before login). Existing MT5 and worker tasks are not changed or started by Manager. Verify their own startup settings. Do not run another dashboard alongside Manager.

## Everyday use

- **Sync / check GitHub:** fetches main from the fixed SOROS repository, reports installed and remote commit, changed files, and eligibility. No runtime code changes. Private repositories require the VPS Git credentials already be configured; the manager never displays authentication output.
- **Apply update:** only for eligible dashboard-only changes without changing dependencies, database, engine or manager. Rechecks the exact reviewed commit and clean fast-forward checkout, stages tests, acquires the database maintenance gate only after all runs have drained, restarts the dashboard, checks process identity and database health, and attempts code rollback if verification fails. Login sessions may be lost. The MT5 worker stays untouched. Engine updates, schema changes, supervisor changes, dependency changes and divergent or dirty checkouts require a coordinated deployment; they are not silently installed.
- **Resync MT5:** requests verification from the next authenticated worker heartbeat that includes a full valid position snapshot after the request. No restart, forced broker reconnect, position changes or order submission. Times out after 60 seconds. A verified resync is a historical result, not a guarantee that MT5 is still online; consult current heartbeat and position availability separately.
- Operations and heartbeat health refresh every five seconds; timestamps are UTC across server locations. Manager timeline is capped at 60 entries, saved locally. The browser does not drive trading or worker processes.
- Existing strategy mode permissions and live-account safeguards are unchanged. Moses 2024 remains demo signals-only.

## Recovery

Check Windows Task Scheduler — SOROS Dashboard Manager — and `manager-data/manager.log` and `manager-data/dashboard.log` locally for startup issues. These logs may contain operational details; do not publish them. The manager will restart an exited dashboard child with a delay; the Windows task has restart-on-failure settings. Task stops/logoff can terminate the process without graceful shutdown. If a stale lock remains, automatic recovery is attempted only for a definitely dead PID. For ambiguous locks, confirm there is no manager or child dashboard process before removing `manager-data/supervisor.lock` and starting the task. Keep local logs rotated; manager-data is ignored by Git.

Interrupted or unsuccessful update recovery may deliberately leave `system_maintenance.active` enabled. This prevents new runs and resumes. Review HEAD, clean checkout, local dashboard health, and worker/account state before an administrator releases this gate in PostgreSQL (`UPDATE system_maintenance SET active=FALSE WHERE id=1;`). Never clear the gate to bypass an active update. A dashboard-only update cannot modify engine or database schema; future coordinated updates need their own migration and rollback plan.
