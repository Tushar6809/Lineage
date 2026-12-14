"""Lineage breeder orchestrator: checkpoint, fork, mutate (rule-based), score, gate, merge, log."""

import argparse
import concurrent.futures
import difflib
import hashlib
import json
import os
from pathlib import Path
from typing import Any

from archil_backend import LocalArchilBackend, RealArchilBackend
from mutations import MUTATIONS
from runner import DEFAULT_DB, ROOT, load_env, score_split

MUTABLE_PREFIXES = ("genome/prompt.md", "genome/skills/", "genome/tools/", "genome/memory/lessons.md")


def _load_gold_values() -> set[str]:
    vals: set[str] = set()
    for split in ("train", "holdout"):
        p = ROOT / "eval" / "gold" / f"{split}.json"
        if not p.exists():
            continue
        data = json.loads(p.read_text(encoding="utf-8"))
        for item in data.values():
            for row in item.get("rows", []):
                for cell in row:
                    if isinstance(cell, (int, float)) and abs(cell) >= 100:
                        vals.add(str(cell))
    return vals


def _apply_mutation(branch_dir: Path, mut: dict[str, Any]) -> tuple[bool, str, str]:
    rel_path = str(mut.get("file", "")).lstrip("/")
    if not any(rel_path.startswith(p) for p in MUTABLE_PREFIXES) or ".." in rel_path:
        return False, f"rejected:scope ({rel_path})", ""

    target = branch_dir / rel_path
    old_text = target.read_text(encoding="utf-8") if target.exists() else ""
    mode = mut.get("mode", "replace")
    content = str(mut.get("content", ""))

    if mode == "append":
        if content.strip() in old_text:
            return False, "no_change", ""
        new_text = old_text + ("" if old_text.endswith("\n") or not old_text else "\n") + content
    else:
        new_text = content
        if new_text == old_text:
            return False, "no_change", ""

    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(new_text, encoding="utf-8")

    diff = "".join(
        difflib.unified_diff(
            old_text.splitlines(keepends=True),
            new_text.splitlines(keepends=True),
            fromfile=f"a/{rel_path}",
            tofile=f"b/{rel_path}",
        )
    )
    return True, "ok", diff


def _run_variant(
    backend: LocalArchilBackend,
    branch_name: str,
    chk_name: str,
    mut: dict[str, Any],
    cache_dir: Path,
) -> dict[str, Any]:
    existing_branch = backend.branches_dir / branch_name
    if (existing_branch / "genome").exists():
        branch_dir = existing_branch
        print(f"  branch {branch_name} (reusing existing) -> {mut['id']}", flush=True)
        ok, status, diff_text = True, "ok", ""
    else:
        b_info = backend.branch(branch_name, from_checkpoint=chk_name)
        branch_dir = b_info["path"]
        print(f"  branch {branch_name} created ({b_info['wall_ms']} ms) -> {mut['id']}", flush=True)
        ok, status, diff_text = _apply_mutation(branch_dir, mut)

    if not ok:
        return {
            "branch": branch_name,
            "accepted": False,
            "rejected_reason": status,
            "score_train": 0.0,
            "passed": 0,
            "failed": [],
            "passed_ids": set(),
            "tool_calls": 0,
            "wall_ms": 0,
            "mutation": mut,
            "diff": diff_text,
        }

    res = score_split(
        "train",
        genome_dir=branch_dir / "genome",
        db_path=DEFAULT_DB,
        cache_path=cache_dir / f"{branch_name}_train.jsonl",
    )
    passed_ids = {d["id"] for d in res["details"] if d["passed"]}
    print(f"  branch {branch_name} scored: {res['passed']}/{res['total']} ({res['score']:.2f}), tools={res['tool_calls']}", flush=True)
    return {
        "branch": branch_name,
        "accepted": True,
        "rejected_reason": None,
        "score_train": res["score"],
        "passed": res["passed"],
        "failed": res["failed"],
        "passed_ids": passed_ids,
        "tool_calls": res["tool_calls"],
        "wall_ms": res["wall_ms"],
        "mutation": mut,
        "diff": diff_text,
    }


