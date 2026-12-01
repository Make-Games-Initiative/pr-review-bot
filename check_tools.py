"""Check which tools Claude Code actually used in the last review run."""

import json
import sys
from pathlib import Path
from collections import Counter

# Find raw output files. Usage: python check_tools.py <path-to-reviewed-repo-clone>
if len(sys.argv) != 2:
    print("usage: python check_tools.py /tmp/pr-review-test/repos/<owner>/<repo>")
    sys.exit(2)
repo_dir = Path(sys.argv[1])
raw_files = sorted(repo_dir.glob(".pr-review-*-raw.json"))

if not raw_files:
    print("No raw output files found. Run with -v flag first:")
    print("  pr-review-test <owner>/<repo>#<pr> -v ...")
    sys.exit(1)

for raw_file in raw_files:
    master = raw_file.stem.replace(".pr-review-", "").replace("-raw", "")
    print(f"\n{'='*60}")
    print(f"  {master}")
    print(f"{'='*60}")

    events = json.load(open(raw_file))
    tool_calls = Counter()
    total_turns = 0
    cost = 0

    for e in events:
        t = e.get("type")

        if t == "assistant":
            msg = e.get("message", {})
            for c in msg.get("content", []):
                if isinstance(c, dict) and c.get("type") == "tool_use":
                    name = c.get("name", "unknown")
                    tool_calls[name] += 1
                    inp = json.dumps(c.get("input", {}), default=str)
                    print(f"  CALL: {name}({inp[:120]})")

        elif t == "result":
            total_turns = e.get("num_turns", 0)
            cost = e.get("total_cost_usd", 0)

    print(f"\n  Summary: {total_turns} turns, ${cost:.3f}")
    print(f"  Tool calls: {sum(tool_calls.values())}")
    if tool_calls:
        print(f"  Breakdown:")
        for tool, count in tool_calls.most_common():
            print(f"    {tool}: {count}")
    else:
        print("  *** NO TOOL CALLS — srclight/context7 NOT USED ***")
