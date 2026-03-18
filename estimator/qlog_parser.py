#!/usr/bin/env python3
"""Parse quiche qlog files to extract ground truth cwnd time series.

quiche writes qlog in JSON-SEQ format (.sqlog, RFC 7464): each line is
a separate JSON object prefixed with 0x1E record separator. The first
record is the header, followed by event records. The relevant event is
'recovery:metrics_updated' which contains 'congestion_window' (bytes).

Also supports plain JSON .qlog files (draft-02/03 format).

Usage:
    python3 qlog_parser.py <qlog_file_or_dir> [-o output.csv]

Output CSV columns: time_ms, cwnd_bytes, bytes_in_flight, smoothed_rtt_ms
"""

import argparse
import csv
import json
import os
import sys
from pathlib import Path


def find_qlog_files(path):
    """Find qlog files in a path (file or directory)."""
    p = Path(path)
    if p.is_file():
        return [p]
    if p.is_dir():
        # quiche names qlogs as <cid>.qlog or <cid>.sqlog
        files = list(p.glob("*.qlog")) + list(p.glob("*.sqlog"))
        return sorted(files)
    return []


def _is_sqlog(path):
    """Check if file is JSON-SEQ format (.sqlog) by extension or content."""
    if str(path).endswith(".sqlog"):
        return True
    # Check first byte for record separator 0x1E
    with open(path, "rb") as f:
        first = f.read(1)
        return first == b"\x1e"


def _extract_record(event_data):
    """Extract cwnd record from a metrics_updated event data dict."""
    record = {}
    if "congestion_window" in event_data:
        record["cwnd_bytes"] = int(event_data["congestion_window"])
    if "bytes_in_flight" in event_data:
        record["bytes_in_flight"] = int(event_data["bytes_in_flight"])
    if "smoothed_rtt" in event_data:
        record["smoothed_rtt_ms"] = float(event_data["smoothed_rtt"])
    return record


def parse_sqlog(qlog_path):
    """Parse JSON-SEQ (.sqlog) format used by quiche.

    Each line is: 0x1E <JSON object> 0x0A
    First record is the header, rest are events.
    """
    records = []
    header = None

    with open(qlog_path, "r") as f:
        for line in f:
            # Strip record separator (0x1E) and whitespace
            line = line.strip().lstrip("\x1e").strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue

            # First valid JSON object is the header
            if header is None:
                header = obj
                continue

            # Event records — quiche uses array format: [time, category, type, data]
            # or object format: {"time": ..., "name": ..., "data": ...}
            record = _parse_single_event(obj)
            if record:
                records.append(record)

    return records


def _parse_single_event(event):
    """Parse a single qlog event (array or dict format) for recovery metrics."""
    if isinstance(event, list):
        # Draft-02 array format: [time, category, type, data]
        if len(event) < 4:
            return None
        time_val, category, event_type, event_data = event[0], event[1], event[2], event[3]
        if category == "recovery" and event_type == "metrics_updated":
            record = _extract_record(event_data)
            if "cwnd_bytes" in record:
                record["time_ms"] = float(time_val)
                return record

    elif isinstance(event, dict):
        name = event.get("name", "")
        time_val = event.get("time", 0)
        event_data = event.get("data", {})

        # Also handle the case where the event itself IS the array
        # (some sqlog variants wrap events differently)
        if name in ("recovery:metrics_updated", "recovery_metrics_updated"):
            record = _extract_record(event_data)
            if "cwnd_bytes" in record:
                record["time_ms"] = float(time_val)
                return record

    return None


def parse_qlog_json(qlog_path):
    """Parse plain JSON .qlog format (draft-02/03)."""
    with open(qlog_path, "r") as f:
        data = json.load(f)

    records = []
    traces = data.get("traces", [])
    if not traces:
        print(f"WARNING: No traces in {qlog_path}", file=sys.stderr)
        return records

    trace = traces[0]
    events = trace.get("events", [])

    for event in events:
        record = _parse_single_event(event)
        if record:
            records.append(record)

    return records


def parse_qlog(qlog_path):
    """Parse a qlog file (auto-detects JSON vs JSON-SEQ format).

    Returns list of dicts with keys: time_ms, cwnd_bytes, bytes_in_flight, smoothed_rtt_ms
    """
    if _is_sqlog(qlog_path):
        return parse_sqlog(qlog_path)
    else:
        return parse_qlog_json(qlog_path)


def write_csv(records, output_path):
    """Write records to CSV."""
    if not records:
        print("WARNING: No records to write", file=sys.stderr)
        return

    fieldnames = ["time_ms", "cwnd_bytes", "bytes_in_flight", "smoothed_rtt_ms"]
    with open(output_path, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        for r in records:
            writer.writerow(r)

    print(f"Wrote {len(records)} records to {output_path}")


def main():
    parser = argparse.ArgumentParser(description="Parse quiche qlog for cwnd ground truth")
    parser.add_argument("qlog", help="Path to qlog file or directory containing qlog files")
    parser.add_argument("-o", "--output", default=None, help="Output CSV path")
    parser.add_argument("--print-summary", action="store_true", help="Print summary stats")
    args = parser.parse_args()

    files = find_qlog_files(args.qlog)
    if not files:
        print(f"ERROR: No qlog files found at {args.qlog}", file=sys.stderr)
        sys.exit(1)

    all_records = []
    for qf in files:
        print(f"Parsing {qf}...")
        records = parse_qlog(qf)
        print(f"  Found {len(records)} recovery metrics events")
        all_records.extend(records)

    if not all_records:
        print("ERROR: No cwnd data found in any qlog file", file=sys.stderr)
        sys.exit(1)

    if args.print_summary:
        import numpy as np
        cwnds = np.array([r["cwnd_bytes"] for r in all_records])
        times = np.array([r["time_ms"] for r in all_records])
        print(f"\n=== qlog Ground Truth Summary ===")
        print(f"  Duration: {(times[-1] - times[0]):.1f} ms")
        print(f"  cwnd min: {cwnds.min()} B ({cwnds.min()/1200:.0f} packets)")
        print(f"  cwnd max: {cwnds.max()} B ({cwnds.max()/1200:.0f} packets)")
        print(f"  cwnd mean: {cwnds.mean():.0f} B ({cwnds.mean()/1200:.1f} packets)")
        print(f"  Records: {len(all_records)}")

    output = args.output or "ground_truth_cwnd.csv"
    write_csv(all_records, output)


if __name__ == "__main__":
    main()
