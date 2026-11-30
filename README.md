# Douban Psych-Agent

<p align="center">
  <b>从你的豆瓣书影音记录，构建一个可验证、反冷读的认知数字孪生。</b><br/>
  <i>Inverse Theory of Mind · Computational Psychometrics · Red-Team Audit</i>
</p>

<p align="center">
  <a href="https://www.python.org/downloads/"><img src="https://img.shields.io/badge/python-3.10%2B-blue" alt="Python"/></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-green" alt="License"/></a>
  <a href="#-quick-start"><img src="https://img.shields.io/badge/provider--agnostic-Gemini%20%7C%20OpenAI%20%7C%20DeepSeek%20%7C%20Ollama-purple" alt="Provider agnostic"/></a>
  <img src="https://img.shields.io/badge/resumable-SHA--256%20cache-orange" alt="Resumable"/>
</p>

> **你喂给它的，是自己多年攒下的豆瓣书影音记录（几百到上万条皆可，含评分、短评、在读与想读）；它交给你的，是一份能拿去回测、敢承认打不过基线的认知档案。**

⭐ 如果这套「反冷读」思路对你有用，点个 Star 让更多人看到；也欢迎带着**能证伪它**的证据来提 Issue。

它不做"把书单丢进 Prompt 算个命"。它做的是：把你的评分轨迹切成时间窗 → 生成多条相互竞争的动机假设 → 沉淀成带 `[[wikilinks]]` 的信念卡片 → 在**严格物理防泄露的留出集**上盲测自己 → 再跑标准化心理量表与封死逃生门的两难压测。

---

## 它能给你什么

跑完一条管线，你会拿到四类产物（**全部本地运行，不上传任何第三方平台**；仅在分析时调用你自己配置的 LLM API，接本地 Ollama 时可实现 100% 离线不出本机）：

| 产物 | 是什么 | 为什么有用 |
| :--- | :--- | :--- |
| `output/belief_graph.json` + `belief_cards/*.md` | 15–25 张高密度**信念卡片**，每张含置信度、支撑/反例事件 ID、`prediction_rule` | 可导进 Obsidian 当第二大脑；每条判断都能回溯到具体是哪部作品触发的 |
| `output/belief_evolution_log.md` | 信念随时间窗口的**增删合并日志** | 看清"我是什么时候开始反感某一类的" |
| `output/backtest/evaluation_summary.md` | 留出集盲测的 MAE / r / 极端分 F1，**并与朴素基线正面对比** | 不吹准确率——打不过"直接抄大众分"会直接写在报告里 |
| `output/reports/final_psych_profile.md` | 标准化量表 + 10 分零和施瓦茨预算 + 6 道无退路二选一 + 基于行为漏斗硬数据的红队暗面审查 + **不可识别维度声明** | 知道哪些维度有数据支撑、哪些是瞎猜的 |

---

## 为什么不是"AI 冷读"？

直接让大模型读一份书单写性格分析，几乎必然滑向**巴纳姆效应**与四个科学陷阱：

1. **接触不等于认同（Exposure ≠ Endorsement）**：研究性阅读威权历史或暗黑题材，不代表立场认同。
2. **补标期幸存者偏差**：早期集中补标经典会拉高历史均分，制造"越来越挑剔"的伪趋势。
3. **社会期许天花板**：李克特 1–5 分 + RLHF 对齐重力，会把所有"好听"的维度全推到 4.5–5.0。
4. **理想人设 vs. 行为漏斗割裂**：短评展示的是零成本旁观的"理想裁判自我"；而海量"想读"囤积、长期搁置的"在读"、无短评 5★ 爽片，才暴露真实低摩擦本能。

本项目的工程重心就是系统性拆掉这四个陷阱：

- **四层证据金字塔 + 补标隔离**：自动剥离集中补标日与回顾期，把"想读"独立成雷达图层，把长期搁置"在读"识别为隐性弃读（`implicit_dnf`）。
- **多假设逆向推理 + 周期性反思**：按时间窗强制生成 3 个竞争动机假设，跨媒介强化、反例条件化。
- **物理防泄露时间留出盲测**：Python 严格接管锚点与残差加减，对比朴素基线，跑 LLM-as-a-Judge 与大错题归因。
- **反冷读五件套**：多轮乱序标准化量表（含反向计分校验）+ 施瓦茨 10 分零和强制预算 + 封死逃生门的 6 道无退路二选一 + 基于行为漏斗硬数据的**红队暗面审查** + 不可识别维度声明。

---

## 项目结构

```text
douban-psych-agent/
├── config.yaml                          # 模型分档、reasoning_effort 与管线参数配置
├── .env.example                         # API Key 与代理环境变量模板（切勿提交 .env）
├── requirements.txt                     # Python 依赖
├── data/README.md                       # 将自己的豆瓣 Excel 导出放到 data/raw/
├── prompts/                             # 6 套科学去偏与结构化 JSON Prompt 模板
│   ├── 01_baseline_estimator.md
│   ├── 02_inverse_tom_abduction.md
│   ├── 03_periodic_reflection.md
│   ├── 04_agent_blind_predict.md
│   ├── 05_judge_and_debugger.md
│   └── 06_psychometric_probing.md
└── scripts/                             # 端到端本地脚本（内置 SHA-256 断点续跑缓存）
    ├── llm_client.py
    ├── 00_prepare_data.py               # ETL 清洗、补标隔离与自动 80/20 时间切分
    ├── 01_enrich_residuals.py           # 估算大众 5 星基准分与主题特征，计算评分残差
    ├── 02_build_belief_graph.py         # 时间窗口多假设溯因 + 周期反思 + 导出 Obsidian 卡片
    ├── 03_run_holdout_backtest.py       # 平衡高低分 Episodic RAG + Python 强约束残差盲测
    ├── 04_evaluate_and_debug.py         # MAE / Pearson r / 极端分 F1 / Judge / 错题归因
    ├── 05_probe_and_report.py           # 标准化量表 + 10分零和预算 + 残酷二选一 + 红队暗面报告
    └── 06_analyze_wishlist.py           # 纯本地免费分析想读漏斗与学术/通俗转化率反差
```

