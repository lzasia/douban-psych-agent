#!/usr/bin/env python3
"""
Step 0: Douban Reading/Movie Export ETL, Regime Tagging & Strict Temporal Split
-------------------------------------------------------------------------------
Features:
1. Parses Douban movies & books Excel exports (from Douban Export Assistant Plus)
2. Automatically detects backfill bursts (days with >= batch_threshold completed items)
   and retrospective comments (e.g. childhood/school memories, re-reads)
3. Builds a 4-tier evidence pyramid:
   - Tier 1: Completed items with valid comments OR extreme ratings (1-2★ / 5★)
   - Tier 2: Commented wishlist items + stalled "in-progress" books (implicit_dnf)
   - Tier 3: Standard 3-4★ completed items without comments
   - Tier 4: Uncommented wishlist items (isolated radar layer; never mixed into value inference)
4. Performs strict forward temporal split (--split-date auto computes the 80/20 split on
   the active real-time stream; or specify YYYY-MM-DD explicitly)
5. Physically separates test_holdout_masked.jsonl (zero leakage) from test_holdout_truth.jsonl

Usage:
  python scripts/00_prepare_data.py \
    --movies data/raw/douban_movies.xlsx \
    --books data/raw/douban_books.xlsx \
    --out data/clean \
    --split-date auto
"""

import argparse
import json
import os
import re
from collections import Counter
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd


KNOWN_MOVIE_GENRES = {
    "剧情", "喜剧", "动作", "爱情", "科幻", "动画", "悬疑", "惊悚", "恐怖",
    "犯罪", "同性", "音乐", "歌舞", "传记", "历史", "战争", "西部", "奇幻",
    "冒险", "灾难", "武侠", "古装", "情色", "纪录片", "短片", "家庭", "儿童",
    "运动", "真人秀", "脱口秀", "黑色电影", "戏曲", "鬼怪", "荒诞"
}

RETRO_KEYWORDS = [
    "补标", "小学", "初中", "高中", "高一", "高二", "高三", "中学",
    "童年", "小时候", "多年前", "很多年前", "当年看", "当年读", "课上看的"
]

PLACEHOLDER_PATTERNS = [
    re.compile(r"^\d+$"),
    re.compile(r"^[\.\-\_\s]+$"),
]


def clean_str(val: Any) -> str:
    if pd.isna(val):
        return ""
    s = str(val).strip()
    return "" if s.lower() == "nan" else s


def extract_subject_id(url: str) -> str:
    m = re.search(r"/subject/(\d+)/", url or "")
    return m.group(1) if m else ""


def is_valid_comment(comment: str) -> bool:
    if not comment:
        return False
    for pat in PLACEHOLDER_PATTERNS:
        if pat.match(comment):
            return False
    return True


def is_retrospective_comment(comment: str) -> bool:
    return bool(comment) and any(kw in comment for kw in RETRO_KEYWORDS)


def parse_movie_info(raw_info: str) -> Dict[str, Any]:
    if not raw_info:
        return {"release_year": None, "genres": [], "summary_meta": ""}
    parts = [p.strip() for p in raw_info.split("/") if p.strip()]
    release_year = None
    if parts:
        m = re.search(r"(19\d{2}|20\d{2})", parts[0])
        if m:
            release_year = int(m.group(1))
    genres = [p for p in parts if p in KNOWN_MOVIE_GENRES]
    meta_tokens = []
    if release_year:
        meta_tokens.append(str(release_year))
    if genres:
        meta_tokens.append("/".join(genres[:5]))
    dur = [p for p in parts if "分钟" in p]
    if dur:
        meta_tokens.append(dur[0])
    return {
        "release_year": release_year,
        "genres": genres,
        "summary_meta": " | ".join(meta_tokens),
    }


def is_mostly_english(title: str) -> bool:
    if not title:
        return False
    ascii_letters = sum(1 for ch in title if ch.isascii() and ch.isalpha())
    cjk_chars = sum(1 for ch in title if "一" <= ch <= "鿿")
    return ascii_letters >= 4 and cjk_chars == 0


def parse_pub_year(val: Any) -> Optional[int]:
    s = clean_str(val)
    m = re.search(r"(18\d{2}|19\d{2}|20\d{2})", s)
    return int(m.group(1)) if m else None


def assign_half_year_bucket(date_str: str) -> str:
    if not date_str or len(date_str) < 7:
        return "unknown"
    y = date_str[:4]
    m = int(date_str[5:7])
    return f"{y}-{'H1' if m <= 6 else 'H2'}"


