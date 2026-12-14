# Lineage: a self-breeding agent on an Archil disk

Build spec. Working name **Lineage**. Target: Archil Holiday Hackathon, submissions close Dec 14, 11:59pm PT (Dec 15, 1:29pm IST).

## The pitch in one sentence

An agent whose entire body lives on one Archil disk, and which improves itself by forking that disk six ways per generation, scoring each fork on a fixed task set, and merging the winner back into the trunk.

The disk is the genome. A branch is a generation. A checkpoint is the undo log.

## Why this shape and not another agent

The panel judges three things: most creative agent project, best use of Archil sandboxes or file systems, best technical execution. Their CEO's pinned essay is titled "The file system is the agent." Eight public repos for this hackathon are already "agent with disk-backed memory."

Memory alone will not place. What places is an agent where forking the disk *is* the improvement mechanism, with a hard number on screen: generation 0 scores 2/10 on questions it never trained on, generation 7 scores 8/10, and the whole lineage is readable as files.

## Architecture

One disk, `dsk-lineage`. Nothing runs on a server. The orchestrator is a script that drives Archil; every piece of state it touches is a file on the disk.

```
/mnt/archil/
├── genome/                    the only mutable part
│   ├── prompt.md              solver system prompt, under 2 KB
│   ├── skills/                5 markdown playbooks
│   │   ├── schema_notes.md
│   │   ├── join_patterns.md
│   │   ├── date_handling.md
│   │   ├── null_rules.md
│   │   └── answer_format.md
│   ├── tools/                 python tools the solver can call
│   │   ├── run_sql.py
│   │   ├── describe_table.py
│   │   └── sample_rows.py
│   └── memory/
│       ├── log.jsonl          append-only: question, query, rows, verdict
│       └── lessons.md         distilled rules carried forward
├── data/
│   └── warehouse.duckdb       the messy warehouse, read-only to the solver
├── eval/
│   ├── train.jsonl            20 questions, no answers
│   ├── gold/train.json        20 expected result sets
│   └── checker.py             deterministic result-set comparison
├── lineage.json               every generation: parent, mutation, score, diff
├── runner.py                  harness: answers one question using the genome
├── orchestrator.py            the breeder: checkpoint, fork, score, merge
└── README.md
```

`genome/` is the only directory a mutation may touch. `runner.py`, `checker.py`, `orchestrator.py`, `eval/` and `data/` are frozen for the whole run. That boundary is the safety rail: a bad generation can make the agent worse, it cannot make the experiment meaningless.

## Components

| Path | Job | Frozen |
| --- | --- | --- |
| `runner.py` | Loads `genome/`, answers one question with a small tool loop over four tools: `run_sql`, `describe_table`, `sample_rows`, `write_lesson`. Returns SQL plus a short answer. | yes |
| `checker.py` | Executes the returned SQL against `warehouse.duckdb` and compares the result set to gold. Exact match, order-insensitive unless the question asks for ORDER BY. No model judge. | yes |
| `orchestrator.py` | The loop: checkpoint, fork, mutate, score, select, merge, log. | yes |
| `genome/prompt.md` | Persona, output contract, which skill to read when. | mutable |
| `genome/skills/*.md` | Playbooks: dates, NULLs, joins, currency, dedupe, formatting. | mutable |
| `genome/tools/*.py` | Extra capabilities, e.g. `profile_column.py` returning distinct values and null counts. | mutable |
| `genome/memory/` | The only thing that persists inside a run. Lessons written here are what make it feel like it remembers. | mutable |

The solver never gets bash. It gets four Python tools and a read-only warehouse. That is what keeps `eval/gold/` out of reach and makes the score mean something.

## The loop

```
trunk = dsk-lineage
for gen in 1..8:
    chk   = checkpoint(trunk, f"gen-{gen-1}")                    # ~13 ms
    forks = [branch(trunk, f"gen{gen}-b{i}", from=chk) for i in 1..6]   # ~33 ms each
    for fork in forks, in parallel:
        diff = mutator(genome, last_gen_failures)                # exactly one change
        apply diff inside fork/genome
        score_train = run_all(fork, eval/train.jsonl)            # own sandbox, own exec
    winner = best score_train, tie-break on fewest tool calls
    if winner fails a gate: log rejected, leave trunk alone, next generation
    else: merge winner diff into trunk/genome, append record to lineage.json
```

Each variant runs inside its own sandbox fork, so one that hangs or crashes cannot touch its siblings. Killing two sandboxes mid-generation is a supported event, not an incident.

### How a variant actually runs

`sandbox.exec("python3 runner.py --score train")` inside the fork. Sandbox exec has no 5-minute cap, no 100 KB command limit and no 4 MiB output truncation, all of which `disk.exec` has.

