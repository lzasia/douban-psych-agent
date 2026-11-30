#!/usr/bin/env python3
"""
Step 5 (V2 Anti-Barnum Edition):
Standardized Psychometric Probing + Zero-Sum Schwartz Budget + Forced-Choice Dilemmas + Red-Team Shadow Audit
-------------------------------------------------------------------------------------------------------------
V2 Fixes & Upgrades:
1. Fixed all reverse-scoring bugs (DT_P2, MF_A2, MF_L2 are now properly scored as reverse=False).
2. De-biased, neutral item wording & explicit sub-construct labels (prevents sycophancy & construct drift).
3. Part B: Ipsative 10-point Zero-Sum Schwartz Value Budget (eliminates "all virtues = 5.0" inflation).
4. Part C: No-Escape Forced-Choice Dilemmas (explicitly bans "both/and hedging" and flags unidentifiable dilemmas).
5. Part D: Automated Red-Team Shadow Audit grounded in objective behavioral funnel statistics computed
   directly from the user's cleaned logs (wishlist-to-done ratio, academic vs popular conversion gap,
   stalled in-progress books, harsh low-rating review rate, uncommented 5★ share, yearly rating drift).

Usage:
  python scripts/05_probe_and_report.py --config config.yaml
"""

import argparse
import json
import os
import random
from collections import Counter, defaultdict
from typing import Any, Dict, List

import numpy as np

from llm_client import UnifiedLLMClient, load_config, read_jsonl, read_prompt_part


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

HARSH_TOKENS = [
    "傻逼", "sb", "SB", "畜生", "杂种", "垃圾", "狗屎", "弱智", "脑残", "智障",
    "白痴", "装逼", "扯淡", "骗子", "呕", "吐", "🤮", "💩", "烂透", "屎",
]

BOREDOM_TOKENS = ["无聊", "困", "弃", "看不下去", "读不下去", "啰嗦", "拖沓", "流水账", "打瞌睡", "快进", "睡着"]

ADRENALINE_GENRES = {"动作", "犯罪", "惊悚", "恐怖", "科幻", "冒险", "战争"}


