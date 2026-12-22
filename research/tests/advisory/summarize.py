"""Summarize a completed advisory lifecycle JSONL without accepting partial runs."""
import csv
import json
from collections import Counter
import sys
from pathlib import Path

records = [json.loads(line) for line in Path(sys.argv[1]).read_text().splitlines()]
assert records[-1]["status"] == "pass"
counts = Counter()
for row in records[1:-1]:
    assert row["expected"] == row["actual"]
    setting = row.get("setting", "concurrent_independent_connections")
    counts[(row["mode"], setting)] += 1
assert sum(counts.values()) == records[-1]["exact_typed_executions"]
writer = csv.writer(sys.stdout)
writer.writerow(("mode", "optimizer_or_concurrency_case", "exact_typed_executions"))
writer.writerows((*key, count) for key, count in sorted(counts.items()))
