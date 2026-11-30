#!/usr/bin/env python3
"""
Step 4: Automated Backtest Grading, Baseline Comparison, LLM-as-a-Judge & Error Debugging
-----------------------------------------------------------------------------------------
Usage:
  python scripts/04_evaluate_and_debug.py --config config.yaml --skip-llm   # Free numerical check
  python scripts/04_evaluate_and_debug.py --config config.yaml              # Full judge + debugger
"""

import argparse
import json
import os
from typing import Any, Dict, List

import numpy as np
from scipy.stats import pearsonr, spearmanr
from sklearn.metrics import f1_score
from tqdm import tqdm

from llm_client import UnifiedLLMClient, load_config, read_jsonl, read_prompt_part, write_jsonl


def compute_metrics(rows: List[Dict[str, Any]], label: str) -> Dict[str, Any]:
    valid = [r for r in rows if r["y_true"] is not None and r["y_pred"] is not None]
    if len(valid) < 3:
        return {"subset": label, "n": len(valid)}

    y_true = np.array([r["y_true"] for r in valid], dtype=float)
    y_pred = np.array([r["y_pred"] for r in valid], dtype=float)
    y_cont = np.array([r["y_pred_cont"] for r in valid], dtype=float)
    y_base_mean = np.array([r["base_personal_mean"] for r in valid], dtype=float)

    mae = float(np.mean(np.abs(y_true - y_pred)))
    mae_cont = float(np.mean(np.abs(y_true - y_cont)))
    rmse = float(np.sqrt(np.mean((y_true - y_cont) ** 2)))
    base_mae = float(np.mean(np.abs(y_true - y_base_mean)))

    r_pearson = float(pearsonr(y_true, y_cont)[0]) if np.std(y_cont) > 0 and np.std(y_true) > 0 else 0.0
    r_spearman = float(spearmanr(y_true, y_cont)[0]) if np.std(y_cont) > 0 and np.std(y_true) > 0 else 0.0

    low_f1 = float(f1_score(y_true <= 2, y_pred <= 2, zero_division=0))
    high_f1 = float(f1_score(y_true == 5, y_pred == 5, zero_division=0))

    pub_valid = [r for r in valid if isinstance(r.get("public_star_est"), (int, float))]
    pub_mae = None
    pub_r = None
    if len(pub_valid) >= 5:
        yt_p = np.array([r["y_true"] for r in pub_valid], dtype=float)
        yp_p = np.array([r["public_star_est"] for r in pub_valid], dtype=float)
        pub_mae = round(float(np.mean(np.abs(yt_p - yp_p))), 4)
        pub_r = round(float(pearsonr(yt_p, yp_p)[0]), 4) if np.std(yp_p) > 0 else 0.0

    return {
        "subset": label,
        "n": len(valid),
        "true_mean": round(float(np.mean(y_true)), 3),
        "pred_mean": round(float(np.mean(y_cont)), 3),
        "bias_pred_minus_true": round(float(np.mean(y_cont - y_true)), 3),
        "mae_discrete": round(mae, 4),
        "mae_continuous": round(mae_cont, 4),
        "rmse": round(rmse, 4),
        "pearson_r": round(r_pearson, 4),
        "spearman_rho": round(r_spearman, 4),
        "low_rating_1_2_f1": round(low_f1, 4),
        "high_rating_5_f1": round(high_f1, 4),
        "baseline_personal_mean_mae": round(base_mae, 4),
        "beats_personal_mean_mae": mae_cont < base_mae,
        "baseline_public_star_n": len(pub_valid),
        "baseline_public_star_mae": pub_mae,
        "baseline_public_star_r": pub_r,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", default="config.yaml")
    parser.add_argument("--preds", default=None, help="Path to predictions jsonl")
    parser.add_argument("--skip-llm", action="store_true", help="Skip LLM-as-a-Judge and Debugger calls")
    args = parser.parse_args()

    cfg = load_config(args.config)
    clean_dir = cfg["paths"]["clean_dir"]
    out_dir = cfg["paths"]["output_dir"]
    bt_dir = os.path.join(out_dir, "backtest")

    truth_list = read_jsonl(os.path.join(clean_dir, "test_holdout_truth.jsonl"))
    preds_path = args.preds or os.path.join(bt_dir, "predictions.jsonl")
    pred_list = read_jsonl(preds_path)
    with open(os.path.join(clean_dir, "dataset_summary.json"), "r", encoding="utf-8") as f:
        summary = json.load(f)

    priors = summary["train_calibration_priors"]
    m_mean = (priors.get("recent_movies") or priors["realtime_all"])["mean"]
    b_mean = (priors.get("recent_books") or priors["realtime_all"])["mean"]

    truth_map = {r["event_id"]: r for r in truth_list}
    joined = []
    for p in pred_list:
        t = truth_map.get(p["event_id"])
        if not t:
            continue
        y_pred = p.get("predicted_rating")
        y_cont = p.get("predicted_rating_continuous", y_pred)
        joined.append({
            "event_id": p["event_id"],
            "media_type": t["media_type"],
            "regime": t.get("regime", "realtime_stream"),
            "title": t["title"],
            "date": t["date"],
            "y_true": t.get("rating"),
            "y_pred": y_pred,
            "y_pred_cont": y_cont,
            "abs_err": abs(float(t["rating"]) - float(y_pred)) if (t.get("rating") is not None and y_pred is not None) else None,
            "public_star_est": p.get("public_star_est"),
            "base_personal_mean": m_mean if t["media_type"] == "movie" else b_mean,
            "true_comment": t.get("comment", ""),
            "pred_summary": p.get("predicted_reaction_summary", ""),
            "pred_resonance": p.get("likely_resonance_points", []),
            "pred_friction": p.get("likely_friction_points", []),
            "pred_reasoning": p.get("reasoning", ""),
            "activated_belief_ids": p.get("activated_belief_ids", []),
        })

    metrics = {
        "overall": compute_metrics(joined, "overall"),
        "realtime_only": compute_metrics([r for r in joined if r["regime"] == "realtime_stream"], "realtime_only"),
        "movies": compute_metrics([r for r in joined if r["media_type"] == "movie"], "movies"),
        "books": compute_metrics([r for r in joined if r["media_type"] == "book"], "books"),
    }

    judge_results = []
    debug_result = None

    if not args.skip_llm:
        client = UnifiedLLMClient(cfg)
        prompt_path = os.path.join(cfg["paths"]["prompts_dir"], "05_judge_and_debugger.md")
        judge_tpl = read_prompt_part(prompt_path, "Part A: LLM-as-a-Judge")
        debug_tpl = read_prompt_part(prompt_path, "Part B: Error Debugger")

        commented = [r for r in joined if r["true_comment"] and len(r["true_comment"]) >= 6]
        for i in tqdm(range(0, len(commented), 15), desc="LLM-as-a-Judge"):
            batch = [
                {
                    "event_id": r["event_id"],
                    "title": r["title"],
                    "true_rating": r["y_true"],
                    "true_comment": r["true_comment"],
                    "predicted_rating": r["y_pred"],
                    "predicted_reaction_summary": r["pred_summary"],
                    "predicted_resonance": r["pred_resonance"],
                    "predicted_friction": r["pred_friction"],
                }
                for r in commented[i : i + 15]
            ]
            prompt = judge_tpl.replace("{pairs_json}", json.dumps(batch, ensure_ascii=False, indent=2))
            res = client.call(prompt, tier="reasoning", expect_json=True)
            if isinstance(res, list):
                judge_results.extend(res)

        if judge_results:
            write_jsonl(os.path.join(bt_dir, "judge_scores.jsonl"), judge_results)
            scores = [int(x.get("alignment_score", 0)) for x in judge_results]
            metrics["comment_logic_judge"] = {
                "n_judged": len(scores),
                "mean_score_0_to_2": round(float(np.mean(scores)), 3),
                "exact_hit_rate_score2": round(scores.count(2) / len(scores), 4),
                "any_hit_rate_score1or2": round((scores.count(1) + scores.count(2)) / len(scores), 4),
            }

        big_errors = [r for r in joined if r["abs_err"] is not None and r["abs_err"] >= 2.0]
        if big_errors:
            with open(os.path.join(out_dir, "belief_graph.json"), "r", encoding="utf-8") as f:
                bg = json.load(f)
            payload = {
                "big_errors": big_errors[:25],
                "current_belief_cards": [
                    {"id": c["id"], "slug": c.get("slug"), "statement": c.get("statement")}
                    for c in bg.get("belief_cards", [])
                ],
            }
            dbg_prompt = debug_tpl.replace("{errors_json}", json.dumps(payload, ensure_ascii=False, indent=2))
            debug_result = client.call(dbg_prompt, tier="reasoning", expect_json=True)
            with open(os.path.join(bt_dir, "error_diagnosis.json"), "w", encoding="utf-8") as f:
                json.dump(debug_result, f, ensure_ascii=False, indent=2)

    with open(os.path.join(bt_dir, "metrics_report.json"), "w", encoding="utf-8") as f:
        json.dump(metrics, f, ensure_ascii=False, indent=2)

    ov = metrics["overall"]
    md = [
        "# 留出盲测回测评估报告 (Hold-out Backtest)",
        "",
        "## 核心量化指标总览",
        "| 子集 | 样本数 | 真实均分 | 预测均分 | 连续 MAE | 个人均分基线 MAE | 大众基准分 MAE | Pearson r | 低分(1-2★) F1 | 高分(5★) F1 |",
        "| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for key in ["overall", "realtime_only", "movies", "books"]:
        m = metrics[key]
        if m.get("n", 0) < 3:
            continue
        md.append(
            f"| {key} | {m['n']} | {m['true_mean']} | {m['pred_mean']} | **{m['mae_continuous']}** | "
            f"{m['baseline_personal_mean_mae']} | {m['baseline_public_star_mae']} | **{m['pearson_r']}** | "
            f"{m['low_rating_1_2_f1']} | {m['high_rating_5_f1']} |"
        )

    if "comment_logic_judge" in metrics:
        j = metrics["comment_logic_judge"]
        md += [
            "",
            "## 短评逻辑维度命中率 (LLM-as-a-Judge)",
            f"- 盲评带短评样本数：**{j['n_judged']}**",
            f"- 平均逻辑吻合度（0–2 分制）：**{j['mean_score_0_to_2']}**",
            f"- 精准命中率（2 分）：**{j['exact_hit_rate_score2']*100:.1f}%**",
            f"- 有效命中率（1–2 分）：**{j['any_hit_rate_score1or2']*100:.1f}%**",
        ]

    if debug_result and isinstance(debug_result, dict):
        md += ["", "## 系统性偏差诊断（来自大错题复盘）"]
        for b in debug_result.get("systematic_biases_found", []):
            md.append(f"- {b}")

    summary_path = os.path.join(bt_dir, "evaluation_summary.md")
    with open(summary_path, "w", encoding="utf-8") as f:
        f.write("\n".join(md) + "\n")

    print("\nEvaluation Complete! Overall Metrics:")
    print(json.dumps(ov, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