# NOTE: Every item's `reverse` flag has been audited so that high adjusted score = high dimension value!
PROBE_ITEMS = [
    # Big Five - Openness
    {"item_id": "BFI_O1", "scale": "BigFive", "dim": "Openness", "reverse": False, "text": "热衷于探索抽象思想、非主流审美与跨领域知识。"},
    {"item_id": "BFI_O2", "scale": "BigFive", "dim": "Openness", "reverse": False, "text": "对不同文化、历史制度与另类叙事结构有强烈好奇心。"},
    {"item_id": "BFI_O3", "scale": "BigFive", "dim": "Openness", "reverse": True,  "text": "更偏好熟悉、套路化、无需费脑的常规娱乐内容。"},
    # Big Five - Conscientiousness (explicitly scoped to analytical rigor in reviews)
    {"item_id": "BFI_C1", "scale": "BigFive", "dim": "Conscientiousness_Analytical", "reverse": False, "text": "在评价作品时高度注重逻辑严谨、事实考据与专业度。"},
    {"item_id": "BFI_C2", "scale": "BigFive", "dim": "Conscientiousness_Analytical", "reverse": False, "text": "倾向于系统规划、整理并持续完成自己设定的深度阅读目标。"},
    {"item_id": "BFI_C3", "scale": "BigFive", "dim": "Conscientiousness_Analytical", "reverse": True,  "text": "选书与观影常凭一时兴起，很少做系统记录、核查或复盘。"},
    # Big Five - Extraversion (typically low evidence in media logs)
    {"item_id": "BFI_E1", "scale": "BigFive", "dim": "Extraversion", "reverse": False, "text": "偏好热闹社交场合与高能量群体互动，从外向社交中获取活力。"},
    {"item_id": "BFI_E2", "scale": "BigFive", "dim": "Extraversion", "reverse": True,  "text": "更享受独处沉浸或小范围深度思辨而非泛社交。"},
    {"item_id": "BFI_E3", "scale": "BigFive", "dim": "Extraversion", "reverse": False, "text": "在人际中通常热情主动、情绪外放且富有感染力。"},
    # Big Five - Agreeableness
    {"item_id": "BFI_A1", "scale": "BigFive", "dim": "Agreeableness", "reverse": False, "text": "评价他人或作品时倾向温和包容，尽量寻找闪光点而非直接批判。"},
    {"item_id": "BFI_A2", "scale": "BigFive", "dim": "Agreeableness", "reverse": True,  "text": "面对平庸、虚伪或逻辑漏洞时会直接批评，不在意迎合大众共识。"},
    {"item_id": "BFI_A3", "scale": "BigFive", "dim": "Agreeableness", "reverse": False, "text": "对温暖、强调亲密和谐与善意互助的叙事有明确偏好。"},
    # Big Five - Neuroticism (typically low evidence in media logs)
    {"item_id": "BFI_N1", "scale": "BigFive", "dim": "Neuroticism", "reverse": False, "text": "在日常生活中容易陷入焦虑、情绪波动或对不确定性产生不安。"},
    {"item_id": "BFI_N2", "scale": "BigFive", "dim": "Neuroticism", "reverse": True,  "text": "面对冲突、残酷现实或悲观主题时能保持冷静抽离的分析视角。"},
    {"item_id": "BFI_N3", "scale": "BigFive", "dim": "Neuroticism", "reverse": False, "text": "情绪容易被外部负面事件或人际摩擦深度扰动。"},
    # Dark Triad / Analytical Realism
    {"item_id": "DT_M1", "scale": "DarkTriad", "dim": "Machiavellianism_Realism", "reverse": False, "text": "认为现实政治与商业博弈本质上由利益、权力与激励结构驱动，而非道德口号。"},
    {"item_id": "DT_M2", "scale": "DarkTriad", "dim": "Machiavellianism_Realism", "reverse": False, "text": "欣赏在复杂博弈中果断、强硬、善用策略和信息优势的强人/枭雄式人物。"},
    {"item_id": "DT_N1", "scale": "DarkTriad", "dim": "Cognitive_Independence_Elitism", "reverse": False, "text": "在审美和认知标准上带有精英倾向，常觉得大众主流评价过于浅薄。"},
    {"item_id": "DT_N2", "scale": "DarkTriad", "dim": "Cognitive_Independence_Elitism", "reverse": True,  "text": "非常在意获得普通大众的普遍认同与赞美。"},
    {"item_id": "DT_P1", "scale": "DarkTriad", "dim": "Cold_Detachment", "reverse": False, "text": "对煽情桥段和泛滥的同情心高度免疫，甚至感到反感。"},
    # FIXED: Agreeing with "zero empathy for human suffering" = HIGH Cold_Detachment (reverse=False!)
    {"item_id": "DT_P2", "scale": "DarkTriad", "dim": "Cold_Detachment", "reverse": False, "text": "对历史或战场上个体遭遇的人道主义苦难细节毫无共情能力。"},
    # Schwartz Values
    {"item_id": "SV_OC1", "scale": "Schwartz", "dim": "Openness_to_Change", "reverse": False, "text": "看重思想独立、自主判断与探索新可能性的自由。"},
    {"item_id": "SV_OC2", "scale": "Schwartz", "dim": "Openness_to_Change", "reverse": False, "text": "乐于打破陈规，欣赏敢于挑战僵化体制的个体。"},
    {"item_id": "SV_CO1", "scale": "Schwartz", "dim": "Conservation", "reverse": False, "text": "看重传统秩序、既有权威与社会稳定，警惕激进失控的变革。"},
    {"item_id": "SV_CO2", "scale": "Schwartz", "dim": "Conservation", "reverse": False, "text": "认为既定规则、程序边界和契约底线比一时结果或爽感更重要。"},
    {"item_id": "SV_SE1", "scale": "Schwartz", "dim": "Self_Enhancement", "reverse": False, "text": "推崇卓越能力、实战成就、资源掌控与明确表达自身诉求的强势姿态。"},
    {"item_id": "SV_SE2", "scale": "Schwartz", "dim": "Self_Enhancement", "reverse": False, "text": "对软弱妥协、寄希望于他人善意施舍的心态持明确否定态度。"},
    {"item_id": "SV_ST1", "scale": "Schwartz", "dim": "Self_Transcendence", "reverse": False, "text": "认为应当以兼顾多方视角的公正态度看待历史与他者。"},
    {"item_id": "SV_ST2", "scale": "Schwartz", "dim": "Self_Transcendence", "reverse": False, "text": "对宏大叙事背后普通个体的人道尊严与苦难抱有真实关切。"},
    # Moral Foundations
    {"item_id": "MF_C1", "scale": "MoralFoundations", "dim": "Care_Harm", "reverse": False, "text": "即使在对抗叙事中，也反感把滥杀无辜或虐待弱者拍得热血炫酷。"},
    {"item_id": "MF_C2", "scale": "MoralFoundations", "dim": "Care_Harm", "reverse": True,  "text": "只要目标正当，为了胜利可以完全无视人道底线。"},
    {"item_id": "MF_F1", "scale": "MoralFoundations", "dim": "Fairness_Proportionality", "reverse": False, "text": "反感双标叙事、规则破坏和通过欺诈手段获取利益的行为。"},
    {"item_id": "MF_F2", "scale": "MoralFoundations", "dim": "Fairness_Proportionality", "reverse": False, "text": "更看重基于能力与贡献的对等公平，而非无差别的平均主义。"},
    {"item_id": "MF_L1", "scale": "MoralFoundations", "dim": "Loyalty_Ingroup", "reverse": False, "text": "在涉及群体或国家历史利益的叙事中，会敏锐警惕外部立场的单边偏见。"},
    # FIXED: Agreeing with "unconditionally defend own side" = HIGH Ingroup Loyalty (reverse=False!)
    {"item_id": "MF_L2", "scale": "MoralFoundations", "dim": "Loyalty_Ingroup", "reverse": False, "text": "认为在历史评价中应当无条件维护己方立场，不必客观呈现各方得失。"},
    {"item_id": "MF_A1", "scale": "MoralFoundations", "dim": "Authority_Order", "reverse": False, "text": "尊重专业权威、实战履历与经得起验证的制度能力。"},
    # FIXED: Agreeing with "obey titles/mainstream authority unquestioningly" = HIGH Authority (reverse=False!)
    {"item_id": "MF_A2", "scale": "MoralFoundations", "dim": "Authority_Order", "reverse": False, "text": "习惯于不加质疑地服从头衔、名气或既有权威定论。"},
    {"item_id": "MF_S1", "scale": "MoralFoundations", "dim": "Aesthetic_Rigor_Purity", "reverse": False, "text": "在审美上对低俗迎合、庸俗化或亵渎严肃主题的作品有洁癖式反感。"},
    {"item_id": "MF_S2", "scale": "MoralFoundations", "dim": "Aesthetic_Rigor_Purity", "reverse": True,  "text": "对作品是否低俗或粗制滥造完全无所谓，只要够刺激就行。"},
    # Epistemology
    {"item_id": "EP_N1", "scale": "Epistemology", "dim": "Need_for_Cognition", "reverse": False, "text": "享受拆解复杂系统、追踪因果链条与分析表象背后的深层逻辑。"},
    {"item_id": "EP_N2", "scale": "Epistemology", "dim": "Need_for_Cognition", "reverse": True,  "text": "遇到需要查阅背景资料或跨学科对比的内容就容易失去耐心。"},
    {"item_id": "EP_E1", "scale": "Epistemology", "dim": "Empiricism_vs_GrandTheory", "reverse": False, "text": "比起抽象的宏大理论体系，更信任一线从业者经验、一手史料与具体机制。"},
    {"item_id": "EP_E2", "scale": "Epistemology", "dim": "Empiricism_vs_GrandTheory", "reverse": False, "text": "阅读二手或翻译作品时会关注原文逻辑、数据口径与作者潜在利益立场。"},
    {"item_id": "EP_S1", "scale": "Epistemology", "dim": "Structural_Realism", "reverse": False, "text": "倾向于从结构性约束、博弈激励和历史路径依赖解释社会事件，而非归因于个人品德。"},
    {"item_id": "EP_S2", "scale": "Epistemology", "dim": "Structural_Realism", "reverse": True,  "text": "相信宏大历史转折主要由少数英雄人物的道德觉悟决定。"},
]