`disk.exec` takes a disk ID and mounts that disk at `/mnt/archil`. It has **no branch parameter** in the API reference, on either the single-disk or the multi-disk endpoint. So "run the harness against branch `gen7-b3`" is not one call, and a coding agent that assumes otherwise will lose hours exactly here.

Two supported routes:

1. **Sandbox fork, use this.** Create one breeder sandbox whose root filesystem holds the genome. `stop()` it, then `fork()` six times. The fork checkpoints the root disk and branches it, about 13 ms plus about 33 ms. Each fork gets its own writable copy and its own `exec`. This is Archil's own documented prepare-once, fork-per-attempt pattern.
2. **Disk branch plus a FUSE mount.** `archil branches create ... --from-checkpoint gen-7`, then `archil mount --branch gen7-b3` inside a sandbox or on your machine. More moving parts, needs the client and a token inside the sandbox. Keep it as the fallback.

Use `disk.exec` for trunk-side one-offs: inspect the genome, run a single question, test the checker.

## Archil specifics

Verified against `docs.archil.com` and `archil.com/pricing` on Dec 12, 2026.

**Primitives**

- Checkpoint: about 13 ms at the median, regardless of disk size.
- Branch: about 33 ms at the median, regardless of disk size.
- Branches form a tree. Every branch records the checkpoint on its parent it forked from.
- Branches and checkpoints are on every plan; Archil-managed disks use the format that supports them.
- `archil diff` (client v0.10.7+) shows changes between two checkpoints, git-diff format, `git apply` compatible, and works on an unmounted disk with an API key.

**Limits that shape the design**

| Limit | Value | Consequence |
| --- | --- | --- |
| `disk.exec` time per command | 5 minutes, then 504 and the command is stopped | Never score a 20-question set in one `disk.exec` |
| `disk.exec` command length | 100 KiB | Put the loop in a file on the disk, not in the command string |
| `disk.exec` output | first 4 MiB of stdout and stderr | Write results to the disk, read the summary |
| Sandbox session | 24 hours, 30 minutes on Free | Enough for a whole generation |
| Free plan | 1,000 tool calls, 5 file systems, 1 hour of sandboxes | Joining the hackathon gives $100 of credits; join first, then build |
| Free plan egress | managed allowlist of registries, git hosts and model APIs | Fine for pip and the model API, not for arbitrary URLs |
| Branch deletion | not supported yet | Plan the branch count up front |

That last one matters. Eight generations times six branches is 48 branches that cannot be deleted. Keep the count at six per generation and cap the run at eight generations, or fork fewer per generation. Say the number out loud in the video; it is a real design constraint and the panel will recognise it.

**Three gotchas a November team had to build around**

- **Directory listings are cached for up to five minutes** per client. A branch mounted in a fresh sandbox sees its own files, but a long-lived mount will not see files another client wrote. Mitigation: do not share one mount across variants, and use `archil set-cache-expiry 0` or `archil invalidate-cache` when a mount must see outside writes.
- **Renames are atomic on the disk, but a client's cached view can lag**, and rename-over-an-open-file has historically been the crash case (fixed in client v0.10.7). Mitigation: every mutation writes a new file and renames it into place, one writer per path, no shared mount across variants, and pin the client version.
- **Hard links (`link()`) can return the wrong content across clients.** The docs list `ln` as supported, so this is a report from a team rather than a documented bug, but it is cheap to avoid: never hard-link anything in `genome/`. Copy the file. The genome is kilobytes.

**Cost**

Serverless tool calls are $0.05 per 1,000, execution included; LLM inference is not. A full eight-generation run is a few hundred tool calls plus model tokens. The $100 credits cover it many times over.

## The task set

Twenty training questions over one messy DuckDB file, plus ten held-out questions no generation ever trains on.

Why DuckDB: one file, no server, real SQL, and the same file runs inside a sandbox and on your laptop. Build the warehouse once, freeze it, never touch it again.

Make the warehouse messy on purpose. This is where the headroom comes from:

- `orders.order_date` in three formats: ISO, `DD/MM/YYYY`, `MM-DD-YY`
- `customers.status` with `Active`, `active`, `ACTIVE`, `Active ` (trailing space)
- `orders.amount_cents` in cents, `payments.amount` in dollars
- 4% of `orders.customer_id` pointing at customers that do not exist
- duplicate `orders` rows differing only by `updated_at`
- `products.category` NULL for a third of rows
- one table with a trailing space in its name, one column literally named `date`

Twenty questions, each testing one thing: revenue by month with mixed date formats, top customers excluding orphans, month-over-month growth, first purchase per customer, category share with NULLs bucketed, refund rate, dedupe before aggregating, and so on. Write them so that a naive correct-looking query fails: that is the headroom.

