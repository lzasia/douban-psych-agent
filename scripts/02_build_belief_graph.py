#!/usr/bin/env python3
"""
Step 2: Time-Sliced Inverse Theory of Mind (Abduction) + Periodic Reflection
----------------------------------------------------------------------------
- Supports --granularity yearly (default, saves ~50% reflection tokens) or half_year
- Exports flat, bidirectional-linked Markdown belief cards compatible with Obsidian

Usage:
  python scripts/02_build_belief_graph.py --config config.yaml
  python scripts/02_build_belief_graph.py --config config.yaml --granularity half_year
"""

import argparse
import json
import os
import re
from collections import defaultdict
from typing import Any, Dict, List

from tqdm import tqdm

from llm_client import UnifiedLLMClient, load_config, read_jsonl, read_prompt_part


def load_train_events(cfg: Dict[str, Any]) -> List[Dict[str, Any]]:
    enriched_path = os.path.join(cfg["paths"]["output_dir"], "enriched", "train_enriched.jsonl")
    if os.path.exists(enriched_path):
        print(f"Using enriched train data: {enriched_path}")
        return read_jsonl(enriched_path)
    clean_path = os.path.join(cfg["paths"]["clean_dir"], "train_events.jsonl")
    print(f"Enriched file not found; falling back to clean train data: {clean_path}")
    return read_jsonl(clean_path)


def compact_event_for_prompt(r: Dict[str, Any]) -> Dict[str, Any]:
    pb = r.get("public_baseline", {})
    return {
        "event_id": r["event_id"],
        "media_type": r["media_type"],
        "status": r.get("status", ""),
        "date": r["date"],
        "regime": r.get("regime", ""),
        "title": r["title"],
        "creator": r.get("creator", ""),
        "meta_summary": r.get("meta_summary", ""),
        "rating": r.get("rating"),
        "public_star_est": pb.get("estimated_public_star"),
        "rating_residual": r.get("rating_residual"),
        "core_themes": pb.get("core_themes", []),
        "comment": r.get("comment", ""),
        "days_in_progress": r.get("days_in_progress"),
        "is_implicit_dnf": r.get("flags", {}).get("is_implicit_dnf", False),
    }


