#!/usr/bin/env python3
"""Compare fresh cTrader exports with committed snapshots before publishing changes."""

import argparse
from datetime import datetime
from html import escape
import json
import os
from pathlib import Path
import subprocess


BROKERS = ("icmarkets", "pepperstone")
REPORT_DIR = Path("reports/forex/ctrader")
CATEGORIES = (
    "First seen (enabled)",
    "First seen (disabled)",
    "Disabled (true → false)",
    "Re-enabled (false → true)",
    "Missing from broker response",
    "Reappeared in broker response",
    "Renamed (same symbol ID)",
    "Symbol info changed",
)


def parse_snapshot(text, broker):
    data = json.loads(text)
    if (
        not isinstance(data, dict)
        or data.get("broker") != broker
        or type(data.get("account_id")) is not int
        or data["account_id"] <= 0
        or data.get("environment") not in ("demo", "live")
        or not isinstance(data.get("generated_at"), str)
        or not isinstance(data.get("symbols"), list)
        or not data["symbols"]
    ):
        raise ValueError("invalid metadata or empty symbol list")
    schema = data.get("schema_version", 1)
    if type(schema) is not int or schema not in (1, 2):
        raise ValueError("unsupported schema version")
    try:
        datetime.strptime(data["generated_at"], "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        raise ValueError("invalid export timestamp") from None

    symbols = {}
    for row in data["symbols"]:
        if (
            not isinstance(row, dict)
            or type(row.get("symbol_id")) is not int
            or row["symbol_id"] <= 0
            or row["symbol_id"] in symbols
            or not isinstance(row.get("symbol_name"), str)
            or not row["symbol_name"].strip()
            or type(row.get("enabled")) is not bool
        ):
            raise ValueError("invalid symbol row or duplicate symbol ID")
        info = None
        if schema == 2:
            info = row.get("symbol_info")
            if not isinstance(info, dict) or info.get("symbolId") != str(row["symbol_id"]):
                raise ValueError("invalid symbol info")
        symbols[row["symbol_id"]] = (row["symbol_name"], row["enabled"], info)
    return (data["account_id"], data["environment"]), data["generated_at"], symbols, schema


def canonical(info):
    return json.dumps(info, sort_keys=True, separators=(",", ":"))


def git(*args):
    return subprocess.check_output(["git", *args], encoding="utf-8")


def previously_seen(path, broker, identity, candidates):
    """Look up IDs missing from the current base in older published snapshots."""
    if not candidates:
        return set()
    seen = set()
    for rev in git("log", "--first-parent", "--diff-filter=AM", "--format=%H", "--", str(path)).splitlines():
        old_identity, _, old_symbols, _ = parse_snapshot(git("show", f"{rev}:{path}"), broker)
        if old_identity == identity:
            seen.update(candidates & old_symbols.keys())
            if seen == candidates:
                break
    return seen


def label(symbol_id, name):
    return f"<code>{escape(' '.join(name.split()))}</code> (ID {symbol_id})"


def compare(previous, current, seen):
    groups = tuple([] for _ in CATEGORIES)
    new_enabled, new_disabled, disabled, reenabled, missing, returned, renamed, metadata = groups
    for symbol_id, (name, enabled, info) in current.items():
        entry = label(symbol_id, name)
        if symbol_id not in previous:
            if symbol_id in seen:
                state = "enabled" if enabled else "disabled"
                returned.append(f"{entry} — currently {state}")
            else:
                (new_enabled if enabled else new_disabled).append(entry)
            continue
        old_name, old_enabled, old_info = previous[symbol_id]
        if enabled != old_enabled:
            (reenabled if enabled else disabled).append(entry)
        if name != old_name:
            renamed.append(f"{label(symbol_id, old_name)} → {entry}")
        if info is not None and old_info is not None and canonical(info) != canonical(old_info):
            metadata.append(entry)
    for symbol_id in previous.keys() - current.keys():
        missing.append(label(symbol_id, previous[symbol_id][0]))
    return groups


def inspect_broker(input_dir, broker):
    path = REPORT_DIR / f"{broker}.json"
    text = (input_dir / path.name).read_text(encoding="utf-8")
    identity, checked, current, schema = parse_snapshot(text, broker)
    previous = {}
    baseline = "none (initial snapshot)"
    transition = False
    if path.exists():
        old_identity, baseline, previous, old_schema = parse_snapshot(path.read_text(encoding="utf-8"), broker)
        if identity != old_identity:
            raise ValueError("export identity does not match the published baseline")
        if old_schema == 2 and schema == 1:
            raise ValueError("schema downgrade refused")
        transition = old_schema == 1 and schema == 2
    seen = previously_seen(path, broker, identity, current.keys() - previous.keys())
    groups = compare(previous, current, seen)
    changes = any(groups) or transition
    lines = [
        f"### {broker}", "",
        f"Checked: {checked} · Baseline: {baseline} · Symbols: {len(current)}",
        "", "Changes detected." if changes else "Check succeeded — no changes.", "",
    ]
    if transition:
        lines.extend([f"Schema v1 → v2: symbol metadata added for {len(current)} symbols.", ""])
    for category, entries in zip(CATEGORIES, groups):
        lines.append(f"**{category}: {len(entries)}**")
        lines.extend(f"- {entry}" for entry in sorted(entries, key=str.casefold))
        lines.append("")
    return path, text, changes, "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--broker", choices=("all", *BROKERS), required=True)
    parser.add_argument("--input-dir", type=Path, required=True)
    parser.add_argument("--pr-body", type=Path, required=True)
    args = parser.parse_args()

    results = []
    for broker in BROKERS if args.broker == "all" else (args.broker,):
        try:
            results.append(inspect_broker(args.input_dir, broker))
        except (OSError, ValueError, subprocess.CalledProcessError) as exc:
            detail = str(exc) if type(exc) is ValueError else type(exc).__name__
            parser.exit(1, f"{broker}: unable to compare symbol snapshots ({detail})\n")

    # Validate every selected broker before modifying any published snapshot.
    summary = "## cTrader symbol check\n\n" + "\n".join(section for _, _, _, section in results)
    with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a", encoding="utf-8") as output:
        output.write(summary)
    # GitHub PR bodies are limited; keep the full change list in the run Summary.
    if len(summary.encode("utf-8")) > 60_000:
        summary = "cTrader symbol changes detected. See the workflow run Summary for the full list.\n"
    args.pr_body.write_text(summary, encoding="utf-8")
    changed = False
    for path, text, changes, _ in results:
        if changes:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
            changed = True
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as output:
        output.write(f"changed={str(changed).lower()}\n")


if __name__ == "__main__":
    main()
