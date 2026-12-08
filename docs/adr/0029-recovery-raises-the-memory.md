# Recovery raises the stage's memory for the retried inputs

## Context

Inputs land in a Recovery Dataset because their jobs failed the first time, and
memory is a common reason (BNB Respin: the 203 inputs that never produced
outputs). Recovery launched them with the same `-Osubmit.memory=` as before.

## Decision

After it points the stage at the Recovery Dataset and before it launches,
recovery sets the stage's `-Osubmit.memory=` to `ceil(1.5 x)` GB, with x the
value in GB (MB / 1024): `3GB` becomes `5GB`, `2GB` becomes `3GB`, `2501MB`
(2.44 GB) becomes `4GB`. The result is always in whole GB. It leaves the value alone when
the stage has none, it is not `<number>GB|MB`, or it is zero.
The raised value stays on the stage; recovery runs once.

## Consequences

- Only memory is raised; disk, CPU and lifetime are not.
- Not exact science: 1.5 is a rule of thumb, and a recovery that still runs out
  of memory needs a manual resubmission with more.