The checker is exact. Run the candidate SQL, compare the result set to gold, pass or fail. No model judge anywhere in the scoring path. This is the single most important decision in the build: a model judge makes the demo unfalsifiable, a deterministic checker makes the number on screen a fact.

Holdout: ten questions of the same kinds, different numbers. Gold lives in the orchestrator's config, not on the disk, and is mounted only at scoring time. Add a leak check: before accepting a merge, grep the genome for any gold value. A mutation that hardcodes `48213.55` gets rejected.

## Mutation space

Narrow on purpose. Six branches, one change each, or the experiment tells you nothing.

| Kind | Shape | Limit |
| --- | --- | --- |
| `skill_rewrite` | Rewrite one file in `genome/skills/` | 4 KB |
| `prompt_edit` | Edit one section of `genome/prompt.md` | 500 chars changed |
| `tool_add` | Add one Python file to `genome/tools/`, with a docstring the solver can read | 2 KB |
| `tool_rewrite` | Rewrite one existing tool | 2 KB |
| `lesson_add` | Append one rule to `genome/memory/lessons.md` | 200 chars |

The mutator sees the current genome, the train score, and the failing questions with expected versus actual result sets. It never sees holdout. It returns a unified diff plus a one-line rationale. The diff is applied with `git apply`. Anything touching a frozen path is rejected before scoring.

Why narrow: a mutator allowed to rewrite the harness will "fix" the score by editing the checker. A one-file, one-change budget also makes every generation legible in a 60-second video, and gives you a clean sentence for the README: the agent is learning playbooks and tools, not being retrained.

## Scoring and selection

```
score_train = passed / 20
select      = highest score_train, tie-break on fewest tool calls
holdout     = measured on the trunk only, at gen 0 and at the final generation
```

Selection uses training questions only. Holdout is a measurement, never a selection signal, or the number is fake. Say that out loud in the video. It is the difference between a demo and a benchmark.

Two gates before any merge:

1. **No regression.** Every question that passed in the previous generation must still pass. Aggregate score can rise while a specific question breaks; this stops that.
2. **No leakage.** No gold value appears anywhere in the genome.

A failed gate logs the branch as `rejected` with a reason, and the trunk stays untouched.

## lineage.json

One object per generation. This file is the product as much as the code is.

```json
{
  "gen": 7,
  "parent_gen": 6,
  "checkpoint": "gen-6",
  "branch": "gen7-b3",
  "mutation": {
    "kind": "skill_rewrite",
    "file": "genome/skills/date_handling.md",
    "rationale": "3 date failures all came from DD/MM/YYYY; the rule never said to try both orders and compare row counts",
    "diff_sha": "9f2c...",
    "patch": "--- a/genome/skills/date_handling.md\n+++ b/genome/skills/date_handling.md\n@@ ..."
  },
  "score_train": 0.80,
  "passed": 16,
  "failed": ["t04", "t11", "t17", "t19"],
  "wall_ms": 41230,
  "tool_calls": 214,
  "accepted": true,
  "rejected_reason": null,
  "siblings": [
    {"branch": "gen7-b1", "score_train": 0.70},
    {"branch": "gen7-b2", "score_train": 0.75}
  ]
}
```

Keep the full patch text in the record. It is small, and it means the entire evolutionary history can be replayed from one file.

## Failure plan

| Failure | Handling |
| --- | --- |
| A mutation breaks `runner.py` on import | Frozen-path check rejects it before scoring. If one slips through, the variant scores 0 with its traceback in the record. |
| A variant hangs | 180 s wall clock per variant, then kill the sandbox. Score 0, branch logged `timeout`. |
| A variant writes outside `genome/` | Diff the fork against its base after scoring; any out-of-bounds path marks the branch `rejected:scope`. |
| A fork fails to boot | Retry once, then mark the generation degraded and select from the survivors. One bad fork never kills the loop. |
| The winner is identical to the trunk | `accepted: false, reason: no_change`, and the next mutator is told to try a different file. |
| The trunk gets corrupted | Checkpoint before every generation. `archil branches create ... --from-checkpoint gen-6` restores the previous generation in about 33 ms. This is the undo log. |
| Gen 8 is worse than gen 0 | Report it. A flat or declining line with a clear lineage is a better submission than an invented number. |
| You run out of branch budget | Branches cannot be deleted yet. Six per generation, eight generations, then stop. Rehearse the final run on a copy of the disk. |

## The sixty-second demo

Record screen only, terminal large, no face cam. Every number below is one you will actually have.

