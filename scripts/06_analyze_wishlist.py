#!/usr/bin/env python3
"""
Step 6 (100% Local & Free, Zero API Calls):
Analyzes the isolated wishlist radar layer, yearly hoarding-to-completion funnel,
foreign-language shift, and academic vs. popular publisher conversion gap.

Usage:
  python scripts/06_analyze_wishlist.py --config config.yaml
"""

import argparse
import json
import os
from collections import Counter

from llm_client import load_config, read_jsonl

ACADEMIC_PUBLISHERS = {
    "商务印书馆", "社会科学文献出版社", "北京大学出版社", "中国社会科学出版社",
    "上海人民出版社", "生活·读书·新知三联书店", "中国人民大学出版社", "中华书局",
    "清华大学出版社", "复旦大学出版社", "广西师范大学出版社", "南京大学出版社",
}

POPULAR_GENRE_PUBLISHERS = {
    "北京联合出版公司", "湖南文艺出版社", "江苏凤凰文艺出版社", "重庆出版社",
    "四川科学技术出版社", "新星出版社", "花城出版社", "人民文学出版社",
    "上海文艺出版社", "天津人民出版社", "上海译文出版社", "南海出版公司",
}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", default="config.yaml")
    args = parser.parse_args()

    cfg = load_config(args.config)
    clean_dir = cfg["paths"]["clean_dir"]
    rep_dir = os.path.join(cfg["paths"]["output_dir"], "reports")
    os.makedirs(rep_dir, exist_ok=True)

    wishlist = read_jsonl(os.path.join(clean_dir, "wishlist_radar.jsonl"))
    train = read_jsonl(os.path.join(clean_dir, "train_events.jsonl"))
    truth_path = os.path.join(clean_dir, "test_holdout_truth.jsonl")
    truth = read_jsonl(truth_path) if os.path.exists(truth_path) else []
    completed_books = [r for r in (train + truth) if r["media_type"] == "book"]
    wish_books = [r for r in wishlist if r["media_type"] == "book"]

    wish_by_year = Counter(r["date"][:4] for r in wish_books)
    done_by_year = Counter(r["date"][:4] for r in completed_books)
    wish_en_by_year = Counter(r["date"][:4] for r in wish_books if r.get("is_english_title"))
    done_en_by_year = Counter(r["date"][:4] for r in completed_books if r.get("is_english_title"))

    years = sorted(set(wish_by_year.keys()) | set(done_by_year.keys()))
    yearly_funnel = []
    for y in years:
        w, d = wish_by_year[y], done_by_year[y]
        yearly_funnel.append({
            "year": y,
            "wishlist_added": w,
            "books_completed": d,
            "wish_to_done_ratio": round(w / d, 2) if d > 0 else None,
            "wishlist_english_pct": round(wish_en_by_year[y] / w * 100, 1) if w > 0 else 0.0,
            "completed_english_pct": round(done_en_by_year[y] / d * 100, 1) if d > 0 else 0.0,
        })

    acad_wish = sum(1 for r in wish_books if r.get("publisher") in ACADEMIC_PUBLISHERS)
    acad_done = sum(1 for r in completed_books if r.get("publisher") in ACADEMIC_PUBLISHERS)
    pop_wish = sum(1 for r in wish_books if r.get("publisher") in POPULAR_GENRE_PUBLISHERS)
    pop_done = sum(1 for r in completed_books if r.get("publisher") in POPULAR_GENRE_PUBLISHERS)

    stats = {
        "total_wishlist_books": len(wish_books),
        "total_completed_books": len(completed_books),
        "publisher_conversion_gap": {
            "academic_12_houses": {"wishlist": acad_wish, "completed": acad_done, "conversion_pct": round(acad_done / acad_wish * 100, 2) if acad_wish else None},
            "popular_genre_12_houses": {"wishlist": pop_wish, "completed": pop_done, "conversion_pct": round(pop_done / pop_wish * 100, 2) if pop_wish else None},
        },
        "yearly_funnel": yearly_funnel,
        "top_publishers_wishlist": Counter(r.get("publisher") for r in wish_books if r.get("publisher")).most_common(15),
        "top_publishers_completed": Counter(r.get("publisher") for r in completed_books if r.get("publisher")).most_common(15),
        "top_authors_wishlist": Counter(r.get("creator") for r in wish_books if r.get("creator")).most_common(15),
        "top_authors_completed": Counter(r.get("creator") for r in completed_books if r.get("creator")).most_common(15),
    }

    out_path = os.path.join(rep_dir, "wishlist_radar_stats.json")
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(stats, f, ensure_ascii=False, indent=2)

    print(f"Wishlist radar analytics saved to: {out_path}")
    print(f"Academic publishers conversion: {acad_done}/{acad_wish} ({stats['publisher_conversion_gap']['academic_12_houses']['conversion_pct']}%)")
    print(f"Popular/Genre publishers conversion: {pop_done}/{pop_wish} ({stats['publisher_conversion_gap']['popular_genre_12_houses']['conversion_pct']}%)")


if __name__ == "__main__":
    main()