def detect_realtime_start(completed_records: List[Dict[str, Any]]) -> str:
    """Auto-detect when regular commented logging began (first year with >=15% comment rate)."""
    by_year = Counter()
    comm_by_year = Counter()
    for r in completed_records:
        y = r["date"][:4]
        by_year[y] += 1
        if r["flags"]["has_comment"]:
            comm_by_year[y] += 1
    for y in sorted(by_year.keys()):
        if by_year[y] >= 15 and (comm_by_year[y] / by_year[y]) >= 0.15:
            return f"{y}-01-01"
    return min(r["date"] for r in completed_records) if completed_records else "2020-01-01"


def build_records(
    movies_path: Optional[str],
    books_path: Optional[str],
    split_date: str = "auto",
    realtime_start: str = "auto",
    holdout_ratio: float = 0.2,
    batch_threshold: int = 5,
) -> Tuple[List[Dict], List[Dict], List[Dict], List[Dict], List[Dict], Dict]:

    completed_records: List[Dict[str, Any]] = []
    tier2_records: List[Dict[str, Any]] = []
    wishlist_records: List[Dict[str, Any]] = []
    dropped_counts = Counter()

    if movies_path and os.path.exists(movies_path):
        m_df = pd.read_excel(movies_path, sheet_name="全部")
        m_done_dates = m_df[m_df["状态"] == "已看"]["标记日期"].dropna().astype(str).value_counts()
        m_batch_days = set(m_done_dates[m_done_dates >= batch_threshold].index)

        for _, row in m_df.iterrows():
            status = clean_str(row.get("状态"))
            title_full = clean_str(row.get("片名"))
            title = title_full.split("/")[0].strip() if title_full else ""
            url = clean_str(row.get("豆瓣链接"))
            sid = extract_subject_id(url) or str(abs(hash(title_full)))[:10]
            date_raw = clean_str(row.get("标记日期"))
            dt = pd.to_datetime(date_raw, errors="coerce")
            if pd.isna(dt):
                dropped_counts["movie_missing_date"] += 1
                continue
            date_str = dt.strftime("%Y-%m-%d")

            rating_val = row.get("我的评分(1-5)")
            rating = int(rating_val) if pd.notna(rating_val) else None

            raw_comment = clean_str(row.get("短评"))
            comment = raw_comment if is_valid_comment(raw_comment) else ""
            if raw_comment and not comment:
                dropped_counts["movie_placeholder_comment_cleaned"] += 1

            tags = [t for t in clean_str(row.get("标签")).split() if t]
            meta = parse_movie_info(clean_str(row.get("影片信息(原文)")))

            is_batch = date_str in m_batch_days
            is_retro = is_retrospective_comment(comment)

            rec = {
                "event_id": f"movie_{sid}",
                "media_type": "movie",
                "status": status,
                "subject_id": sid,
                "title": title,
                "title_full": title_full,
                "creator": "",
                "release_year": meta["release_year"],
                "genres": meta["genres"],
                "meta_summary": meta["summary_meta"],
                "raw_meta": clean_str(row.get("影片信息(原文)"))[:300],
                "date": date_str,
                "time_bucket": assign_half_year_bucket(date_str),
                "rating": rating,
                "comment": comment,
                "comment_len": len(comment),
                "tags": tags,
                "regime": "realtime_stream",
                "flags": {
                    "is_batch_day": is_batch,
                    "is_retrospective": is_retro,
                    "is_extreme_rating": rating in (1, 2, 5),
                    "has_comment": bool(comment),
                },
                "douban_url": url,
            }

            if status == "已看":
                rec["evidence_tier"] = 1 if (comment or rating in (1, 2, 5)) else 3
                completed_records.append(rec)
            elif status == "想看":
                rec["evidence_tier"] = 2 if comment else 4
                if comment:
                    tier2_records.append(rec)
                wishlist_records.append(rec)

    if books_path and os.path.exists(books_path):
        b_df = pd.read_excel(books_path, sheet_name="全部")
        b_done_dates = b_df[b_df["状态"] == "已读"]["标记日期"].dropna().astype(str).value_counts()
        b_batch_days = set(b_done_dates[b_done_dates >= batch_threshold].index)

        for _, row in b_df.iterrows():
            status = clean_str(row.get("状态"))
            title = clean_str(row.get("书名"))
            url = clean_str(row.get("豆瓣链接"))
            sid = extract_subject_id(url) or str(abs(hash(title)))[:10]
            date_raw = clean_str(row.get("标记日期"))
            dt = pd.to_datetime(date_raw, errors="coerce")
            if pd.isna(dt) or title == "未知图书":
                dropped_counts["book_missing_date_or_unknown"] += 1
                continue
            date_str = dt.strftime("%Y-%m-%d")

            rating_val = row.get("我的评分(1-5)")
            rating = int(rating_val) if pd.notna(rating_val) else None

            raw_comment = clean_str(row.get("短评"))
            comment = raw_comment if is_valid_comment(raw_comment) else ""
            if raw_comment and not comment:
                dropped_counts["book_placeholder_comment_cleaned"] += 1

            tags = [t for t in clean_str(row.get("标签")).split() if t]
            author = clean_str(row.get("作者"))
            publisher = clean_str(row.get("出版社"))
            pub_year = parse_pub_year(row.get("出版年"))
            days_reading = row.get("在读至今(天)")
            days_reading_val = int(days_reading) if pd.notna(days_reading) else None

            is_batch = (status == "已读") and (date_str in b_batch_days)
            is_retro = is_retrospective_comment(comment)

            meta_parts = [p for p in [author, publisher, str(pub_year) if pub_year else ""] if p]
            rec = {
                "event_id": f"book_{sid}",
                "media_type": "book",
                "status": status,
                "subject_id": sid,
                "title": title,
                "title_full": title,
                "creator": author,
                "publisher": publisher,
                "release_year": pub_year,
                "genres": [],
                "is_english_title": is_mostly_english(title),
                "meta_summary": " | ".join(meta_parts),
                "raw_meta": clean_str(row.get("出版信息(原文)"))[:300],
                "date": date_str,
                "time_bucket": assign_half_year_bucket(date_str),
                "rating": rating,
                "comment": comment,
                "comment_len": len(comment),
                "tags": tags,
                "days_in_progress": days_reading_val,
                "regime": "realtime_stream",
                "flags": {
                    "is_batch_day": is_batch,
                    "is_retrospective": is_retro,
                    "is_extreme_rating": rating in (1, 2, 5),
                    "has_comment": bool(comment),
                    "is_implicit_dnf": status == "在读" and (days_reading_val or 0) >= 180,
                },
                "douban_url": url,
            }

            if status == "已读":
                rec["evidence_tier"] = 1 if (comment or rating in (1, 2, 5)) else 3
                completed_records.append(rec)
            elif status == "在读":
                rec["evidence_tier"] = 2
                tier2_records.append(rec)
            elif status == "想读":
                rec["evidence_tier"] = 2 if comment else 4
                if comment:
                    tier2_records.append(rec)
                wishlist_records.append(rec)

    completed_records.sort(key=lambda x: (x["date"], x["event_id"]))
    tier2_records.sort(key=lambda x: (x["date"], x["event_id"]))
    wishlist_records.sort(key=lambda x: (x["date"], x["event_id"]))

    if realtime_start == "auto":
        realtime_start = detect_realtime_start(completed_records)

    for rec in completed_records + tier2_records + wishlist_records:
        if rec["date"] < realtime_start or rec["flags"].get("is_batch_day") or rec["flags"].get("is_retrospective"):
            rec["regime"] = "backfill_prior"
        else:
            rec["regime"] = "realtime_stream"

    # Compute automatic 80/20 temporal split on real-time stream if requested
    if split_date == "auto":
        rt_items = [r for r in completed_records if r["date"] >= realtime_start]
        pool = rt_items if len(rt_items) >= 50 else completed_records
        idx = max(1, int(len(pool) * (1.0 - holdout_ratio)))
        split_date = pool[min(idx, len(pool) - 1)]["date"]

    train_records = [r for r in completed_records if r["date"] <= split_date]
    test_truth = [r for r in completed_records if r["date"] > split_date]

    test_masked = [
        {
            "event_id": r["event_id"],
            "media_type": r["media_type"],
            "subject_id": r["subject_id"],
            "title": r["title"],
            "title_full": r["title_full"],
            "creator": r["creator"],
            "publisher": r.get("publisher", ""),
            "release_year": r["release_year"],
            "genres": r["genres"],
            "meta_summary": r["meta_summary"],
            "date": r["date"],
            "time_bucket": r["time_bucket"],
            "douban_url": r["douban_url"],
        }
        for r in test_truth
    ]

    def rating_stats(records: List[Dict]) -> Dict[str, Any]:
        rs = [r["rating"] for r in records if r["rating"] is not None]
        if not rs:
            return {"count": 0, "mean": 3.5, "median": 3.5, "std": 0.0, "star_distribution": {str(s): 0.2 for s in range(1, 6)}}
        dist = {str(s): round(rs.count(s) / len(rs), 4) for s in range(1, 6)}
        return {
            "count": len(rs),
            "mean": round(float(np.mean(rs)), 3),
            "median": float(np.median(rs)),
            "std": round(float(np.std(rs, ddof=1)), 3) if len(rs) > 1 else 0.0,
            "star_distribution": dist,
        }

    train_rt = [r for r in train_records if r["regime"] == "realtime_stream"]
    # Recent 2 years prior to split_date for drift-calibrated prior
    split_year = int(split_date[:4])
    recent_cutoff = f"{split_year - 2}-01-01"
    train_recent = [r for r in train_rt if r["date"] >= recent_cutoff] or train_rt or train_records

    summary = {
        "split_config": {
            "realtime_start": realtime_start,
            "split_date": split_date,
            "recent_prior_start": recent_cutoff,
            "batch_threshold_per_day": batch_threshold,
        },
        "counts": {
            "train_total": len(train_records),
            "train_backfill_prior": sum(1 for r in train_records if r["regime"] == "backfill_prior"),
            "train_realtime_stream": len(train_rt),
            "train_tier1": sum(1 for r in train_records if r["evidence_tier"] == 1),
            "train_with_comment": sum(1 for r in train_records if r["flags"]["has_comment"]),
            "test_holdout_total": len(test_truth),
            "test_holdout_movies": sum(1 for r in test_truth if r["media_type"] == "movie"),
            "test_holdout_books": sum(1 for r in test_truth if r["media_type"] == "book"),
            "test_holdout_rated": sum(1 for r in test_truth if r["rating"] is not None),
            "test_holdout_with_comment": sum(1 for r in test_truth if r["flags"]["has_comment"]),
            "tier2_auxiliary_total": len(tier2_records),
            "tier2_implicit_dnf_books": sum(1 for r in tier2_records if r["flags"].get("is_implicit_dnf")),
            "tier2_commented_wishlist": sum(1 for r in tier2_records if r["status"] in ("想读", "想看")),
            "wishlist_radar_total": len(wishlist_records),
            "dropped_or_cleaned": dict(dropped_counts),
        },
        "train_calibration_priors": {
            "realtime_all": rating_stats(train_rt),
            "recent_all": rating_stats(train_recent),
            "recent_movies": rating_stats([r for r in train_recent if r["media_type"] == "movie"]),
            "recent_books": rating_stats([r for r in train_recent if r["media_type"] == "book"]),
        },
        "train_time_buckets": dict(Counter(r["time_bucket"] for r in train_rt)),
        "test_time_buckets": dict(Counter(r["time_bucket"] for r in test_truth)),
    }

    return train_records, test_masked, test_truth, tier2_records, wishlist_records, summary


