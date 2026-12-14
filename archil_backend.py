"""Archil disk/checkpoint/branch/sandbox backends (local stub + real Archil SDK)."""

import json
import os
import shutil
import tarfile
import tempfile
import time
from pathlib import Path
from typing import Any


class LocalArchilBackend:
    """Simulates Archil checkpoints and branches on local disk."""

    def __init__(self, trunk_dir: Path, work_dir: Path):
        self.trunk_dir = trunk_dir
        self.work_dir = work_dir
        self.checkpoints_dir = work_dir / "checkpoints"
        self.branches_dir = work_dir / "branches"
        self.checkpoints_dir.mkdir(parents=True, exist_ok=True)
        self.branches_dir.mkdir(parents=True, exist_ok=True)

    def checkpoint(self, name: str) -> dict[str, Any]:
        t0 = time.perf_counter()
        dst = self.checkpoints_dir / name
        if dst.exists():
            shutil.rmtree(dst)
        shutil.copytree(self.trunk_dir / "genome", dst / "genome")
        ms = round((time.perf_counter() - t0) * 1000, 1)
        return {"checkpoint": name, "path": dst, "wall_ms": ms}

    def branch(self, branch_name: str, from_checkpoint: str) -> dict[str, Any]:
        t0 = time.perf_counter()
        src = self.checkpoints_dir / from_checkpoint
        dst = self.branches_dir / branch_name
        if dst.exists():
            shutil.rmtree(dst)
        shutil.copytree(src / "genome", dst / "genome")
        ms = round((time.perf_counter() - t0) * 1000, 1)
        return {"branch": branch_name, "path": dst, "wall_ms": ms}

    def merge_genome(self, branch_name: str) -> None:
        src_genome = self.branches_dir / branch_name / "genome"
        dst_genome = self.trunk_dir / "genome"
        if dst_genome.exists():
            shutil.rmtree(dst_genome)
        shutil.copytree(src_genome, dst_genome)


