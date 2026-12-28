# Managed Worker Manager

A registered worker supervisor can now host up to three extra, isolated signal workers, subject to a deployment-wide cap of seven managed slots. No new registration token is entered or stored. Existing statically enrolled workers and their execution permissions remain unchanged.

## One-time upgrade (Windows VPS)

1. Drain and stop all active runs via the dashboard. Verify actual stopped state, no unmanaged/open positions requiring supervision, and no replay or maintenance operation in progress. Cancel any pending assignments.
2. Stop the existing SOROS Dashboard Manager and the configured trading-worker supervisor tasks/processes. Leave MT5 running. If a worker was started manually, stop that supervisor rather than an unrelated task. Confirm the old manager/dashboard processes have exited before pulling.
3. In the existing SOROS checkout, run `git pull --ff-only origin main`, then `scripts\install-manager.cmd` to apply the idempotent schema and restart the dashboard manager.
4. Restart each existing trading-worker supervisor with its existing configuration and credentials, using its existing scheduled task or the established launch method. Do not create another registration or duplicate the supervisor. One updated online demo supervisor is sufficient to launch a managed slot.
5. Check System Manager and Worker Manager. Machine capabilities appear after an authenticated heartbeat.

## Operation

Choose **Worker Manager**, select an online capable registered demo host and strategy, and select **Launch strategy**. The dashboard reserves or reuses an isolated slot, and the host creates its child supervisor. After the child's authenticated demo-account heartbeat matches its assigned broker/account/symbol, the dashboard creates the signals-only run. Provisioning can take several heartbeats. Pending assignments may be cancelled and expire on activation or a subsequent allocation request. Select **Drain & stop** and wait for actual stopped state before reusing capacity. Existing runs continue when you launch another strategy.

The managed slot has its own worker ID and state directory; its supervisor is kept alive for reuse. Its identity is derived locally from the original registration credential, not exposed in the UI. Live broker order submission is intentionally prohibited in managed slots, even on demo; they support signal telemetry and Inspector monitoring. No strategy entry/exit rules are modified. Broker execution remains a separate capability of explicitly authorized existing workers. Do not infer live profitability from signals.

During deployment, verify the Windows subprocess lifecycle and MT5 session compatibility with the actual terminal. A forced task termination may leave a read-only child alive until the supervisor/lease is recovered; check the process state before restarting. Never force-stop a trading worker responsible for open broker positions.
