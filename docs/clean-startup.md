# One predictable SOROS startup

On the existing Windows VPS, after updating the checkout:

    git pull --ff-only origin main
    npm start

npm start is a local maintenance command, not a foreground dashboard. It checks the two existing registered Windows tasks belong to the current checkout, applies the idempotent schema migration, blocks new run creation, requests desired_state=stopped for active runs and cancels pending signal assignments. Run history, actual state, positions, tokens, database contents, signal logs and execution ownership files are preserved. Existing execution strategies must actually drain; if not confirmed in 60 seconds, the command stops without restarting services. Reported open positions block the reset. It will not force-close positions.

The command restarts the verified SOROS Dashboard Manager and SOROS Trading Worker tasks. It may stop leftover Node or Python supervisor processes only if captured as descendants of the exact checkout's launchers, with matching process identity checked again. It does not target arbitrary Node, Python or MT5 processes, wipe locks or restart PostgreSQL. It waits for the restarted supervised dashboard and the default worker's fresh authenticated strategy registry, then releases maintenance. The command exits; Task Scheduler keeps the services running.

Any existing secondary/manual/custom workers are retained unchanged. They may still need a one-time coordinated restart, especially if they do not advertise the current registry. The two registered tasks are intentionally required; missing, disabled, wrong-checkout or unverified services are reported rather than automatically overwriting configuration. If Windows leaves an orphan that cannot be safely identified, the command reports incomplete startup. Do not delete local execution state or force-stop unrelated processes.

Tracking runs with no live strategy child can acknowledge drain in the refreshed worker without launching obsolete code. Execution runs may do this only if the updated supervisor recorded that the run never attempted to spawn a process. Unknown prior execution state must be reconciled, not silently cleared. Startup never starts a strategy or changes execution mode. Use Overview to explicitly start each strategy after verification. Execution Test is blocked for old workers that have not advertised that strategy.

For isolated development only, npm run start:dashboard runs Node foreground without coordinated Windows startup. For a normal day, use the existing Start SOROS shortcut to open the dashboard; use npm start when installing an update or intentionally performing a clean runtime restart. The Windows task behavior still needs real VPS verification.