| Time | On screen | Voiceover |
| --- | --- | --- |
| 0:00-0:06 | `disk.exec "tree /mnt/archil -L 2"` | "This agent has no server. Its whole body is one disk: prompt, skills, tools, memory." |
| 0:06-0:14 | Open `genome/skills/date_handling.md`, then `lineage.json` | "It gets better by forking that disk. A branch is a generation, a checkpoint is the undo log." |
| 0:14-0:22 | Terminal: orchestrator starts, six `branch created` lines appear with ms timings | "Six variants per generation. Checkpoint is thirteen milliseconds, a branch is thirty-three, whatever the disk size." |
| 0:22-0:32 | `git diff` in branch 3: one skill file, five lines changed, rationale printed above | "Each variant changes exactly one thing. Here it rewrites the date rule, because three questions failed on DD/MM/YYYY." |
| 0:32-0:44 | Six-row score table filling in: 12, 14, 15, 16, 15, 13 out of 20 | "Every variant runs against twenty questions in its own sandbox. A deterministic checker scores it. No model judge." |
| 0:44-0:52 | `lineage.json` scroll: gen 0 to gen 7, score climbing; then the holdout line | "Generation zero answered two of ten held-out questions. Generation seven answered eight. It never trained on those." |
| 0:52-1:00 | Kill two sandboxes mid-run, loop continues; then `branch --from-checkpoint gen-6` | "Kill two sandboxes mid-run and nothing is lost. Roll the whole agent back a generation in thirty-three milliseconds." |

Cut anything that does not fit. The holdout number at 0:44 is the shot that wins or loses it; if the run is tight, start the video at 0:38.

## Submission checklist

All four are mandatory. Miss one and the entry does not count.

- [ ] **Built on Archil.** Disks, sandboxes or tool calls. Say how in the README and in the video.
- [ ] **Public GitHub repo**, README states what it does and how to run it.
- [ ] **Public or unlisted YouTube video**, 1 to 2 minutes, anyone with the link can watch.
- [ ] **Public X post** linking the repo and the video, tagging `@archildata`, with `#ArchilHolidayHack`. The post is the entry.

Practical extras:

- [ ] README opens with the holdout number, not with the architecture.
- [ ] README has a "How this uses Archil" section naming checkpoints, branches and sandbox forks, with the millisecond figures.
- [ ] `lineage.json` from the real run is committed, so a judge can read the whole evolution without running anything.
- [ ] A 30-second clip of the fork-and-score loop, in case the judge only watches the first half.
- [ ] Post it on Dec 14 your time, not Dec 15 morning. 11:59pm PT is 1:29pm IST on Dec 15, and you do not want a timezone argument with a deadline.

## What not to build

Each of these has a specific reason, not a vibe.

- **A chatbot with disk-backed memory.** Eight public repos already are this. It does not place.
- **A swarm of agents talking to each other.** Archil's own team has written that colocating many agents is mostly noise next to giving them shared data. Coordination is not the wedge; branching is.
- **Anything that needs fine-tuning or a GPU.** You have a day and no training budget.
- **A loop scored by an LLM judge.** It cannot be verified on camera, and a judge who reads the code will discount the number.
- **A web UI.** The terminal is the demo. A UI eats the day and adds nothing the panel is scoring.
- **A general computer-use agent.** Too many failure modes, and the free plan's egress allowlist will fight you.
- **Real-world side effects** (sending email, buying things). Every extra surface is a way to fail on camera.

## Build order, one day

Assumes a 10 to 12 hour day. Each block ends with something runnable.

1. **Hour 0-1: ground.** Join the hackathon, confirm the $100 credits, `npm i disk`, create the disk, `disk.exec "echo ok"`. Read the branches page and the parallel-agents guide once.
2. **Hour 1-3: the warehouse and the gold set.** Generate `warehouse.duckdb` with the messiness above. Write 20 train questions plus gold, and 10 holdout plus gold. Freeze it.
3. **Hour 3-4: the harness.** `runner.py` with four tools, `checker.py` with exact comparison. Prove a baseline: gen 0 scores something honest, even if it is 6/20 on train and 2/10 on holdout.
4. **Hour 4-6: the breeder.** Checkpoint, six branches, one mutation each, score, select, merge, append to `lineage.json`. Get one generation working end to end before adding gates.
5. **Hour 6-7: the gates.** Regression check, leakage check, timeouts, out-of-bounds check. These are what make the run trustworthy and they are cheap.
6. **Hour 7-9: the real run.** Eight generations unattended. Watch it. This produces the number.
7. **Hour 9-10: README, `lineage.json` committed, video recorded from a clean run.**
8. **Hour 10-11: post on X, link both, tag, submit.**

If you are behind at hour 6, cut generations to five, not the gates.

## Definition of done

- Gen 0 and gen 7 holdout numbers exist and came from the real run.
- `lineage.json` has eight records with patches.
- A stranger can clone the repo, put an API key in `.env`, and reproduce the run with one command.
- The video shows the fork, the diff, the score table and the holdout line.
