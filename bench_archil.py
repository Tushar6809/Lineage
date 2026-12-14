"""Fresh tiny benchmark on real Archil: 4 train + 4 holdout, 1 gen, 2 branches, openai/gpt-oss-120b."""

import json
import os
import tempfile
import time
from pathlib import Path
from typing import Any

from archil_backend import RealArchilBackend
from mutations import MUTATIONS
from runner import ROOT, load_env

BENCH_MODEL = "openai/gpt-oss-120b"
CACHE_DIR = ROOT / ".archil_bench" / "cache"
OUT_JSON = ROOT / "lineage_archil_bench.json"


def _exec_score(sb, split: str, qfile: str, out_name: str) -> dict[str, Any]:
    r = sb.exec(
        f"cd {RealArchilBackend.REMOTE_DIR} && python3 runner.py --score {split} --questions-file {qfile} --out /tmp/{out_name}",
        timeout_seconds=600,
    )
    if r.exit_code != 0:
        raise RuntimeError(f"Remote score {split} failed: {r.stderr or r.stdout}")
    with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as tf:
        local_out = Path(tf.name)
    try:
        sb.files.download_file(f"/tmp/{out_name}", str(local_out))
        data = json.loads(local_out.read_text(encoding="utf-8"))
    finally:
        local_out.unlink(missing_ok=True)
    (CACHE_DIR / out_name).write_text(json.dumps(data, indent=2), encoding="utf-8")
    return data


def _apply_mut_remote(sb, mut: dict[str, Any]) -> None:
    mut_json = json.dumps(mut)
    cmd = (
        f"python3 -c 'import json, pathlib; m=json.loads({json.dumps(mut_json)}); "
        f"p=pathlib.Path({json.dumps(RealArchilBackend.REMOTE_DIR)}) / m[\"file\"]; "
        f"p.parent.mkdir(parents=True, exist_ok=True); "
        f"old=p.read_text() if p.exists() else \"\"; "
        f"new=(old + (\"\\n\" if old and not old.endswith(\"\\n\") else \"\") + m[\"content\"]) if m.get(\"mode\")==\"append\" else m[\"content\"]; "
        f"p.write_text(new)'"
    )
    r = sb.exec(cmd, timeout_seconds=30)
    if r.exit_code != 0:
        raise RuntimeError(f"Remote mutation failed: {r.stderr}")


def main() -> None:
    load_env()
    os.environ["GROQ_MODEL"] = BENCH_MODEL
    CACHE_DIR.mkdir(parents=True, exist_ok=True)

    backend = RealArchilBackend(trunk_dir=ROOT)
    try:
        print(f"=== Archil Fresh Benchmark (model={BENCH_MODEL}) ===", flush=True)
        prep = backend.prepare_trunk()
        print(f"Trunk sandbox {prep['sandbox_id']} ready ({prep['wall_ms']} ms)", flush=True)

        gen0_train = _exec_score(backend.trunk_sandbox, "train", "eval/bench_train.jsonl", "gen0_train.json")
        gen0_holdout = _exec_score(backend.trunk_sandbox, "holdout", "eval/bench_holdout.jsonl", "gen0_holdout.json")
        prev_passed = {d["id"] for d in gen0_train["details"] if d["passed"]}
        print(f"Gen 0 train:   {gen0_train['passed']}/{gen0_train['total']} (tools={gen0_train['tool_calls']})", flush=True)
        print(f"Gen 0 holdout: {gen0_holdout['passed']}/{gen0_holdout['total']} (tools={gen0_holdout['tool_calls']})", flush=True)

        chk = backend.checkpoint("bench-gen-0")
        print(f"Checkpoint bench-gen-0 ({chk['wall_ms']} ms)", flush=True)

        candidates = MUTATIONS[:2]
        variants = []
        for idx, mut in enumerate(candidates, 1):
            bname = f"bench-gen1-b{idx}"
            t0 = time.perf_counter()
            fork_sb = backend.trunk_sandbox.fork(name=bname, wait=True)
            fork_ms = round((time.perf_counter() - t0) * 1000, 1)
            backend.branch_sandboxes[bname] = fork_sb
            if fork_sb.status != "running":
                fork_sb.start(wait=True)
            _apply_mut_remote(fork_sb, mut)
            res = _exec_score(fork_sb, "train", "eval/bench_train.jsonl", f"{bname}_train.json")
            passed_ids = {d["id"] for d in res["details"] if d["passed"]}
            print(f"  {bname} ({mut['id']}, fork={fork_ms} ms): {res['passed']}/{res['total']} (tools={res['tool_calls']})", flush=True)
            variants.append({
                "branch": bname,
                "mutation": mut["id"],
                "fork_ms": fork_ms,
                "passed": res["passed"],
                "total": res["total"],
                "score": res["score"],
                "tool_calls": res["tool_calls"],
                "passed_ids": passed_ids,
                "details": res["details"],
                "mut_obj": mut,
            })

        # Select winner on training only (highest passed, tie-break fewest tool_calls)
        variants.sort(key=lambda v: (-v["passed"], v["tool_calls"]))
        winner = variants[0]
        regressed = sorted(prev_passed - winner["passed_ids"])
        accepted = len(regressed) == 0

        if accepted:
            if backend.trunk_sandbox.status != "running":
                backend.trunk_sandbox.start(wait=True)
            _apply_mut_remote(backend.trunk_sandbox, winner["mut_obj"])
            print(f"WINNER on train: {winner['branch']} ({winner['mutation']}) -> MERGED", flush=True)
        else:
            print(f"WINNER on train: {winner['branch']} ({winner['mutation']}) -> REJECTED (regression={regressed})", flush=True)

        if backend.trunk_sandbox.status != "running":
            backend.trunk_sandbox.start(wait=True)
        gen1_holdout = _exec_score(backend.trunk_sandbox, "holdout", "eval/bench_holdout.jsonl", "gen1_holdout.json")
        print(f"Gen 1 holdout: {gen1_holdout['passed']}/{gen1_holdout['total']} (tools={gen1_holdout['tool_calls']})", flush=True)

        summary = {
            "model": BENCH_MODEL,
            "train_questions": [d["id"] for d in gen0_train["details"]],
            "holdout_questions": [d["id"] for d in gen0_holdout["details"]],
            "gen0_train": {"passed": gen0_train["passed"], "total": gen0_train["total"], "tool_calls": gen0_train["tool_calls"]},
            "gen0_holdout": {
                "passed": gen0_holdout["passed"],
                "total": gen0_holdout["total"],
                "tool_calls": gen0_holdout["tool_calls"],
                "details": gen0_holdout["details"],
            },
            "variants": [
                {k: v for k, v in var.items() if k not in ("passed_ids", "mut_obj")}
                for var in variants
            ],
            "winner_branch": winner["branch"],
            "winner_mutation": winner["mutation"],
            "accepted": accepted,
            "regressed": regressed,
            "gen1_holdout": {
                "passed": gen1_holdout["passed"],
                "total": gen1_holdout["total"],
                "tool_calls": gen1_holdout["tool_calls"],
                "details": gen1_holdout["details"],
            },
        }
        OUT_JSON.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    finally:
        backend.cleanup()


if __name__ == "__main__":
    main()
