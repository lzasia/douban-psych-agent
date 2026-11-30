#!/usr/bin/env python3
"""
Step 1: Estimate Public Douban Baseline Stars (1–5 scale) & Compute Rating Residuals
------------------------------------------------------------------------------------
- Zero leakage: test_holdout_masked.jsonl contains NO ratings or comments.
- Supports optional --external-scores CSV (columns: subject_id,public_score_10) to override
  LLM baseline estimates with exact scraped Douban scores.

Usage:
  python scripts/01_enrich_residuals.py --config config.yaml --tier1-only-train
"""

import argparse
import json
import os
from typing import Dict, List, Optional

import pandas as pd
from tqdm import tqdm

from llm_client import UnifiedLLMClient, load_config, read_jsonl, read_prompt_part, write_jsonl


def load_external_scores(csv_path: Optional[str]) -> Dict[str, float]:
    if not csv_path or not os.path.exists(csv_path):
        return {}
    df = pd.read_csv(csv_path)
    out = {}
    for _, r in df.iterrows():
        sid = str(r["subject_id"]).strip()
        val = float(r["public_score_10"])
        out[sid] = round(val / 2.0, 2)
    return out


def normalize_to_five_star(val: Optional[float]) -> Optional[float]:
    """Defensive guard: if model accidentally outputs a 10-point score (>5.0), convert once to 5-star."""
    if not isinstance(val, (int, float)):
        return None
    f = float(val)
    if f > 5.0 and f <= 10.0:
        return round(f / 2.0, 2)
    if 1.0 <= f <= 5.0:
        return round(f, 2)
    return None


def enrich_file(
    records: List[Dict],
    client: UnifiedLLMClient,
    prompt_tpl: str,
    batch_size: int,
    ext_scores: Dict[str, float],
    compute_residual: bool,
    desc: str,
) -> List[Dict]:
    enriched_map: Dict[str, Dict] = {}

    for i in tqdm(range(0, len(records), batch_size), desc=desc):
        batch = records[i : i + batch_size]
        payload = [
            {
                "event_id": r["event_id"],
                "media_type": r["media_type"],
                "title": r["title_full"] or r["title"],
                "creator": r.get("creator", ""),
                "release_year": r.get("release_year"),
                "meta_summary": r.get("meta_summary", ""),
            }
            for r in batch
        ]
        prompt = prompt_tpl.replace("{items_json}", json.dumps(payload, ensure_ascii=False, indent=2))
        try:
            res = client.call(prompt, tier="fast", expect_json=True)
            if isinstance(res, list):
                for item in res:
                    if isinstance(item, dict) and "event_id" in item:
                        enriched_map[item["event_id"]] = item
        except Exception as exc:
            print(f"[Warn] Batch {i} failed: {exc}")

    output = []
    for r in records:
        rec = dict(r)
        info = enriched_map.get(r["event_id"], {})
        sid = str(r.get("subject_id", ""))

        if sid in ext_scores:
            pub_star = ext_scores[sid]
            pub_conf = "external_exact"
        else:
            pub_star = normalize_to_five_star(info.get("estimated_public_star"))
            pub_conf = info.get("confidence", "low")

        rec["public_baseline"] = {
            "estimated_public_star": pub_star,
            "confidence": pub_conf,
            "core_themes": info.get("core_themes", []),
            "narrative_style": info.get("narrative_style", ""),
            "ideological_or_epistemic_flavor": info.get("ideological_or_epistemic_flavor", ""),
        }

        if compute_residual and rec.get("rating") is not None and isinstance(pub_star, (int, float)):
            rec["rating_residual"] = round(float(rec["rating"]) - float(pub_star), 2)
        else:
            rec["rating_residual"] = None

        output.append(rec)
    return output


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", default="config.yaml")
    parser.add_argument("--external-scores", default=None, help="Optional CSV: subject_id,public_score_10")
    parser.add_argument("--tier1-only-train", action="store_true", help="Only enrich Tier 1 train records to save tokens")
    args = parser.parse_args()

    cfg = load_config(args.config)
    client = UnifiedLLMClient(cfg)
    clean_dir = cfg["paths"]["clean_dir"]
    out_dir = os.path.join(cfg["paths"]["output_dir"], "enriched")
    os.makedirs(out_dir, exist_ok=True)

    prompt_tpl = read_prompt_part(os.path.join(cfg["paths"]["prompts_dir"], "01_baseline_estimator.md"))
    batch_size = int(cfg["pipeline"].get("baseline_batch_size", 25))
    ext_scores = load_external_scores(args.external_scores)

    train = read_jsonl(os.path.join(clean_dir, "train_events.jsonl"))
    target_train = [r for r in train if r.get("evidence_tier") == 1] if args.tier1_only_train else train
    test_masked = read_jsonl(os.path.join(clean_dir, "test_holdout_masked.jsonl"))

    train_enriched = enrich_file(
        target_train, client, prompt_tpl, batch_size, ext_scores, compute_residual=True, desc="Enrich Train"
    )
    test_enriched = enrich_file(
        test_masked, client, prompt_tpl, batch_size, ext_scores, compute_residual=False, desc="Enrich Holdout(Masked)"
    )

    write_jsonl(os.path.join(out_dir, "train_enriched.jsonl"), train_enriched)
    write_jsonl(os.path.join(out_dir, "test_holdout_masked_enriched.jsonl"), test_enriched)
    print(f"Saved enriched train ({len(train_enriched)}) and masked holdout ({len(test_enriched)}) to {out_dir}")


if __name__ == "__main__":
    main()
