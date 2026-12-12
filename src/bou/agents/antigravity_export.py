"""Runs INSIDE the sandbox: asks Antigravity's local server for the conversations.

Usage: antigravity_export.py <binary> <.gemini folder> <output folder>
Standard library only. Writes one <id>.json per conversation, plus errors.json.
"""
import json
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

PORT = 45002  # the sandbox has its own network, so it cannot clash


def call(method: str, body: dict) -> dict:
    req = urllib.request.Request(
        f"http://127.0.0.1:{PORT}/exa.language_server_pb.LanguageServerService/{method}",
        json.dumps(body).encode(),
        {"Content-Type": "application/json", "Connect-Protocol-Version": "1", "X-Codeium-Csrf-Token": "bou"},
    )
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        raise RuntimeError(e.read().decode(errors="replace")[:300]) from None


def export(cid: str) -> dict:
    head = call("GetCascadeTrajectory", {"cascadeId": cid})
    total, steps = head.get("numTotalSteps", 0), []
    # Each response silently carries only one slice
    while len(steps) < total:
        page = call("GetCascadeTrajectorySteps", {"cascadeId": cid, "stepOffset": len(steps)}).get("steps", [])
        if not page:
            break
        steps += page
    if len(steps) != total:
        raise RuntimeError(f"incomplete: {len(steps)} of {total} steps")
    return {"cascadeId": cid, "metadata": head.get("trajectory", {}).get("metadata", {}), "steps": steps}


def main() -> None:
    binary, gemini, out = sys.argv[1], Path(sys.argv[2]), Path(sys.argv[3])
    server = subprocess.Popen(
        [binary, "--standalone", "--persistent_mode", f"--gemini_dir={gemini}", "--app_data_dir=antigravity",
         "--csrf_token=bou", f"--http_server_port={PORT}"],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for attempt in range(60):
            try:
                summaries = call("GetAllCascadeTrajectories", {}).get("trajectorySummaries", {})
                break
            except OSError:
                if server.poll() is not None or attempt == 59:
                    raise SystemExit("the Antigravity server does not start") from None
                time.sleep(0.5)
        errors = {}
        for pb in sorted((gemini / "antigravity/conversations").glob("*.pb")):
            try:
                data = export(pb.stem)
                data["summary"] = summaries.get(pb.stem, {}).get("summary", "")
                (out / f"{pb.stem}.json").write_text(json.dumps(data, ensure_ascii=False))
            except (RuntimeError, OSError, ValueError) as e:
                errors[pb.stem] = str(e)
        (out / "errors.json").write_text(json.dumps(errors))
    finally:
        server.terminate()


if __name__ == "__main__":
    main()