class RealArchilBackend:
    """Runs Lineage on real Archil sandboxes using prepare-once, fork-per-variant."""

    REMOTE_DIR = "/workspace/lineage"

    def __init__(self, trunk_dir: Path, region: str = "aws-us-east-1"):
        import archil

        self.archil = archil
        self.trunk_dir = trunk_dir
        self.region = region
        api_key = os.environ.get("ARCHIL_API_KEY", "").strip()
        if not api_key:
            raise RuntimeError("ARCHIL_API_KEY is not set")
        archil.configure(api_key=api_key, region=region)
        self.trunk_sandbox = None
        self.branch_sandboxes: dict[str, Any] = {}

    def prepare_trunk(self) -> dict[str, Any]:
        t0 = time.perf_counter()
        env = {
            "GROQ_API_KEY": os.environ.get("GROQ_API_KEY", ""),
            "GROQ_MODEL": os.environ.get("GROQ_MODEL", "openai/gpt-oss-20b"),
        }
        sb = self.archil.create_sandbox(
            name=f"lineage-trunk-{int(time.time())}",
            vcpu_count=2,
            mem_size_mib=2048,
            env=env,
            max_ttl_seconds=1800,
            wait=True,
        )
        sb.exec(f"mkdir -p {self.REMOTE_DIR}")

        # Pack project files (excluding .archil_local, .git, __pycache__)
        with tempfile.NamedTemporaryFile(suffix=".tar.gz", delete=False) as tf:
            tar_path = Path(tf.name)
        try:
            with tarfile.open(tar_path, "w:gz") as tar:
                for item in ("runner.py", "mutations.py", "data", "eval", "genome"):
                    p = self.trunk_dir / item
                    if p.exists():
                        tar.add(p, arcname=item)
            sb.files.upload_file(str(tar_path), f"{self.REMOTE_DIR}/bundle.tar.gz")
        finally:
            tar_path.unlink(missing_ok=True)

        res = sb.exec(
            f"cd {self.REMOTE_DIR} && tar -xzf bundle.tar.gz && rm -f bundle.tar.gz && pip install -q duckdb",
            timeout_seconds=180,
        )
        if res.exit_code != 0:
            raise RuntimeError(f"Trunk setup failed: {res.stderr or res.stdout}")

        self.trunk_sandbox = sb
        return {"sandbox_id": sb.id, "wall_ms": round((time.perf_counter() - t0) * 1000, 1)}

    def checkpoint(self, name: str) -> dict[str, Any]:
        """Stop trunk sandbox so its root disk is checkpointed and ready to fork."""
        t0 = time.perf_counter()
        if self.trunk_sandbox is None:
            self.prepare_trunk()
        if self.trunk_sandbox.status == "running":
            self.trunk_sandbox.stop(wait=True)
        return {"checkpoint": name, "wall_ms": round((time.perf_counter() - t0) * 1000, 1)}

    def branch_and_score(self, branch_name: str, mut: dict[str, Any]) -> dict[str, Any]:
        """Fork trunk sandbox, apply mutation inside fork, and run runner.py --score train."""
        t0 = time.perf_counter()
        fork_sb = self.trunk_sandbox.fork(name=branch_name, wait=True)
        fork_ms = round((time.perf_counter() - t0) * 1000, 1)
        self.branch_sandboxes[branch_name] = fork_sb
        print(f"  archil fork {branch_name} ({fork_ms} ms, id={fork_sb.id}) -> {mut['id']}", flush=True)

        if fork_sb.status != "running":
            fork_sb.start(wait=True)

        # Apply mutation inside the forked sandbox
        mut_json = json.dumps(mut)
        apply_cmd = (
            f"python3 -c 'import json, pathlib; m=json.loads({json.dumps(mut_json)}); "
            f"p=pathlib.Path({json.dumps(self.REMOTE_DIR)}) / m[\"file\"]; "
            f"p.parent.mkdir(parents=True, exist_ok=True); "
            f"old=p.read_text() if p.exists() else \"\"; "
            f"new=(old + (\"\\n\" if old and not old.endswith(\"\\n\") else \"\") + m[\"content\"]) if m.get(\"mode\")==\"append\" else m[\"content\"]; "
            f"p.write_text(new)'"
        )
        r_mut = fork_sb.exec(apply_cmd, timeout_seconds=30)
        if r_mut.exit_code != 0:
            raise RuntimeError(f"Mutation apply failed in {branch_name}: {r_mut.stderr}")

        r_score = fork_sb.exec(
            f"cd {self.REMOTE_DIR} && python3 runner.py --score train --out /tmp/score.json",
            timeout_seconds=600,
        )
        if r_score.exit_code != 0:
            raise RuntimeError(f"Scoring failed in {branch_name}: {r_score.stderr or r_score.stdout}")

        with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as tf:
            local_out = Path(tf.name)
        try:
            fork_sb.files.download_file("/tmp/score.json", str(local_out))
            data = json.loads(local_out.read_text(encoding="utf-8"))
        finally:
            local_out.unlink(missing_ok=True)
        return data

    def score_trunk_split(self, split: str) -> dict[str, Any]:
        if self.trunk_sandbox is None:
            self.prepare_trunk()
        if self.trunk_sandbox.status != "running":
            self.trunk_sandbox.start(wait=True)
        r = self.trunk_sandbox.exec(
            f"cd {self.REMOTE_DIR} && python3 runner.py --score {split} --out /tmp/{split}.json",
            timeout_seconds=600,
        )
        if r.exit_code != 0:
            raise RuntimeError(f"Trunk {split} failed: {r.stderr or r.stdout}")
        with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as tf:
            local_out = Path(tf.name)
        try:
            self.trunk_sandbox.files.download_file(f"/tmp/{split}.json", str(local_out))
            return json.loads(local_out.read_text(encoding="utf-8"))
        finally:
            local_out.unlink(missing_ok=True)

    def merge_genome(self, branch_name: str, mut: dict[str, Any]) -> None:
        """Apply winning mutation to trunk_sandbox and local genome/."""
        if self.trunk_sandbox.status != "running":
            self.trunk_sandbox.start(wait=True)
        mut_json = json.dumps(mut)
        apply_cmd = (
            f"python3 -c 'import json, pathlib; m=json.loads({json.dumps(mut_json)}); "
            f"p=pathlib.Path({json.dumps(self.REMOTE_DIR)}) / m[\"file\"]; "
            f"p.parent.mkdir(parents=True, exist_ok=True); "
            f"old=p.read_text() if p.exists() else \"\"; "
            f"new=(old + (\"\\n\" if old and not old.endswith(\"\\n\") else \"\") + m[\"content\"]) if m.get(\"mode\")==\"append\" else m[\"content\"]; "
            f"p.write_text(new)'"
        )
        self.trunk_sandbox.exec(apply_cmd, timeout_seconds=30)

    def cleanup(self) -> None:
        for sb in self.branch_sandboxes.values():
            try:
                sb.delete()
            except Exception:
                pass
        if self.trunk_sandbox is not None:
            try:
                self.trunk_sandbox.delete()
            except Exception:
                pass