def run_evolution(gens: int = 8, branches_per_gen: int = 6, workers: int = 1) -> None:
    load_env()
    if not os.environ.get("GROQ_API_KEY", "").strip():
        raise RuntimeError("GROQ_API_KEY is not set in .env")

    work_dir = ROOT / ".archil_local"
    cache_dir = work_dir / "cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    backend = LocalArchilBackend(trunk_dir=ROOT, work_dir=work_dir)
    gold_values = _load_gold_values()
    lineage: list[dict[str, Any]] = []
    applied_ids: set[str] = set()

    print("=== Generation 0 (baseline) ===", flush=True)
    gen0_train = score_split("train", genome_dir=ROOT / "genome", db_path=DEFAULT_DB, cache_path=cache_dir / "gen0_train.jsonl")
    gen0_holdout = score_split("holdout", genome_dir=ROOT / "genome", db_path=DEFAULT_DB, cache_path=cache_dir / "gen0_holdout.jsonl")
    prev_passed_ids = {d["id"] for d in gen0_train["details"] if d["passed"]}

    print(f"Gen 0 train:   {gen0_train['passed']}/{gen0_train['total']} ({gen0_train['score']:.2f})", flush=True)
    print(f"Gen 0 holdout: {gen0_holdout['passed']}/{gen0_holdout['total']} ({gen0_holdout['score']:.2f})", flush=True)

    lineage.append({
        "gen": 0,
        "parent_gen": None,
        "checkpoint": None,
        "branch": "trunk",
        "mutation": None,
        "score_train": gen0_train["score"],
        "score_holdout": gen0_holdout["score"],
        "passed": gen0_train["passed"],
        "failed": gen0_train["failed"],
        "wall_ms": gen0_train["wall_ms"],
        "tool_calls": gen0_train["tool_calls"],
        "accepted": True,
        "rejected_reason": None,
        "siblings": [],
    })

    for gen in range(1, gens + 1):
        candidates = [m for m in MUTATIONS if m["id"] not in applied_ids][:branches_per_gen]
        if not candidates:
            print(f"\nNo unused mutations left at generation {gen}; stopping.", flush=True)
            break

        print(f"\n=== Generation {gen} ===", flush=True)
        chk_name = f"gen-{gen - 1}"
        if (backend.checkpoints_dir / chk_name / "genome").exists():
            print(f"Checkpoint {chk_name} (reusing existing)", flush=True)
        else:
            chk = backend.checkpoint(chk_name)
            print(f"Checkpoint {chk_name} ({chk['wall_ms']} ms)", flush=True)

        results = []
        if workers <= 1:
            for i, mut in enumerate(candidates):
                results.append(_run_variant(backend, f"gen{gen}-b{i + 1}", chk_name, mut, cache_dir))
        else:
            with concurrent.futures.ThreadPoolExecutor(max_workers=min(workers, len(candidates))) as pool:
                futs = [
                    pool.submit(_run_variant, backend, f"gen{gen}-b{i + 1}", chk_name, mut, cache_dir)
                    for i, mut in enumerate(candidates)
                ]
                for fut in concurrent.futures.as_completed(futs):
                    results.append(fut.result())

        results.sort(key=lambda r: (-r["score_train"], r["tool_calls"]))
        winner = results[0]

        rejected_reason = winner["rejected_reason"]
        if winner["accepted"]:
            if not prev_passed_ids.issubset(winner["passed_ids"]):
                regressed = sorted(prev_passed_ids - winner["passed_ids"])
                rejected_reason = f"regression:{regressed}"
            elif any(v in str(winner["mutation"].get("content", "")) for v in gold_values):
                rejected_reason = "leakage"

        accepted = winner["accepted"] and rejected_reason is None
        if accepted:
            backend.merge_genome(winner["branch"])
            prev_passed_ids = winner["passed_ids"]
            applied_ids.add(winner["mutation"]["id"])
            print(f"MERGED {winner['branch']} ({winner['mutation']['id']}): {winner['passed']}/20 ({winner['score_train']:.2f})")
        else:
            print(f"REJECTED {winner['branch']} ({winner['mutation']['id']}): {rejected_reason}")

        diff_sha = hashlib.sha256(winner["diff"].encode("utf-8")).hexdigest()[:8] if winner["diff"] else ""
        lineage.append({
            "gen": gen,
            "parent_gen": gen - 1,
            "checkpoint": chk_name,
            "branch": winner["branch"],
            "mutation": {
                "id": winner["mutation"]["id"],
                "kind": winner["mutation"]["kind"],
                "file": winner["mutation"]["file"],
                "rationale": winner["mutation"]["rationale"],
                "diff_sha": diff_sha,
                "patch": winner["diff"],
            },
            "score_train": winner["score_train"],
            "passed": winner["passed"],
            "failed": winner["failed"],
            "wall_ms": winner["wall_ms"],
            "tool_calls": winner["tool_calls"],
            "accepted": accepted,
            "rejected_reason": rejected_reason,
            "siblings": [
                {
                    "branch": r["branch"],
                    "mutation_id": r["mutation"]["id"],
                    "score_train": r["score_train"],
                    "tool_calls": r["tool_calls"],
                }
                for r in results[1:]
            ],
        })
        (ROOT / "lineage.json").write_text(json.dumps(lineage, indent=2), encoding="utf-8")

    final_holdout = score_split(
        "holdout",
        genome_dir=ROOT / "genome",
        db_path=DEFAULT_DB,
        cache_path=cache_dir / f"gen{len(lineage) - 1}_holdout.jsonl",
    )
    print(f"\n=== Final Holdout (Gen {len(lineage) - 1}): {final_holdout['passed']}/{final_holdout['total']} ({final_holdout['score']:.2f}) ===", flush=True)
    lineage[-1]["score_holdout"] = final_holdout["score"]
    (ROOT / "lineage.json").write_text(json.dumps(lineage, indent=2), encoding="utf-8")


