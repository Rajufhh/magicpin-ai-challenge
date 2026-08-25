#!/usr/bin/env python3
"""
generate_submission.py
Generate submission.jsonl from expanded/test_pairs.json using bot.compose
"""

import json
from pathlib import Path
from bot import compose

def main():
    expanded_dir = Path(__file__).parent / "dataset" / "expanded"
    categories = {}
    for f in (expanded_dir / "categories").glob("*.json"):
        with open(f, encoding="utf-8") as fp:
            data = json.load(fp)
            categories[data["slug"]] = data

    merchants = {}
    for f in (expanded_dir / "merchants").glob("*.json"):
        with open(f, encoding="utf-8") as fp:
            data = json.load(fp)
            merchants[data["merchant_id"]] = data

    customers = {}
    for f in (expanded_dir / "customers").glob("*.json"):
        with open(f, encoding="utf-8") as fp:
            data = json.load(fp)
            customers[data["customer_id"]] = data

    triggers = {}
    for f in (expanded_dir / "triggers").glob("*.json"):
        with open(f, encoding="utf-8") as fp:
            data = json.load(fp)
            triggers[data["id"]] = data

    test_pairs_file = expanded_dir / "test_pairs.json"
    with open(test_pairs_file, encoding="utf-8") as fp:
        test_pairs = json.load(fp)["pairs"]

    out_lines = []
    for p in test_pairs:
        t_id = p["trigger_id"]
        m_id = p["merchant_id"]
        c_id = p.get("customer_id")
        trg = triggers[t_id]
        merch = merchants[m_id]
        cat = categories[merch["category_slug"]]
        cust = customers.get(c_id) if c_id else None

        res = compose(cat, merch, trg, cust)
        out_lines.append({
            "test_id": p["test_id"],
            "body": res["body"],
            "cta": res["cta"],
            "send_as": res["send_as"],
            "suppression_key": res["suppression_key"],
            "rationale": res["rationale"]
        })

    sub_file = Path(__file__).parent / "submission.jsonl"
    with open(sub_file, "w", encoding="utf-8") as f:
        for line in out_lines:
            f.write(json.dumps(line, ensure_ascii=False) + "\n")

    print(f"Successfully generated submission.jsonl with {len(out_lines)} entries.")

if __name__ == "__main__":
    main()
