# poms_auto_submit

Cron script for SBND production: checks how far a POMS campaign
stage's Running submissions have progressed, decides how many new slices (0,
1, or 2) are ready to go out, and submits them via POMS. Every decision is
logged. Assumes that you have a well-tested campaign ready to be launched.

## What it does

Each hourly run works through the stages below. Each page has the workflow
(what starts it, what ends it, what you see in the log and the mail) and a
troubleshooting table.

1. [Submission](docs/stages/submission.md): reads progress from `condor_q`,
   keeps 1 (or 2) slices in flight, one of them in the `pro` subgroup, until
   no splits are left.
2. Stage Wrap-up, once no splits are left and nothing is running, each step
   only when its `do_*` flag is on:
   1. [Recovery](docs/stages/recovery.md) (`do_recovery`): resubmits the
      inputs that never produced every output.
   2. [Cleanup](docs/stages/cleanup.md) (`do_cleanup`): retires duplicate
      output files in SAM.
   3. [SBN migration](docs/stages/migration.md) (`do_migration`): mirrors each
      output definition to SBN SAM.

   After the last of cleanup or migration is verified, the switch turns off
   and an "everything done" mail goes out.

`--dry-run` logs what would happen without calling POMS to update params or
submit anything. When cleanup is due it writes the cleanup plan and retires
nothing.

## Setup

Must be run as the `sbndpro` user — it has managed tokens configured, so
the setup script can fetch a bearer token with `htgettoken` alone, no `kinit`
needed. Clone the repo in your working area.

```bash
git clone https://github.com/cyanDash/poms_auto_submit.git
cd poms_auto_submit
source setup.sh
```

## Configure

Copy the `configs/config.ini` template to your own ini file to make changes
according to your campaign.

```ini
[poms]
experiment = sbnd
campaign_name = override_me
campaign_stage_name = override_me

[decision]
; what percentage of the total number of jobs must be completed before the
; next slice is submitted; 0-100
pct_complete_threshold = 70

; 0: keep 1 slice in flight at a time. 1: keep 2 slices in flight at a time.
submit_two_slices = 0

; total number of slices this campaign stage needs
max_splits = 5

; when true, a run is only a Test Launch: it submits once with the stage's
; test_param_overrides and does nothing else.
test_launch = 0

; when true, automatically build a Recovery Dataset and submit it once the
; Input Dataset is exhausted.
do_recovery = 1

; when true, automatically retire duplicate output files in SAM once the
; campaign is fully done (nothing is deleted from disk).
do_cleanup = 0

; when true, mirror every output definition from SBND SAM to SBN SAM.
do_migration = 0

; Optional alert mail: sent when a run crashes and on milestones (max_splits
; reached, recovery submitted, everything done).
[email]
; who receives the alert mail; leave empty to send none
to = you@example.org
```

Set `campaign_name`/`campaign_stage_name` to a campaign stage you own.

The script never writes to the ini. Everything it tracks itself lives in one state file per ini, `logs/<campaign_name>/state_<ini name>.json` (its sections are listed under **State File** in `CONTEXT.md`). Hand edits to it are described in each stage's troubleshooting. To stop a campaign, stop its cron job. To re-run an ini that Stage Wrap-up has switched off, set `"switch": true` in its state file.

`submit_two_slices = 1` implies a pro and a non-pro submission can be 
simultaneously run.

If your input dataset has 43k files and each job submits 10k files, then POMS will create 5 splits (slice 0-4). In that case `max_splits = 5`.

## Example workflow

Validate against a real campaign before trusting it unattended:

```bash
source setup.sh
./scripts/poms_auto_submit.py --config configs/<config file> --dry-run
```
`-c`/`--config` point at the config file to use. A dry run fetches
information about the currently active submissions and prints out what it
would do given this information. It does not submit a new slice, nor does it
update the parameters for a stage.

Check `logs/<campaign_name>/poms_auto_submit.log` for the logged progress/status/decision,
then run for real once manually and confirm in the POMS page that the submission goes out:

```bash
./scripts/poms_auto_submit.py -c configs/config.ini
```

Then wire it into cron. Open the crontab:
```bash
crontab -e
```

And paste the following script:
```cron
SHELL=/bin/bash
0 * * * * cd /path/to/poms_auto_submit && git checkout -q main && { source setup.sh && ./scripts/poms_auto_submit.py -c /path/to/config/file; } &>> /path/to/cron.out
```
Make appropriate changes for the file paths. You now have a crontab installed that runs at the first minute of every hour.

With `do_migration = 1`, check that sbndpro's `~/.k5login` lists the cron principal of the GPVM you install the crontab on (`sbndpro/cron/<host>.fnal.gov@FNAL.GOV`); without it the migration cannot SSH to the other GPVMs (see [SBN migration](docs/stages/migration.md#setup-once-per-cron-host)).

Keep `&>> /path/to/cron.out`. The script logs to `logs/<campaign_name>/poms_auto_submit.log` and mails an alert when a run fails (see `[email]` in `configs/config.ini` and docs/adr/0025), but both only start once the config is read. A bad ini, a missing Python module or a traceback at start-up reaches only stderr, so `cron.out` is where to look when a run did nothing. Redirect `source setup.sh` as well: it prints a few lines on every run, and cron mails any output that is not redirected.

The alert mail does not depend on cron: it goes to `[email] to` in the ini. Set up the crontab only after a manual run with `--dry-run` works, since a bad ini is a setup error the alert mail cannot report.

## Branches for special campaigns

`main` splits a campaign stage with whatever split type POMS already has. Two campaign styles need extra config keys that live only on their own branch, so check that branch out (and read its README and `configs/config.ini`) before using them:

- `input-dataset-per-slice`: each slice is its own pre-built SAM dataset, and the script sets the stage's Input Dataset before every submission (`input_dataset_template` in `[decision]`).
- `new-split-window`: the stage uses POMS's `new()` time-window split, and the script moves its start time forward for every submission (the `[split]` section).

# A note on the usage of LLM:
Approximately 99% of the code and commit messages in this repository are written by Claude.
I have tried my best to ensure transparency regarding the AI usage and also spent hours to ensure that this damn thing works.
I have also attached the CLAUDE.md and CONTEXT.md files so that if someone uses an LLM to explore this repo, the LLM can have a better idea about the domain-specific terms and the design decisions. To ensure efficient token usage and best coding practices while avoiding slop, I have taken the
help of [Matt Pocock's skills](https://github.com/mattpocock/skills). A tutorial for using the skills is linked [here](https://youtu.be/M6mYodf0dJM?si=BR_nni--bqirschO). These skills are a gateway to software development fundamentals, like **test-driven development**, **deep modular architecture** (fancy way of saying that your codebase should be dividable into interconnected submodules which are easy to understand in terms of what they do or depend on, but they hide away the complexities of implementation as much as possible) etc. I had the privilege of learning these concepts while working on this project and I hope you do as well.
