#!/usr/bin/env python3
"""Run an unchanged public sample verifier in an offline Linux container.

Mount a Linux Python 3.13 verifier installation read-only. This checks the
separate verifier boundary; it does not run an agent or the full Harbor trial.
The pinned image must already be present: image pulls are an explicit setup step.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import uuid
import zipfile

from sample_validation import ROOT, SAMPLES, preflight, sample_dir

IMAGE = "python@sha256:9662417aace5ae7b8e2609cce472b72a8958e134ba372808abe9cc1a0c0125e6"
PROBE = r'''
import importlib.metadata,json,pathlib,sys
p=pathlib.Path
status=dict(line.split(':',1) for line in p('/proc/self/status').read_text().splitlines() if ':' in line)
report={'python':sys.version.split()[0], 'verifier_version':importlib.metadata.version('latch-eval-tools'),
        'network_interfaces':sorted(x.name for x in p('/sys/class/net').iterdir()),
        'effective_capabilities':status['CapEff'].strip(), 'no_new_privileges':status['NoNewPrivs'].strip(),
        'memory_max':p('/sys/fs/cgroup/memory.max').read_text().strip(),
        'cpu_max':p('/sys/fs/cgroup/cpu.max').read_text().strip(),
        'pids_max':p('/sys/fs/cgroup/pids.max').read_text().strip()}
assert report['verifier_version']=='0.4.60'
assert report['network_interfaces']==['lo']
assert int(report['effective_capabilities'],16)==0 and report['no_new_privileges']=='1'
assert report['memory_max']=='4294967296' and report['pids_max']=='128'
quota,period=map(int,report['cpu_max'].split()); assert quota==period
p('/logs/runtime-probe.json').write_text(json.dumps(report,indent=2)+'\n')
'''


def docker(args: list[str], *, timeout: int = 120) -> subprocess.CompletedProcess:
    return subprocess.run(["docker", *args], text=True, capture_output=True,
                          timeout=timeout, check=True)


def container_user(options: list[str], uid: int, gid: int) -> str:
    # Root inside a rootless daemon maps to its unprivileged host owner. Using
    # the host UID inside that namespace maps to a subordinate UID instead.
    return "0:0" if "name=rootless" in options else f"{uid}:{gid}"


def container_exists(name: str) -> bool:
    # A successful empty listing proves absence. An inspect error could instead
    # mean the daemon is unavailable and must not be mistaken for cleanup.
    return bool(docker(["container", "ls", "--all", "--quiet", "--filter",
                        f"name=^/{name}$"], timeout=10).stdout.strip())


def cleanup_container(name: str, created: bool) -> None:
    try:
        if created or container_exists(name):
            docker(["rm", "-f", name], timeout=30)
            if container_exists(name):
                raise RuntimeError(f"Container still exists after removal: {name}")
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError(f"Could not confirm container cleanup: {name}") from exc


def verify_vendor(vendor: Path, wheel: Path) -> int:
    """Verify actual mounted grader code against the published wheel."""
    count = 0
    with zipfile.ZipFile(wheel) as archive:
        for name in archive.namelist():
            if not name.startswith("latch_eval_tools/") or not name.endswith(".py"):
                continue
            candidate = vendor / name
            if not candidate.is_file() or hashlib.sha256(candidate.read_bytes()).digest() != \
                    hashlib.sha256(archive.read(name)).digest():
                raise ValueError(f"Mounted verifier code differs from the published wheel: {name}")
            count += 1
    if not count:
        raise ValueError("No verifier Python files found in wheel")
    return count


def run(sample: str, answer: Path, output: Path, vendor: Path, *, image: str = IMAGE) -> dict:
    if sys.platform != "linux":
        raise ValueError("Run this verifier on the Linux Docker host with Linux Python 3.13 dependencies")
    if not re.fullmatch(r"[A-Za-z0-9./_-]+@sha256:[0-9a-f]{64}", image):
        raise ValueError("Use an immutable image reference ending in @sha256:<64 hex digits>")
    source = preflight()
    if not source["source_verified"]:
        raise ValueError("Source preflight failed: " + "; ".join(source["errors"]))
    folder = sample_dir(sample)
    vendor = vendor.resolve(strict=True)
    verified_files = verify_vendor(vendor, folder / "tests/wheels/latch_eval_tools-0.4.60-py3-none-any.whl")
    raw = answer.read_bytes()
    if output.exists() and any(output.iterdir()):
        raise ValueError("Output directory must be empty")
    docker(["image", "inspect", image])  # Do not silently pull during validation.
    options = json.loads(docker(["info", "--format", "{{json .SecurityOptions}}"]).stdout)
    user = container_user(options, os.getuid(), os.getgid())
    output.mkdir(parents=True, exist_ok=True)
    output = output.resolve()
    for relative in ("workspace", "logs/verifier", "logs/artifacts", "runtime"):
        (output / relative).mkdir(parents=True, exist_ok=True)
    task = json.loads((folder / "tests/task.json").read_text())
    filename = Path(task["metadata"]["harbor_answer_path"]).name
    (output / "workspace" / filename).write_bytes(raw)
    (output / "runtime/probe.py").write_text(PROBE)
    name = "proteomics-verifier-" + uuid.uuid4().hex
    args = ["create", "--pull", "never", "--name", name, "--label", "proteomicsbench.public-verifier=true",
            "--network", "none", "--read-only", "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges", "--user", user,
            "--cpus", "1", "--memory", "4g", "--pids-limit", "128",
            "--tmpfs", "/tmp:rw,nosuid,nodev,size=256m",
            "-e", "PYTHONPATH=/opt/vendor", "-e", "HOME=/tmp",
            "-e", "MPLCONFIGDIR=/tmp/matplotlib", "-e", "LITELLM_LOCAL_MODEL_COST_MAP=True"]
    for host, target, readonly in ((folder / "tests", "/tests", True),
            (vendor, "/opt/vendor", True), (output / "workspace", "/workspace", True),
            (output / "runtime", "/runtime", True), (output / "logs", "/logs", False)):
        if "," in str(host):
            raise ValueError("Docker mount paths cannot contain commas")
        args += ["--mount", f"type=bind,src={host.resolve()},dst={target}" + (",readonly" if readonly else "")]
    args += [image, "bash", "-c", "python /runtime/probe.py && bash /tests/test.sh"]
    created = False
    try:
        docker(args)
        created = True
        inspect = json.loads(docker(["inspect", name]).stdout)[0]
        (output / "container-config.json").write_text(json.dumps({
            "image": inspect["Image"], "network_mode": inspect["HostConfig"]["NetworkMode"],
            "readonly_root": inspect["HostConfig"]["ReadonlyRootfs"],
            "user": inspect["Config"]["User"], "security_options": inspect["HostConfig"]["SecurityOpt"],
            "capabilities_dropped": inspect["HostConfig"]["CapDrop"],
            "mounts": inspect["Mounts"]}, indent=2) + "\n")
        completed = subprocess.run(["docker", "start", "-a", name], text=True,
                                   capture_output=True, timeout=120, check=False)
        (output / "stdout.log").write_text(completed.stdout)
        (output / "stderr.log").write_text(completed.stderr)
        state = json.loads(docker(["inspect", name]).stdout)[0]["State"]
        summary = {"sample": sample, "image": image, "source_revision": source["source_revision"],
                   "rootless": "name=rootless" in options, "container_user": user,
                   "verified_vendor_files": verified_files, "answer_sha256": hashlib.sha256(raw).hexdigest(),
                   "container_exit_code": state["ExitCode"], "task_success": False,
                   "diagnostic_reward": None, "grading_status": "execution_error",
                   "scope": "isolated separate verifier; no agent or full Harbor trial"}
        if completed.returncode == 0 and state["ExitCode"] == 0:
            result = json.loads((output / "logs/verifier/grader_result.json").read_text())
            reward = float((output / "logs/verifier/reward.txt").read_text())
            if type(result["passed"]) is not bool or not math.isfinite(reward) or not 0 <= reward <= 1:
                raise ValueError("Invalid verifier pass/reward contract")
            summary.update(task_success=result["passed"], diagnostic_reward=reward, grading_status="graded")
        (output / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
        return summary
    finally:
        # Also discover a uniquely named container if create timed out after
        # dispatch, then remove only that container. Never prune shared images.
        cleanup_container(name, created)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sample", choices=SAMPLES)
    parser.add_argument("answer", type=Path)
    parser.add_argument("--vendor-site-packages", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--image", default=IMAGE)
    args = parser.parse_args()
    try:
        summary = run(args.sample, args.answer, args.output, args.vendor_site_packages, image=args.image)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        parser.exit(2, f"Isolated verification failed: {exc}\n")
    print(json.dumps(summary, indent=2))
    return 0 if summary["grading_status"] == "graded" else 1


if __name__ == "__main__":
    raise SystemExit(main())
