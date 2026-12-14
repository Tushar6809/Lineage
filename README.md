# Lineage

**Point it at a messy database and the questions it can answer grow on their own, without anyone cleaning the data first.**

Test changes to a SQL agent without touching the original.

**Demo Video:** https://youtu.be/xyq9sTP0p4c

## Benchmark & Proof (Real Archil Sandboxes)

- On 4 held out questions, the baseline got 0/4 and the selected variant got 2/4. All 4 baseline failures were logged as empty SQL, so this run doesn't establish the change improved accuracy ([lineage_archil_bench.json](lineage_archil_bench.json)).
- **Training selection (`eval/bench_train.jsonl`)**: Both `Date parsing` (`m01_date_parsing`, 18 tool calls) and `Duplicate orders` (`m02_dedupe_orders`, 14 tool calls) scored `1/4`; `Duplicate orders` was kept via tie-break on fewest tool calls.
- **Archil Isolation Smoke Test** ([smoke_archil_result.json](smoke_archil_result.json)):
  - Checkpoint: `1947.4 ms` | Fork: `2394.8 ms`
  - Original trunk file after mutating fork: `trunk-v0` (unchanged)
  - Fork file after mutation: `fork-v1-mutated`

## How This Uses Archil

Lineage treats the agent's `genome/` (prompt, skills, Python tools, and lessons) as a copy-on-write filesystem on Archil:
1. **Checkpoint (`trunk.stop()`)**: Captures the current agent state before branching.
2. **Fork (`trunk.fork()`)**: Spawns isolated writable sandboxes (`bench-gen1-b1`, `bench-gen1-b2`) in parallel or sequence, each testing exactly one mutation from `mutations.py`.
3. **Deterministic Gate & Merge**: Every variant is scored against `data/warehouse.duckdb` using `eval/checker.py` (exact result-set comparison, no LLM judge). Regression and leakage checks gate every merge back into the trunk.

## Finite Mutation Catalogue (`mutations.py`)

Mutations are **rule-based and finite** (`MUTATIONS` in `mutations.py`), not model-generated. This is a deliberate design choice: the search is reproducible and the lineage is auditable.

## Quickstart

1. Install dependencies:
   ```bash
   pip install duckdb pytest archil
   ```
2. Copy `.env.example` to `.env` and fill in `GROQ_API_KEY` and `ARCHIL_API_KEY`.
3. Run the deterministic checker tests:
   ```bash
   python -m pytest tests/test_checker.py -v
   ```
4. Launch the Botanical Field Guide UI:
   ```bash
   python ui.py
   ```
   Open `http://127.0.0.1:8000`.
5. Run the Archil smoke test or benchmark:
   ```bash
   python smoke_archil.py
   python bench_archil.py
   ```