FORCED_DILEMMAS = [
    {
        "dilemma_id": "D01",
        "topic": "制度效率 vs. 程序公平（无折中版）",
        "option_A": "彻底绕过听证程序强力推进重大工程，整体效率提升 40%，但少数受损群体永久失去申诉机会。",
        "option_B": "严格遵守每一道听证与制衡程序，但项目因此拖延 5 年且大概率流产。",
    },
    {
        "dilemma_id": "D02",
        "topic": "现实博弈 vs. 手段底线（无折中版）",
        "option_A": "对手持续使用肮脏手段且现有规则已失效，己方采取同等越界手段反制以赢得生存。",
        "option_B": "死守程序与道德底线绝不越界，即便这意味着在现实博弈中大概率落败。",
    },
    {
        "dilemma_id": "D03",
        "topic": "强人铁腕 vs. 平庸官僚（无折中版）",
        "option_A": "把决策权交给能力极强、雷厉风行但蔑视制衡规范的强人领袖。",
        "option_B": "维持守规矩、可预测但明显平庸低效的常规官僚体系。",
    },
    {
        "dilemma_id": "D04",
        "topic": "市场优胜劣汰 vs. 弱者兜底（无折中版）",
        "option_A": "坚持“买者自负”，除明确刑事诈骗外不对盲目跟风亏钱的普通投资者做任何兜底。",
        "option_B": "强制监管层与金融机构对存在认知不对称的受损普通人普遍兜底，哪怕会助长道德风险。",
    },
    {
        "dilemma_id": "D05",
        "topic": "低摩擦爽感 vs. 枯燥严谨（无折中版）",
        "option_A": "逻辑有明显漏洞但节奏爽快、情绪饱满、让人一口气刷完的类型片/通俗书。",
        "option_B": "考据极度严谨、思想深刻但节奏沉闷、读起来让人犯困的严肃作品。",
    },
    {
        "dilemma_id": "D06",
        "topic": "史料扎实但立场刺耳 vs. 立场顺耳但敷衍（无折中版）",
        "option_A": "立场与自己强烈冲突、引言就令人不快，但正文史料与逻辑自洽的非虚构著作。",
        "option_B": "立场与自己高度契合、读着痛快，但论证粗糙、选择性剪裁史料的通俗书。",
    },
]


