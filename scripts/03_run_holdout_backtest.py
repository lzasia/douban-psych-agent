#!/usr/bin/env python3
"""
Step 3: Cognitive Twin Blind Hold-out Backtest (Episodic RAG + Python-Enforced Residual Math)
---------------------------------------------------------------------------------------------
Key engineering safeguards:
- Strict zero leakage: reads ONLY belief_graph.json and masked holdout items.
- Balanced Episodic RAG: always includes >=1 low-star (1-2★) and >=1 high-star (5★) anchor.
- Python-enforced anchor & clamping arithmetic: Python resolves `anchor_star` (1–5 scale)
  and computes `clamp(anchor_star + residual_delta, 1.0, 5.0)`, eliminating LLM scale-conversion
  or rounding bugs.

Usage:
  python scripts/03_run_holdout_backtest.py --config config.yaml --limit 40
  python scripts/03_run_holdout_backtest.py --config config.yaml --offset 20 --limit 40 --out output/backtest/predictions_v2.jsonl
"""

import argparse
import json
import os
from typing import Any, Dict, List, Tuple

import numpy as np
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity
from tqdm import tqdm

from llm_client import UnifiedLLMClient, load_config, read_jsonl, read_prompt_part, write_jsonl


def item_to_search_text(r: Dict[str, Any]) -> str:
    pb = r.get("public_baseline", {})
    parts = [
        r.get("media_type", ""),
        r.get("title_full") or r.get("title", ""),
        r.get("creator", ""),
        r.get("meta_summary", ""),
        " ".join(r.get("genres", [])),
        " ".join(pb.get("core_themes", [])),
        pb.get("narrative_style", ""),
        pb.get("ideological_or_epistemic_flavor", ""),
        r.get("comment", ""),
    ]
    return " ".join(p for p in parts if p)


class EpisodicAnchorRetriever:
    """Character n-gram TF-IDF retriever (natively handles mixed CJK/English titles) with extreme-star balance."""

    def __init__(self, train_records: List[Dict[str, Any]]):
        self.pool = [
            r for r in train_records
            if r.get("rating") is not None and (r["flags"].get("has_comment") or r["rating"] in (1, 2, 5))
        ]
        corpus = [item_to_search_text(r) for r in self.pool]
        self.vectorizer = TfidfVectorizer(analyzer="char_wb", ngram_range=(2, 4), max_features=30000)
        self.matrix = self.vectorizer.fit_transform(corpus)

    def retrieve(self, target: Dict[str, Any], top_k: int = 8) -> List[Dict[str, Any]]:
        q_vec = self.vectorizer.transform([item_to_search_text(target)])
        sims = cosine_similarity(q_vec, self.matrix).ravel()
        same_media_boost = np.array([0.08 if r["media_type"] == target["media_type"] else 0.0 for r in self.pool])
        scores = sims + same_media_boost

        ranked_idx = np.argsort(scores)[::-1]
        selected_idx: List[int] = []
        low_added = 0
        high_added = 0

        for idx in ranked_idx:
            if len(selected_idx) >= max(1, top_k - 2):
                break
            selected_idx.append(int(idx))
            r_val = self.pool[idx]["rating"]
            if r_val <= 2:
                low_added += 1
            elif r_val == 5:
                high_added += 1

        if low_added == 0:
            for idx in ranked_idx:
                if int(idx) not in selected_idx and self.pool[idx]["rating"] <= 2:
                    selected_idx.append(int(idx))
                    break
        if high_added == 0:
            for idx in ranked_idx:
                if int(idx) not in selected_idx and self.pool[idx]["rating"] == 5:
                    selected_idx.append(int(idx))
                    break

        for idx in ranked_idx:
            if len(selected_idx) >= top_k:
                break
            if int(idx) not in selected_idx:
                selected_idx.append(int(idx))

        return [
            {
                "event_id": self.pool[idx]["event_id"],
                "date": self.pool[idx]["date"],
                "media_type": self.pool[idx]["media_type"],
                "title": self.pool[idx]["title"],
                "meta_summary": self.pool[idx].get("meta_summary", ""),
                "rating": self.pool[idx]["rating"],
                "rating_residual": self.pool[idx].get("rating_residual"),
                "comment": self.pool[idx].get("comment", "(无短评)"),
            }
            for idx in selected_idx[:top_k]
        ]