def run_evolution_archil(gens: int = 1, branches_per_gen: int = 2) -> None:
    load_env()
    if not os.environ.get("GROQ_API_KEY", "").strip():
        raise RuntimeError("GROQ_API_KEY is not set in .env")
    if not os.environ.get("ARCHIL_API_KEY", "").strip():
        raise RuntimeError("ARCHIL_API_KEY is not set in .env")

    backend = RealArchilBackend(trunk_dir=ROOT)
    gold_values = _load_gold_values()
    lineage: list[dict[str, Any]] = []
    applied_ids: set[str] = set()

    try:
        print("=== Archil Trunk Setup ===", flush=True)
        prep = backend.prepare_trunk()
        print(f"Trunk sandbox {prep['sandbox_id']} ready ({prep['wall_ms']} ms)", flush=True)

        print("=== Generation 0 (baseline on Archil) ===", flush=True)
        gen0_train = backend.score_trunk_split("train")
        gen0_holdout = backend.score_trunk_split("holdout")
        prev_passed_ids = {d["id"] for d in gen0_train["details"] if d["passed"]}
        print(f"Gen 0 train:   {gen0_train['passed']}/{gen0_train['total']} ({gen0_train['score']:.2f})", flush=True)
        print(f"Gen 0 holdout: {gen0_holdout['passed']}/{gen0_holdout['total']} ({gen0_holdout['score']:.2f})", flush=True)

        lineage.append({
            "gen": 0,
            "parent_gen": None,
            "checkpoint": None,
            "branch": "trunk",
            "mutation": None,
            "score_train": gen0_train["score"],
            "score_holdout": gen0_holdout["score"],
            "passed": gen0_train["passed"],
            "failed": gen0_train["failed"],
            "wall_ms": gen0_train["wall_ms"],
            "tool_calls": gen0_train["tool_calls"],
            "accepted": True,
            "rejected_reason": None,
            "siblings": [],
        })

        for gen in range(1, gens + 1):
            candidates = [m for m in MUTATIONS if m["id"] not in applied_ids][:branches_per_gen]
            if not candidates:
                break
            print(f"\n=== Generation {gen} (Archil) ===", flush=True)
            chk_name = f"gen-{gen - 1}"
            chk = backend.checkpoint(chk_name)
            print(f"Checkpoint {chk_name} ({chk['wall_ms']} ms)", flush=True)

            results = []
            for i, mut in enumerate(candidates):
                bname = f"gen{gen}-b{i + 1}"
                res = backend.branch_and_score(bname, mut)
                passed_ids = {d["id"] for d in res["details"] if d["passed"]}
                print(f"  archil {bname} ({mut['id']}): {res['passed']}/{res['total']} ({res['score']:.2f}), tools={res['tool_calls']}", flush=True)
                results.append({
                    "branch": bname,
                    "score_train": res["score"],
                    "passed": res["passed"],
                    "failed": res["failed"],
                    "passed_ids": passed_ids,
                    "tool_calls": res["tool_calls"],
                    "wall_ms": res["wall_ms"],
                    "mutation": mut,
                })

            results.sort(key=lambda r: (-r["score_train"], r["tool_calls"]))
            winner = results[0]
            rejected_reason = None
            if not prev_passed_ids.issubset(winner["passed_ids"]):
                rejected_reason = f"regression:{sorted(prev_passed_ids - winner['passed_ids'])}"
            elif any(v in str(winner["mutation"].get("content", "")) for v in gold_values):
                rejected_reason = "leakage"

            accepted = rejected_reason is None
            if accepted:
                backend.merge_genome(winner["branch"], winner["mutation"])
                prev_passed_ids = winner["passed_ids"]
                applied_ids.add(winner["mutation"]["id"])
                print(f"MERGED {winner['branch']} ({winner['mutation']['id']}): {winner['passed']}/20 ({winner['score_train']:.2f})", flush=True)
            else:
                print(f"REJECTED {winner['branch']} ({winner['mutation']['id']}): {rejected_reason}", flush=True)

            lineage.append({
                "gen": gen,
                "parent_gen": gen - 1,
                "checkpoint": chk_name,
                "branch": winner["branch"],
                "mutation": {
                    "id": winner["mutation"]["id"],
                    "kind": winner["mutation"]["kind"],
                    "file": winner["mutation"]["file"],
                    "rationale": winner["mutation"]["rationale"],
                },
                "score_train": winner["score_train"],
                "passed": winner["passed"],
                "failed": winner["failed"],
                "wall_ms": winner["wall_ms"],
                "tool_calls": winner["tool_calls"],
                "accepted": accepted,
                "rejected_reason": rejected_reason,
                "siblings": [
                    {"branch": r["branch"], "mutation_id": r["mutation"]["id"], "score_train": r["score_train"], "tool_calls": r["tool_calls"]}
                    for r in results[1:]
                ],
            })

        final_holdout = backend.score_trunk_split("holdout")
        print(f"\n=== Final Holdout (Archil Gen {len(lineage) - 1}): {final_holdout['passed']}/{final_holdout['total']} ({final_holdout['score']:.2f}) ===", flush=True)
        lineage[-1]["score_holdout"] = final_holdout["score"]
        (ROOT / "lineage_archil.json").write_text(json.dumps(lineage, indent=2), encoding="utf-8")
    finally:
        backend.cleanup()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--backend", choices=["local", "archil"], default="local")
    parser.add_argument("--gens", type=int, default=8)
    parser.add_argument("--branches", type=int, default=6)
    parser.add_argument("--workers", type=int, default=1)
    args = parser.parse_args()
    if args.backend == "archil":
        run_evolution_archil(gens=args.gens, branches_per_gen=args.branches)
    else:
        run_evolution(gens=args.gens, branches_per_gen=args.branches, workers=args.workers)


if __name__ == "__main__":
    main()