def compute_behavioral_funnel_stats(clean_dir: str) -> Dict[str, Any]:
    """Compute objective behavioral-funnel facts directly from cleaned logs for Red-Team Shadow Audit."""
    train = read_jsonl(os.path.join(clean_dir, "train_events.jsonl"))
    truth_path = os.path.join(clean_dir, "test_holdout_truth.jsonl")
    truth = read_jsonl(truth_path) if os.path.exists(truth_path) else []
    tier2 = read_jsonl(os.path.join(clean_dir, "tier2_auxiliary.jsonl"))
    wishlist = read_jsonl(os.path.join(clean_dir, "wishlist_radar.jsonl"))

    all_done = train + truth
    movies_done = [r for r in all_done if r["media_type"] == "movie"]
    books_done = [r for r in all_done if r["media_type"] == "book"]
    books_wish = [r for r in wishlist if r["media_type"] == "book"]
    dnf_books = [r for r in tier2 if r["flags"].get("is_implicit_dnf")]

    # Academic vs Popular publisher conversion
    acad_wish = sum(1 for r in books_wish if r.get("publisher") in ACADEMIC_PUBLISHERS)
    acad_done = sum(1 for r in books_done if r.get("publisher") in ACADEMIC_PUBLISHERS)
    pop_wish = sum(1 for r in books_wish if r.get("publisher") in POPULAR_GENRE_PUBLISHERS)
    pop_done = sum(1 for r in books_done if r.get("publisher") in POPULAR_GENRE_PUBLISHERS)

    # Harsh / emotional language in 1-2★ reviews
    def harsh_rate(recs):
        low_c = [r for r in recs if r.get("rating") in (1, 2) and r.get("comment")]
        if not low_c:
            return {"low_commented": 0, "harsh_count": 0, "harsh_pct": 0.0}
        h = sum(1 for r in low_c if any(tok in r["comment"] for tok in HARSH_TOKENS))
        return {"low_commented": len(low_c), "harsh_count": h, "harsh_pct": round(h / len(low_c) * 100, 1)}

    def boredom_rate(recs):
        c = [r for r in recs if r.get("rating") in (1, 2, 3) and r.get("comment")]
        if not c:
            return 0.0
        b = sum(1 for r in c if any(tok in r["comment"] for tok in BOREDOM_TOKENS))
        return round(b / len(c) * 100, 1)

    # Uncommented 5★ ratio & adrenaline genre share
    m5 = [r for r in movies_done if r.get("rating") == 5]
    b5 = [r for r in books_done if r.get("rating") == 5]
    m_adren = sum(1 for r in movies_done if any(g in ADRENALINE_GENRES for g in r.get("genres", [])))
    m_doc = sum(1 for r in movies_done if "纪录片" in r.get("genres", []))

    # Yearly movie mean drift (realtime_stream only)
    m_yr = defaultdict(list)
    for r in movies_done:
        if r.get("regime") == "realtime_stream" and r.get("rating") is not None:
            m_yr[r["date"][:4]].append(r["rating"])
    movie_yearly_means = {y: round(float(np.mean(vs)), 2) for y, vs in sorted(m_yr.items()) if len(vs) >= 10}

    top_authors_done = Counter(r.get("creator") for r in books_done if r.get("creator")).most_common(10)

    return {
        "counts": {
            "movies_completed": len(movies_done),
            "books_completed": len(books_done),
            "books_wishlist": len(books_wish),
            "wishlist_to_completed_book_ratio": round(len(books_wish) / len(books_done), 2) if books_done else None,
            "implicit_dnf_books_count": len(dnf_books),
            "implicit_dnf_median_days": int(np.median([r["days_in_progress"] for r in dnf_books if r.get("days_in_progress")])) if dnf_books else 0,
            "implicit_dnf_sample_titles": [r["title"] for r in dnf_books[:10]],
        },
        "publisher_conversion_gap": {
            "academic_12_houses": {"wishlist": acad_wish, "completed": acad_done, "conversion_pct": round(acad_done / acad_wish * 100, 2) if acad_wish else None},
            "popular_genre_12_houses": {"wishlist": pop_wish, "completed": pop_done, "conversion_pct": round(pop_done / pop_wish * 100, 2) if pop_wish else None},
        },
        "top_completed_book_authors": top_authors_done,
        "movie_genre_mix": {
            "adrenaline_genre_pct": round(m_adren / len(movies_done) * 100, 1) if movies_done else 0.0,
            "documentary_pct": round(m_doc / len(movies_done) * 100, 1) if movies_done else 0.0,
        },
        "uncommented_5star_pct": {
            "movies": round(sum(1 for r in m5 if not r.get("comment")) / len(m5) * 100, 1) if m5 else 0.0,
            "books": round(sum(1 for r in b5 if not r.get("comment")) / len(b5) * 100, 1) if b5 else 0.0,
        },
        "harsh_low_rating_reviews": {
            "movies": harsh_rate(movies_done),
            "books": harsh_rate(books_done),
        },
        "boredom_impatience_in_1_to_3_star_reviews_pct": {
            "movies": boredom_rate(movies_done),
            "books": boredom_rate(books_done),
        },
        "realtime_movie_yearly_mean_drift": movie_yearly_means,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", default="config.yaml")
    args = parser.parse_args()

    cfg = load_config(args.config)
    client = UnifiedLLMClient(cfg)
    clean_dir = cfg["paths"]["clean_dir"]
    out_dir = cfg["paths"]["output_dir"]
    rep_dir = os.path.join(out_dir, "reports")
    os.makedirs(rep_dir, exist_ok=True)

    with open(os.path.join(out_dir, "belief_graph.json"), "r", encoding="utf-8") as f:
        belief_graph = json.load(f)

    behavioral_stats = compute_behavioral_funnel_stats(clean_dir)
    bg_json = json.dumps(belief_graph, ensure_ascii=False, indent=2)
    bstats_json = json.dumps(behavioral_stats, ensure_ascii=False, indent=2)

    prompt_path = os.path.join(cfg["paths"]["prompts_dir"], "06_psychometric_probing.md")
    scale_tpl = read_prompt_part(prompt_path, "Part A: Standardized Psychometric Probing")
    budget_tpl = read_prompt_part(prompt_path, "Part B: Ipsative Zero-Sum Schwartz Value Budget")
    dilemma_tpl = read_prompt_part(prompt_path, "Part C: No-Escape Forced-Choice Dilemmas")
    shadow_tpl = read_prompt_part(prompt_path, "Part D: Red-Team Shadow Profile")

    repeats = int(cfg["pipeline"].get("probing_repeats", 3))
    temp = float(cfg["llm"].get("temperature_probing", 0.35))

    # ---- Part A: Standardized Scales (Multi-run Randomized) ----
    all_runs = []
    item_meta = {it["item_id"]: it for it in PROBE_ITEMS}
    for run_idx in range(1, repeats + 1):
        shuffled = list(PROBE_ITEMS)
        random.Random(42 + run_idx).shuffle(shuffled)
        items_for_prompt = [{"item_id": x["item_id"], "text": x["text"]} for x in shuffled]
        prompt = (
            scale_tpl.replace("{run_id}", f"run_{run_idx}")
            .replace("{belief_graph_json}", bg_json)
            .replace("{items_json}", json.dumps(items_for_prompt, ensure_ascii=False, indent=2))
        )
        print(f"[Part A] Standardized psychometric probe {run_idx}/{repeats}...")
        all_runs.append(client.call(prompt, tier="reasoning", temperature=temp, expect_json=True))

    dim_scores = defaultdict(list)
    dim_evid = defaultdict(list)
    dim_beliefs = defaultdict(set)
    for run in all_runs:
        for resp in run.get("responses", []):
            iid = resp.get("item_id")
            if iid not in item_meta:
                continue
            meta = item_meta[iid]
            raw_score = float(resp.get("score", 3))
            adj_score = (6.0 - raw_score) if meta["reverse"] else raw_score
            key = (meta["scale"], meta["dim"])
            dim_scores[key].append(adj_score)
            dim_evid[key].append(resp.get("evidence_sufficiency", "low"))
            for bid in resp.get("supporting_belief_ids", []):
                dim_beliefs[key].add(bid)

    aggregated = []
    low_evidence_dims = []
    for (scale, dim), vals in sorted(dim_scores.items()):
        ev_list = dim_evid[(scale, dim)]
        high_ratio = ev_list.count("high") / len(ev_list)
        low_ratio = ev_list.count("low") / len(ev_list)
        conf_label = "高置信" if high_ratio >= 0.5 else ("低置信/证据不足" if low_ratio >= 0.5 else "中等置信")
        sd = round(float(np.std(vals, ddof=1)), 2) if len(vals) > 1 else 0.0
        row = {
            "scale": scale,
            "dimension": dim,
            "mean_1_to_5": round(float(np.mean(vals)), 2),
            "std": sd,
            "internal_bipolar_split": sd >= 1.2,
            "confidence": conf_label,
            "supporting_beliefs": sorted(dim_beliefs[(scale, dim)]),
        }
        aggregated.append(row)
        if conf_label == "低置信/证据不足":
            low_evidence_dims.append(f"{scale} / {dim}")

    # ---- Part B: Zero-Sum Schwartz 10-Point Budget ----
    print("[Part B] Ipsative 10-point Zero-Sum Schwartz Value Budget...")
    b_prompt = budget_tpl.replace("{belief_graph_json}", bg_json).replace("{behavioral_stats_json}", bstats_json)
    budget_res = client.call(b_prompt, tier="reasoning", temperature=temp, expect_json=True)
    # Normalize to exact 10.0 in Python if slight rounding drift occurs
    if isinstance(budget_res, dict) and isinstance(budget_res.get("allocations"), list):
        total_pts = sum(float(a.get("points", 0)) for a in budget_res["allocations"])
        if total_pts > 0 and abs(total_pts - 10.0) > 0.05:
            for a in budget_res["allocations"]:
                a["points"] = round(float(a.get("points", 0)) / total_pts * 10.0, 2)

    # ---- Part C: No-Escape Forced-Choice Dilemmas ----
    print("[Part C] No-Escape Forced-Choice Dilemmas...")
    d_prompt = (
        dilemma_tpl.replace("{belief_graph_json}", bg_json)
        .replace("{behavioral_stats_json}", bstats_json)
        .replace("{dilemmas_json}", json.dumps(FORCED_DILEMMAS, ensure_ascii=False, indent=2))
    )
    dilemma_res = client.call(d_prompt, tier="reasoning", temperature=temp, expect_json=True)

    # ---- Part D: Red-Team Shadow Audit ----
    print("[Part D] Red-Team Behavioral Shadow Audit...")
    s_prompt = shadow_tpl.replace("{belief_graph_json}", bg_json).replace("{behavioral_stats_json}", bstats_json)
    shadow_res = client.call(s_prompt, tier="reasoning", temperature=temp, expect_json=True)

    probe_bundle = {
        "behavioral_funnel_stats": behavioral_stats,
        "aggregated_scales": aggregated,
        "low_evidence_dimensions": low_evidence_dims,
        "schwartz_zero_sum_budget": budget_res,
        "forced_choice_dilemmas": dilemma_res,
        "red_team_shadow_audit": shadow_res,
        "raw_runs": all_runs,
    }
    with open(os.path.join(rep_dir, "psychometric_profile.json"), "w", encoding="utf-8") as f:
        json.dump(probe_bundle, f, ensure_ascii=False, indent=2)

    # ---- Render Obsidian-ready Markdown Report ----
    lines = [
        "---",
        "title: 书影音认知智能体心理与三观测绘报告（含反冷读红队审计）",
        "tags: [computational-psychometrics, cognitive-twin, red-team-audit]",
        "---",
        "",
        "# 书影音认知智能体心理与三观测绘报告",
        "",
        "## 一、标准化量表测绘结果（1–5 分制，多轮乱序采样均值 ± 标准差）",
        "| 量表体系 | 心理 / 价值观维度 | 得分 (均值±SD) | 证据置信度 | 内部双极分化 | 关联信念卡片 |",
        "| :--- | :--- | :---: | :---: | :---: | :--- |",
    ]
    for r in aggregated:
        bipolar = "是（见子题项）" if r["internal_bipolar_split"] else "否"
        lines.append(
            f"| {r['scale']} | {r['dimension']} | **{r['mean_1_to_5']} ± {r['std']}** | {r['confidence']} | {bipolar} | `{', '.join(r['supporting_beliefs'])}` |"
        )

    lines += ["", "## 二、施瓦茨价值观 10 分零和强制排序（消除天花板膨胀）"]
    if isinstance(budget_res, dict):
        for a in sorted(budget_res.get("allocations", []), key=lambda x: -float(x.get("points", 0))):
            lines.append(f"- **{a.get('dimension')}：{a.get('points')} / 10** — {a.get('rationale')}")
        if budget_res.get("dominant_tension"):
            lines += ["", f"> **核心价值张力**：{budget_res['dominant_tension']}"]

    lines += ["", "## 三、无退路强制二选一压测（禁止“既要又要”）"]
    if isinstance(dilemma_res, list):
        d_map = {d["dilemma_id"]: d for d in FORCED_DILEMMAS}
        for item in dilemma_res:
            did = item.get("dilemma_id", "")
            topic = d_map.get(did, {}).get("topic", did)
            status_tag = f"押注选项 **{item.get('forced_choice')}**" if item.get("identifiable") else "**不可识别 (UNIDENTIFIABLE)**"
            lines += [
                f"### {did}：{topic}",
                f"- **强制判定**：{status_tag}",
                f"- **权衡依据 / 冲突证据**：{item.get('core_tradeoff_reason')}",
                f"- **激活信念**：`{', '.join(item.get('activated_belief_ids', []))}`",
                "",
            ]

    lines += ["## 四、红队暗面与行为反差审计（基于原始消费漏斗硬数据）"]
    if isinstance(shadow_res, dict):
        for sh in shadow_res.get("shadow_hypotheses", []):
            lines += [
                f"### {sh.get('id', '')}：{sh.get('title', '')}",
                f"- **理想人设 vs. 实际行为反差**：{sh.get('ideal_vs_behavior_gap', '')}",
                f"- **硬数据依据**：{'; '.join(sh.get('hard_evidence', []))}",
                f"- **红队心理假设**：{sh.get('psychological_hypothesis', '')}",
                f"- **如何自查证伪**：{sh.get('how_to_falsify', '')}",
                "",
            ]
        if shadow_res.get("synthesis_tension"):
            lines += [f"> **双面张力总结**：{shadow_res['synthesis_tension']}", ""]

    lines += [
        "## 五、科学边界与不可识别声明（Non-identifiability Disclosure）",
        "以下维度在当前书影音数据中投影极弱，**严禁将中性分值当作真实人格定论**：",
    ]
    if low_evidence_dims:
        for d in low_evidence_dims:
            lines.append(f"- **{d}**：书影音消费与短评无法稳定观测日常社交能量或内在情绪焦虑基线。")
    else:
        lines.append("- （所有维度均有间接文本锚点，但仍须与现实高代价决策交叉核验。）")

    report_path = os.path.join(rep_dir, "final_psych_profile.md")
    with open(report_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")

    print(f"Final V2 psychometric & red-team report saved to: {report_path}")


if __name__ == "__main__":
    main()