def resolve_anchor_star(item: Dict[str, Any], movie_mean: float, book_mean: float) -> Tuple[float, str]:
    """Deterministic Python anchor calculation (prevents LLM scale/rounding bugs)."""
    pb = item.get("public_baseline", {})
    pub = pb.get("estimated_public_star")
    if isinstance(pub, (int, float)):
        f = float(pub)
        if 5.0 < f <= 10.0:
            f = f / 2.0
        if 1.0 <= f <= 5.0:
            return round(f, 2), f"public_star_est ({pb.get('confidence', 'unknown')})"
    # Fallback when no public rating exists: conservative slight shrinkage toward 3.25
    media_mean = movie_mean if item["media_type"] == "movie" else book_mean
    fallback = round(0.5 * media_mean + 0.5 * 3.2, 2)
    return fallback, "fallback_media_prior"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", default="config.yaml")
    parser.add_argument("--offset", type=int, default=0, help="Stratified offset per media type")
    parser.add_argument("--limit", type=int, default=None, help="Total holdout items to predict (split 50/50)")
    parser.add_argument("--tier", choices=["fast", "reasoning"], default="fast")
    parser.add_argument("--out", default=None, help="Output predictions jsonl path")
    args = parser.parse_args()

    cfg = load_config(args.config)
    client = UnifiedLLMClient(cfg)
    clean_dir = cfg["paths"]["clean_dir"]
    out_dir = cfg["paths"]["output_dir"]

    enriched_train = os.path.join(out_dir, "enriched", "train_enriched.jsonl")
    train = read_jsonl(enriched_train if os.path.exists(enriched_train) else os.path.join(clean_dir, "train_events.jsonl"))

    enriched_test = os.path.join(out_dir, "enriched", "test_holdout_masked_enriched.jsonl")
    holdout = read_jsonl(enriched_test if os.path.exists(enriched_test) else os.path.join(clean_dir, "test_holdout_masked.jsonl"))

    with open(os.path.join(out_dir, "belief_graph.json"), "r", encoding="utf-8") as f:
        belief_graph = json.load(f)
    with open(os.path.join(clean_dir, "dataset_summary.json"), "r", encoding="utf-8") as f:
        summary = json.load(f)

    compact_beliefs = [
        {
            "id": c["id"],
            "slug": c.get("slug"),
            "status": c.get("status"),
            "confidence": c.get("confidence"),
            "statement": c.get("statement"),
            "prediction_rule": c.get("prediction_rule"),
        }
        for c in belief_graph.get("belief_cards", [])
    ]

    priors = summary["train_calibration_priors"]
    priors_m = priors.get("recent_movies") or priors["realtime_all"]
    priors_b = priors.get("recent_books") or priors["realtime_all"]

    prompt_tpl = read_prompt_part(os.path.join(cfg["paths"]["prompts_dir"], "04_agent_blind_predict.md"))
    prompt_base = (
        prompt_tpl.replace("{movie_mean}", str(priors_m["mean"]))
        .replace("{m_p1}", str(round(priors_m["star_distribution"]["1"] * 100, 1)))
        .replace("{m_p2}", str(round(priors_m["star_distribution"]["2"] * 100, 1)))
        .replace("{m_p3}", str(round(priors_m["star_distribution"]["3"] * 100, 1)))
        .replace("{m_p4}", str(round(priors_m["star_distribution"]["4"] * 100, 1)))
        .replace("{m_p5}", str(round(priors_m["star_distribution"]["5"] * 100, 1)))
        .replace("{book_mean}", str(priors_b["mean"]))
        .replace("{b_p1}", str(round(priors_b["star_distribution"]["1"] * 100, 1)))
        .replace("{b_p2}", str(round(priors_b["star_distribution"]["2"] * 100, 1)))
        .replace("{b_p3}", str(round(priors_b["star_distribution"]["3"] * 100, 1)))
        .replace("{b_p4}", str(round(priors_b["star_distribution"]["4"] * 100, 1)))
        .replace("{b_p5}", str(round(priors_b["star_distribution"]["5"] * 100, 1)))
        .replace("{belief_graph_summary}", json.dumps(compact_beliefs, ensure_ascii=False, indent=2))
    )

    retriever = EpisodicAnchorRetriever(train)
    top_k = int(cfg["pipeline"].get("rag_top_k", 8))

    limit = args.limit if args.limit is not None else cfg["pipeline"].get("backtest_limit")
    if limit:
        m_items = [x for x in holdout if x["media_type"] == "movie"][args.offset : args.offset + limit // 2]
        b_items = [x for x in holdout if x["media_type"] == "book"][args.offset : args.offset + (limit - len(m_items))]
        holdout = m_items + b_items
    elif args.offset > 0:
        m_items = [x for x in holdout if x["media_type"] == "movie"][args.offset :]
        b_items = [x for x in holdout if x["media_type"] == "book"][args.offset :]
        holdout = m_items + b_items

    predictions = []
    for item in tqdm(holdout, desc="Blind Holdout Predict"):
        anchor_star, anchor_src = resolve_anchor_star(item, priors_m["mean"], priors_b["mean"])
        anchors = retriever.retrieve(item, top_k=top_k)
        prompt = (
            prompt_base.replace("{anchor_star}", str(anchor_star))
            .replace("{anchor_source}", anchor_src)
            .replace("{episodic_anchors}", json.dumps(anchors, ensure_ascii=False, indent=2))
            .replace("{target_item_json}", json.dumps(item, ensure_ascii=False, indent=2))
        )
        try:
            pred = client.call(prompt, tier=args.tier, expect_json=True)
            if isinstance(pred, dict):
                raw_delta = float(pred.get("residual_delta", 0.0))
                delta = max(-1.5, min(1.5, raw_delta))
                cont = round(max(1.0, min(5.0, anchor_star + delta)), 2)
                disc = int(max(1, min(5, round(cont))))

                pred["event_id"] = item["event_id"]
                pred["media_type"] = item["media_type"]
                pred["title"] = item["title"]
                pred["anchor_star"] = anchor_star
                pred["anchor_source"] = anchor_src
                pred["residual_delta"] = round(delta, 2)
                pred["predicted_rating_continuous"] = cont
                pred["predicted_rating"] = disc
                pred["public_star_est"] = item.get("public_baseline", {}).get("estimated_public_star")
                predictions.append(pred)
        except Exception as exc:
            print(f"[Warn] Failed on {item['event_id']}: {exc}")

    out_path = args.out or os.path.join(out_dir, "backtest", "predictions.jsonl")
    write_jsonl(out_path, predictions)
    print(f"Saved {len(predictions)} blind predictions to {out_path}")


if __name__ == "__main__":
    main()