def write_jsonl(path: str, records: List[Dict]) -> None:
    with open(path, "w", encoding="utf-8") as f:
        for r in records:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


def main():
    parser = argparse.ArgumentParser(description="Clean and temporally split Douban exports.")
    parser.add_argument("--movies", default=None, help="Path to Douban movies xlsx")
    parser.add_argument("--books", default=None, help="Path to Douban books xlsx")
    parser.add_argument("--out", default="data/clean", help="Output directory")
    parser.add_argument("--split-date", default="auto", help="Temporal split date YYYY-MM-DD or 'auto'")
    parser.add_argument("--realtime-start", default="auto", help="Start of real-time logging YYYY-MM-DD or 'auto'")
    parser.add_argument("--holdout-ratio", type=float, default=0.2, help="Holdout ratio when split-date=auto")
    parser.add_argument("--batch-threshold", type=int, default=5, help="Daily count threshold for batch backfill")
    args = parser.parse_args()

    if not args.movies and not args.books:
        raise SystemExit("Provide at least one of --movies or --books")

    os.makedirs(args.out, exist_ok=True)
    train, test_masked, test_truth, tier2, wishlist, summary = build_records(
        args.movies, args.books, args.split_date, args.realtime_start, args.holdout_ratio, args.batch_threshold
    )

    write_jsonl(os.path.join(args.out, "train_events.jsonl"), train)
    write_jsonl(os.path.join(args.out, "test_holdout_masked.jsonl"), test_masked)
    write_jsonl(os.path.join(args.out, "test_holdout_truth.jsonl"), test_truth)
    write_jsonl(os.path.join(args.out, "tier2_auxiliary.jsonl"), tier2)
    write_jsonl(os.path.join(args.out, "wishlist_radar.jsonl"), wishlist)

    with open(os.path.join(args.out, "dataset_summary.json"), "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)

    print("ETL complete! Split config:", json.dumps(summary["split_config"], ensure_ascii=False))
    print("Counts:", json.dumps(summary["counts"], ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