---

## 快速开始

### 1. 导出你的豆瓣数据
使用浏览器插件（如 **豆瓣导出助手 Plus**）导出个人电影与读书 Excel 文件（包含 `全部` 工作表），放入 `data/raw/`（已在 `.gitignore` 中排除，防止隐私泄露）。

### 2. 安装依赖与配置 API
```bash
python -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt

cp .env.example .env
# 编辑 .env 填入 GEMINI_API_KEY 或 OPENAI_API_KEY
```
编辑 `config.yaml` 配置 `provider`、`fast_model` 与 `reasoning_model`：

- **省 Token 关键建议**：把 `fast_reasoning_effort` 设为 `"low"`（或 Gemini `gemini_fast_thinking_budget` 设为 `0`），`reflection_granularity` 保持 `"yearly"`。体力活（Step 1 / Step 2 粗提 / Step 3 盲测）走低思考挡位，只在周期反思、裁判调试与 Step 5 测绘开 `"high"`。
- **模型无关**：支持 Gemini、OpenAI、DeepSeek、OpenRouter 与本地 Ollama；改 `provider` 与 `openai_base_url` 即可。

### 3. 按顺序执行完整闭环
```bash
# Step 0: 清洗、去噪与自动 80/20 时间留出切分（纯本地，0 Token）
python scripts/00_prepare_data.py \
  --movies data/raw/douban_movies.xlsx \
  --books data/raw/douban_books.xlsx \
  --out data/clean \
  --split-date auto

# （可选）纯本地分析想读囤积漏斗与出版社转化率反差（0 Token）
python scripts/06_analyze_wishlist.py

# Step 1: 估算大众基准分并计算评分残差（加 --tier1-only-train 可省约 25% Token）
python scripts/01_enrich_residuals.py --tier1-only-train

# Step 2: 按时间窗口执行多假设逆向推理 + 周期性反思
# 产物：output/belief_graph.json、output/belief_evolution_log.md、output/belief_cards/*.md
python scripts/02_build_belief_graph.py

# Step 3: 留出集低成本试跑盲测（默认 40 条；--offset 可分批跑未曝光样本）
python scripts/03_run_holdout_backtest.py --limit 40

# Step 4: 自动阅卷（先加 --skip-llm 零成本看 MAE/r/F1，再跑完整 Judge + 错题归因）
python scripts/04_evaluate_and_debug.py --skip-llm
python scripts/04_evaluate_and_debug.py

# Step 5: 生成完整心理量表 + 10 分零和排序 + 残酷二选一 + 红队暗面报告
# 产物：output/reports/final_psych_profile.md
python scripts/05_probe_and_report.py
```

> 💡 **中途断了不亏**：`llm_client.py` 对每次调用按 `(provider, model, temperature, prompt)` 做 SHA-256 内容寻址缓存。Ctrl-C 之后重跑，已完成的请求直接命中本地缓存，**不重复扣费**。

---

## 科学边界与隐私提示

- **信息论天花板**：在仅输入标题/作者/大众分、不看正片正文的盲测条件下，"猜精确星级"存在硬上限（伪书、烂翻译、缺地图、演员演技差等均属不可观测噪声）。回测的核心价值在于检验智能体是否抓住了**评判维度与极端排斥红线**，而非强行刷星级 MAE。
- **不可识别维度**：书影音足迹对**外倾性（Extraversion）**、**日常焦虑基线（Neuroticism）**及高代价现实政治抉择投影极弱，本工具包强制在报告末尾输出不可识别声明，**不作临床心理诊断用途**。
- **隐私与数据流向**：管线**全部本地运行，不上传任何第三方平台**；仅在分析时把作品名、评分与短评按批发给你自己配置的 LLM API（Gemini / OpenAI / DeepSeek 等）。**接本地 Ollama 时可实现 100% 离线、数据不出本机。** `.gitignore` 已默认屏蔽 `.env`、`*.xlsx`、`data/raw/`、`data/clean/` 与 `output/`，请勿把个人原始导出或 API Key 提交到公开仓库。

---

## 想参与？

欢迎提 Issue 与 PR，尤其是这几类：

- 新增量表体系（HEXACO、REI、MFQ 长版等）与反向计分校验
- 更多反冷读机制（对照基线、多模型交叉验证、**多账号区分效度盲测 Discriminant Validity**）
- **真实豆瓣大众分抓取 / 导入适配器**（直接接入 `01_enrich_residuals.py --external-scores`，替代模型估算值）
- 其他数据源适配（Letterboxd、Goodreads、Steam、Spotify）
- 对回测方法的复现与质疑——**能证伪这个项目的证据，比夸奖更有价值**

---

## License

MIT License · Copyright (c) 2026 Douban Psych-Agent Contributors