def export_obsidian_cards(graph: Dict[str, Any], cards_dir: str) -> None:
    os.makedirs(cards_dir, exist_ok=True)
    id_to_slug = {c["id"]: c.get("slug", c["id"]) for c in graph.get("belief_cards", [])}

    for card in graph.get("belief_cards", []):
        cid = card["id"]
        slug = re.sub(r'[\\/:*?"<>|]', "_", card.get("slug", cid)).strip()
        filename = f"{cid}-{slug}.md"
        related_links = [
            f"[[{rid}-{id_to_slug.get(rid, rid)}]]" for rid in card.get("related_belief_ids", [])
        ]
        frontmatter = [
            "---",
            f"id: {cid}",
            f"category: {card.get('category', 'unknown')}",
            f"status: {card.get('status', 'contextual_hypothesis')}",
            f"confidence: {card.get('confidence', 0.5)}",
            f"first_seen: \"{card.get('first_seen', '')}\"",
            f"last_updated: \"{card.get('last_updated', '')}\"",
            f"support_count: {len(card.get('supporting_event_ids', []))}",
            f"counter_count: {len(card.get('counter_evidence_ids', []))}",
            "---",
        ]
        body = [
            f"# {cid}：{card.get('slug', '')}",
            "",
            f"> **核心信念陈述**：{card.get('statement', '')}",
            "",
            f"**预测规则**：{card.get('prediction_rule', '')}",
            "",
            f"**当前最佳竞争解释**：{card.get('competing_interpretation') or '无显著竞争解释'}",
            "",
            "## 原文短评锚点",
        ]
        for q in card.get("key_quotes", []):
            body.append(f"- 「{q}」")
        body += [
            "",
            "## 关联证据 ID",
            f"- 支持证据：`{', '.join(card.get('supporting_event_ids', []))}`",
            f"- 反例/边界条件：`{', '.join(card.get('counter_evidence_ids', [])) or '暂无'}`",
            "",
            "## 双向关联信念",
            "- " + (" | ".join(related_links) if related_links else "暂无"),
            "",
        ]
        with open(os.path.join(cards_dir, filename), "w", encoding="utf-8") as f:
            f.write("\n".join(frontmatter + [""] + body))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", default="config.yaml")
    parser.add_argument("--granularity", choices=["yearly", "half_year"], default=None)
    args = parser.parse_args()

    cfg = load_config(args.config)
    client = UnifiedLLMClient(cfg)
    prompts_dir = cfg["paths"]["prompts_dir"]
    out_dir = cfg["paths"]["output_dir"]
    os.makedirs(out_dir, exist_ok=True)

    granularity = args.granularity or cfg["pipeline"].get("reflection_granularity", "yearly")
    abduction_tpl = read_prompt_part(os.path.join(prompts_dir, "02_inverse_tom_abduction.md"))
    reflection_tpl = read_prompt_part(os.path.join(prompts_dir, "03_periodic_reflection.md"))
    batch_size = int(cfg["pipeline"].get("abduction_batch_size", 25))

    train = load_train_events(cfg)
    tier2 = read_jsonl(os.path.join(cfg["paths"]["clean_dir"], "tier2_auxiliary.jsonl"))
    with open(os.path.join(cfg["paths"]["clean_dir"], "dataset_summary.json"), "r", encoding="utf-8") as f:
        split_cfg = json.load(f)["split_config"]
    split_date = split_cfg["split_date"]
    realtime_start = split_cfg["realtime_start"]
    tier2_train = [r for r in tier2 if r["date"] <= split_date]

    def get_bucket(rec: Dict[str, Any]) -> str:
        if rec.get("regime") == "backfill_prior" or rec["date"] < realtime_start:
            return "BACKFILL-PRIOR"
        return rec["date"][:4] if granularity == "yearly" else rec["time_bucket"]

    buckets = defaultdict(list)
    for r in train:
        if r.get("evidence_tier") != 1:
            continue
        if r.get("regime") == "backfill_prior":
            if r["flags"].get("has_comment") or r.get("rating") in (1, 2):
                buckets["BACKFILL-PRIOR"].append(r)
        else:
            buckets[get_bucket(r)].append(r)

    for r in tier2_train:
        buckets[get_bucket(r)].append(r)

    # Merge tiny trailing bucket (<10 events) into previous bucket to avoid wasteful reflection call
    ordered = sorted(buckets.keys(), key=lambda x: ("0" if x == "BACKFILL-PRIOR" else "1") + x)
    if len(ordered) >= 2 and len(buckets[ordered[-1]]) < 10:
        last_b, prev_b = ordered[-1], ordered[-2]
        buckets[prev_b].extend(buckets.pop(last_b))
        ordered.pop()

    print(f"Processing {len(ordered)} time buckets ({granularity}):", ordered)

    current_graph: Dict[str, Any] = {"as_of_bucket": "INIT", "belief_cards": [], "evolution_log": ""}
    evolution_logs = []
    all_window_analyses = {}

    for bucket in ordered:
        events = sorted(buckets[bucket], key=lambda x: x["date"])
        print(f"\n=== Bucket {bucket}: {len(events)} high-signal events ===")
        window_event_analyses = []
        window_patterns = []

        for i in tqdm(range(0, len(events), batch_size), desc=f"Abduction {bucket}"):
            batch = [compact_event_for_prompt(e) for e in events[i : i + batch_size]]
            prompt = (
                abduction_tpl.replace("{time_bucket}", bucket)
                .replace("{events_json}", json.dumps(batch, ensure_ascii=False, indent=2))
            )
            res = client.call(prompt, tier="fast", expect_json=True)
            if isinstance(res, dict):
                window_event_analyses.extend(res.get("event_analyses", []))
                window_patterns.extend(res.get("window_emerging_patterns", []))

        window_summary = {
            "time_bucket": bucket,
            "total_events_analyzed": len(events),
            "emerging_patterns": window_patterns,
            "event_analyses": window_event_analyses,
        }
        all_window_analyses[bucket] = window_summary

        print(f"Running Periodic Reflection for {bucket}...")
        refl_prompt = (
            reflection_tpl.replace("{time_bucket}", bucket)
            .replace("{previous_graph_json}", json.dumps(current_graph, ensure_ascii=False, indent=2))
            .replace("{new_analyses_json}", json.dumps(window_summary, ensure_ascii=False, indent=2))
        )
        updated = client.call(refl_prompt, tier="reasoning", expect_json=True)
        if isinstance(updated, dict) and "belief_cards" in updated:
            current_graph = updated
            evolution_logs.append(f"## {bucket}\n{updated.get('evolution_log', '')}\n")

        with open(os.path.join(out_dir, "belief_graph.json"), "w", encoding="utf-8") as f:
            json.dump(current_graph, f, ensure_ascii=False, indent=2)

    with open(os.path.join(out_dir, "abduction_traces.json"), "w", encoding="utf-8") as f:
        json.dump(all_window_analyses, f, ensure_ascii=False, indent=2)

    with open(os.path.join(out_dir, "belief_evolution_log.md"), "w", encoding="utf-8") as f:
        f.write("# 认知信念演化日志\n\n" + "\n".join(evolution_logs))

    export_obsidian_cards(current_graph, os.path.join(out_dir, "belief_cards"))
    print(f"\nBelief graph built! Total cards: {len(current_graph.get('belief_cards', []))}")


if __name__ == "__main__":
    main()
