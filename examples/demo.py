"""Offline walkthrough. Only the worker edits and usage records are simulated."""

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
CONTRACT = """# T001 — buffer allocation

## Files you own
- `buffer_size.py`

## Acceptance
Return the smallest multiple of eight at least as large as the input.
Inputs are non-negative integers. Zero and aligned lengths stay unchanged.
The implementer owns buffer_size.py. An independent tester owns test_size.py.
Changing the tests, introducing dependencies or merging requires human approval.
"""
TESTS = """import unittest
from buffer_size import allocate


class BufferTest(unittest.TestCase):
    def test_boundaries(self):
        for length, expected in [(0, 0), (1, 8), (8, 8), (9, 16)]:
            with self.subTest(length=length):
                self.assertEqual(allocate(length), expected)
"""


def demonstrate(root):
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("AW_", "GIT_"))}
    env.update(AW_REPO=str(root), PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1",
               GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")

    def run(*args, expected=0):
        result = subprocess.run(args, cwd=root, capture_output=True,
                                encoding="utf-8", env=env)
        if result.returncode != expected:
            raise RuntimeError(result.stdout + result.stderr)
        return result.stdout

    def script(name, *args, **kwargs):
        return run(sys.executable, SCRIPTS / name, *args, **kwargs)

    run("git", "init", "-b", "main")
    run("git", "config", "user.name", "Offline example")
    run("git", "config", "user.email", "demo@example.invalid")
    run("git", "commit", "--allow-empty", "-m", "Initialise")
    print(script("adopt.py", "--name", "buffer", "--no-slots", "--write"))
    with (root / "agent-workflow.toml").open("a", encoding="utf-8") as config:
        config.write("""
[protected]
files = ["test_size.py"]

[[gate]]
name = "boundaries"
run = "{python} -m unittest test_size"
timeout = 30
""")
    brief = root / "tasks/T001.md"
    brief.write_text(CONTRACT, encoding="utf-8")
    print(CONTRACT)
    (root / "test_size.py").write_text(TESTS, encoding="utf-8")
    run("git", "add", ".")
    run("git", "commit", "-m", "Define contract and independent tests")

    for expression, status in [("length // 8 * 8", 1), ("(length + 7) // 8 * 8", 0)]:
        (root / "buffer_size.py").write_text(
            f"def allocate(length):\n    return {expression}\n", encoding="utf-8")
        run("git", "add", "buffer_size.py")
        report = json.loads(script("verify_task.py", "T001", "--slot", root,
                                   "--base", "HEAD", "--brief", brief, "--json",
                                   expected=status))
        gate = next(c for c in report["checks"] if c["name"] == "gates")
        print(expression, report["verdict"], gate["detail"])
        if status and "AssertionError" not in str(gate["output"]):
            raise RuntimeError(report)

    runs = root / ".agents/runs/T001"
    runs.mkdir(parents=True, exist_ok=True)
    record = {"version": 1, "task": "T001", "model": "opencode-go/demo",
              "started_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
              "tokens": {"input": 10, "output": 5}}
    for i, item in enumerate([{**record, "cost": 0.25}, record], 1):
        (runs / f"{i}-demo.result.json").write_text(json.dumps(item), encoding="utf-8")
    print("Naive synthetic sum is 0.25. The second run has no price.")
    spend = script("oc.py", "spend")
    print(spend)
    if "INCOMPLETE: 1 Go run" not in spend:
        raise RuntimeError("Missing price went undetected")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="workflow example ") as directory:
        demonstrate(Path(directory))
