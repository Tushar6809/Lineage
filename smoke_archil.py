"""No-model smoke test on real Archil: checkpoint, fork, mutate fork, verify trunk unchanged."""

import json
import os
import time
from pathlib import Path

import archil
from runner import load_env


def main() -> None:
    load_env()
    api_key = os.environ.get("ARCHIL_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("ARCHIL_API_KEY is not set")

    archil.configure(api_key=api_key, region="aws-us-east-1")

    trunk = None
    fork = None
    try:
        t0 = time.perf_counter()
        trunk = archil.create_sandbox(
            name=f"lineage-smoke-trunk-{int(time.time())}",
            vcpu_count=2,
            mem_size_mib=1024,
            max_ttl_seconds=300,
            wait=True,
        )
        create_ms = round((time.perf_counter() - t0) * 1000, 1)

        trunk.exec("echo 'trunk-v0' > /tmp/lineage_smoke.txt", timeout_seconds=30)

        t1 = time.perf_counter()
        trunk.stop(wait=True)
        checkpoint_ms = round((time.perf_counter() - t1) * 1000, 1)

        t2 = time.perf_counter()
        fork = trunk.fork(name=f"lineage-smoke-fork-{int(time.time())}", wait=True)
        fork_ms = round((time.perf_counter() - t2) * 1000, 1)

        if fork.status != "running":
            fork.start(wait=True)
        fork.exec("echo 'fork-v1-mutated' > /tmp/lineage_smoke.txt", timeout_seconds=30)
        fork_val = fork.exec("cat /tmp/lineage_smoke.txt", timeout_seconds=30).stdout.strip()

        trunk.start(wait=True)
        trunk_val = trunk.exec("cat /tmp/lineage_smoke.txt", timeout_seconds=30).stdout.strip()

        result = {
            "ok": trunk_val == "trunk-v0" and fork_val == "fork-v1-mutated",
            "trunk_id": trunk.id,
            "fork_id": fork.id,
            "create_ms": create_ms,
            "checkpoint_ms": checkpoint_ms,
            "fork_ms": fork_ms,
            "trunk_file_after_fork_mutation": trunk_val,
            "fork_file_after_mutation": fork_val,
        }
        Path("smoke_archil_result.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
        print(json.dumps(result, indent=2))
        if not result["ok"]:
            raise RuntimeError("Isolation check failed!")
    finally:
        for sb in (fork, trunk):
            if sb is not None:
                try:
                    sb.delete()
                except Exception:
                    pass


if __name__ == "__main__":
    main()
