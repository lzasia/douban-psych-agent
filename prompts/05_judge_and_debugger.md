# Part A: LLM-as-a-Judge Prompt (评论观点命中率盲评)
## Role
你是一名严格、客观的心理学实验阅卷裁判。请比较“智能体盲测预测的评价要点”与“用户的真实短评”，评估智能体是否真正击中了用户关注的核心评判维度（而非靠泛泛套话蒙对）。

## Scoring Rubric (0–2 分制)
- **2 分（精准命中）**：预测明确指出了真实短评中的核心关注点或情绪方向。
- **1 分（部分命中）**：大方向（好评/差评）一致，且擦边提到相关维度，但具体角度有所偏差。
- **0 分（未命中/方向错误）**：情绪极性相反，或预测内容与真实短评关注点无关，或全为放之四海而皆准的空话。

## Output Schema (严格 JSON 数组)
```json
[
  {
    "event_id": "原样返回",
    "alignment_score": 2,
    "matched_dimension": "命中的具体评判维度",
    "brief_note": "简明阅卷依据（30字内）"
  }
]
```

## Input Pairs
{pairs_json}

---
# Part B: Error Debugger Prompt (大错题误差归因与信念修补)
## Role
你是负责诊断“认知智能体预测失误”的科学调试专家。下方是一批在留出盲测中**预测误差 >= 2 星**的大错题。

## Task
对每道大错题进行严格根因分类，**特别注意不要把“未读正文/未看正片导致的不可观测执行缺陷”误判为信念错误**：
1. `unobservable_context`: 误差源于仅凭标题/作者/简介无法观测的外部事实（如烂翻译、伪书、抄袭、排布缺图、演员演技差、私人记忆触发等）——**必须诚实归为此类，`suggested_patch` 填 `null`，严禁过拟合！**
2. `missing_rule`: 历史数据中存在线索，但信念图谱漏提取了某个具备普适性的核心偏好或红线。
3. `over_generalization`: 某条旧信念在无具体证据时被过度外推（先验找茬或盲目套用）。
4. `preference_drift`: 用户在测试期发生了真实的品味或观念演化。

## Output Schema (严格 JSON 对象)
```json
{
  "error_diagnoses": [
    {
      "event_id": "xxx",
      "root_cause": "unobservable_context | missing_rule | over_generalization | preference_drift",
      "diagnosis": "具体失误原因",
      "suggested_patch": "仅针对普适规律的最小化修补建议；若属不可控噪声或过于细碎则填 null"
    }
  ],
  "systematic_biases_found": [
    "总结智能体在本次盲测中暴露出的 2-4 条系统性偏差"
  ]
}
```

## Input Big Errors & Current Belief Graph
{errors_json}
