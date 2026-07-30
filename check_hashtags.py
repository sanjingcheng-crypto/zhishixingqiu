from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo


ROOT = Path(__file__).resolve().parent
CONFIG_PATH = ROOT / "config.json"
STATE_PATH = ROOT / "state.json"
ZSXQ_CLI = Path(r"C:\Users\Administrator\AppData\Local\pnpm\bin\zsxq-cli.CMD")
NODE_DIRS = [
    Path(r"C:\Program Files\nodejs"),
    Path(r"C:\Users\Administrator\.cache\codex-runtimes\codex-primary-runtime\dependencies\node\bin"),
]


def now_iso() -> str:
    return datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(timespec="seconds")


def read_json(path: Path, default: dict) -> dict:
    if not path.exists():
        return default
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def write_json(path: Path, value: dict) -> None:
    temporary = path.with_suffix(path.suffix + ".tmp")
    with temporary.open("w", encoding="utf-8", newline="\n") as handle:
        json.dump(value, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    os.replace(temporary, path)


def fetch_counts(group_id: str) -> dict[str, dict]:
    if not ZSXQ_CLI.exists():
        raise RuntimeError(f"zsxq-cli not found: {ZSXQ_CLI}")

    env = os.environ.copy()
    existing_path = env.get("PATH", "")
    env["PATH"] = os.pathsep.join(str(path) for path in NODE_DIRS) + os.pathsep + existing_path
    command = (
        f'"{ZSXQ_CLI}" group +hashtags '
        f'--group-id {group_id} --json'
    )
    completed = subprocess.run(
        command,
        shell=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        timeout=45,
        check=False,
    )
    if completed.returncode != 0:
        message = (completed.stderr or completed.stdout).strip()
        raise RuntimeError(message or f"zsxq-cli exited with {completed.returncode}")

    payload = json.loads(completed.stdout)
    if not payload.get("success"):
        raise RuntimeError(payload.get("error") or "Knowledge Planet request failed")

    counts: dict[str, dict] = {}
    for hashtag in payload.get("hashtags", []):
        hashtag_id = str(hashtag["hashtag_id"])
        counts[hashtag_id] = {
            "title": hashtag.get("title", ""),
            "topics_count": int(hashtag.get("topics_count", 0)),
        }
    return counts


def compare_counts(baseline: dict[str, dict], observed: dict[str, dict]) -> list[dict]:
    changes: list[dict] = []
    for hashtag_id in sorted(set(baseline) | set(observed)):
        before = baseline.get(hashtag_id, {})
        after = observed.get(hashtag_id, {})
        old_count = int(before.get("topics_count", 0))
        new_count = int(after.get("topics_count", 0))
        if old_count != new_count:
            changes.append(
                {
                    "hashtag_id": hashtag_id,
                    "title": after.get("title") or before.get("title", ""),
                    "before": old_count,
                    "after": new_count,
                    "delta": new_count - old_count,
                }
            )
    return changes


def check() -> dict:
    config = read_json(CONFIG_PATH, {})
    group_id = str(config["group_id"])
    observed = fetch_counts(group_id)
    state = read_json(STATE_PATH, {})
    checked_at = now_iso()

    if not state.get("baseline"):
        state = {
            "group_id": group_id,
            "baseline": observed,
            "observed": observed,
            "pending_changes": [],
            "sent_topic_ids": [],
            "initialized_at": checked_at,
            "last_checked_at": checked_at,
        }
        write_json(STATE_PATH, state)
        return {
            "status": "baseline_initialized",
            "checked_at": checked_at,
            "hashtag_count": len(observed),
            "topics_in_tag_counts": sum(item["topics_count"] for item in observed.values()),
        }

    changes = compare_counts(state["baseline"], observed)
    state["observed"] = observed
    state["pending_changes"] = changes
    state["last_checked_at"] = checked_at
    write_json(STATE_PATH, state)
    return {
        "status": "change_detected" if changes else "unchanged",
        "checked_at": checked_at,
        "changes": changes,
    }


def commit(topic_id: str | None) -> dict:
    state = read_json(STATE_PATH, {})
    if not state.get("observed"):
        raise RuntimeError("No observed state to commit. Run check first.")
    state["baseline"] = state["observed"]
    state["pending_changes"] = []
    state["last_committed_at"] = now_iso()
    if topic_id:
        sent = [str(value) for value in state.get("sent_topic_ids", [])]
        if topic_id not in sent:
            sent.append(topic_id)
        state["sent_topic_ids"] = sent[-500:]
    write_json(STATE_PATH, state)
    return {"status": "committed", "topic_id": topic_id}


def main() -> int:
    parser = argparse.ArgumentParser(description="One-shot Knowledge Planet hashtag counter.")
    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser("check")
    commit_parser = subparsers.add_parser("commit")
    commit_parser.add_argument("--topic-id")
    args = parser.parse_args()

    try:
        result = check() if args.command == "check" else commit(args.topic_id)
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except Exception as exc:
        print(json.dumps({"status": "error", "error": str(exc)}, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    sys.exit(main())
