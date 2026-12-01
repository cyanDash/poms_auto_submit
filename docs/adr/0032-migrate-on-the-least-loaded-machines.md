# Migrate on the least loaded machines

## Context

ADR-0027 starts each migration job on its own GPVM, walking sbndgpvm01 to 07 in
order. The GPVMs are shared interactive machines, so the first free one is often
a busy one, and 01 is the machine the cron itself runs on.

## Decision

Before starting jobs, `migration._launch_all()` asks every idle machine other
than the one it runs on for `uptime`, drops those that do not answer, sorts the
rest by 15-minute load, least first, and uses the best three (`BEST_MACHINES`).
The definitions go to them in that order; the rest wait for a later run, as
they did when every machine was busy. A machine already running a migration is
not asked. The failure handling is unchanged, but it walks these three: a
machine that fails to start the job is skipped, a failed pass over all three
waits 60 s and renews the ticket, and a definition that never started moves to
the next of the three. When no machine answers, nothing starts and the next
hourly run tries again.

## Consequences

- One `uptime` ssh per idle machine, per run that has something to start.
- A job cannot start on the cron host, and no more than three run at once.
- The load is a snapshot: a machine can be busy by the time the job runs.
