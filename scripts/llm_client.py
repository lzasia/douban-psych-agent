#!/usr/bin/env python3
"""
Unified LLM Client Wrapper:
- Supports Google Gemini API (`google-genai`) and OpenAI-compatible APIs (`openai`)
- Explicit `reasoning_effort` & Gemini thinking budget routing by tier ("fast" vs "reasoning")
- Content-addressed SHA-256 disk cache (zero duplicate billing on resume)
- Automatic exponential-backoff retries & robust JSON extraction
"""

import hashlib
import json
import os
import re
import time
from pathlib import Path
from typing import Any, Dict, Optional

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass


def _parse_simple_yaml(text: str) -> Dict[str, Any]:
    """Lightweight fallback YAML parser if PyYAML is not installed."""
    result: Dict[str, Any] = {}
    section = None
    for raw_line in text.splitlines():
        line = raw_line.split("#", 1)[0].rstrip()
        if not line.strip():
            continue
        if not line.startswith(" ") and line.endswith(":"):
            section = line[:-1].strip()
            result[section] = {}
        elif ":" in line and section is not None:
            k, v = line.strip().split(":", 1)
            k, v = k.strip(), v.strip()
            if v in ("null", "None", "~", ""):
                val: Any = None
            elif v.lower() == "true":
                val = True
            elif v.lower() == "false":
                val = False
            elif (v.startswith('"') and v.endswith('"')) or (v.startswith("'") and v.endswith("'")):
                val = v[1:-1]
            else:
                try:
                    val = int(v)
                except ValueError:
                    try:
                        val = float(v)
                    except ValueError:
                        val = v
            result[section][k] = val
    return result


def load_config(config_path: str = "config.yaml") -> Dict[str, Any]:
    with open(config_path, "r", encoding="utf-8") as f:
        text = f.read()
    try:
        import yaml
        return yaml.safe_load(text)
    except ImportError:
        return _parse_simple_yaml(text)


def extract_json_payload(text: str) -> Any:
    """Robustly extract JSON object or array from model output."""
    text = text.strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass

    m = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", text)
    if m:
        candidate = m.group(1).strip()
        try:
            return json.loads(candidate)
        except json.JSONDecodeError:
            pass

    for open_ch, close_ch in [("{", "}"), ("[", "]")]:
        start = text.find(open_ch)
        end = text.rfind(close_ch)
        if start != -1 and end != -1 and end > start:
            candidate = text[start : end + 1]
            try:
                return json.loads(candidate)
            except json.JSONDecodeError:
                pass

    raise ValueError(f"Failed to parse JSON from model output. Preview:\n{text[:400]}")


class UnifiedLLMClient:
    def __init__(self, config: Dict[str, Any]):
        self.cfg = config["llm"]
        self.provider = self.cfg.get("provider", "openai").lower()
        self.cache_dir = Path(self.cfg.get("cache_dir", "output/cache"))
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.max_retries = int(self.cfg.get("max_retries", 4))

        if self.provider == "gemini":
            from google import genai

            api_key = os.environ.get("GEMINI_API_KEY")
            if not api_key:
                raise RuntimeError("Missing GEMINI_API_KEY in environment / .env")
            self._client = genai.Client(api_key=api_key)
        elif self.provider == "openai":
            from openai import OpenAI

            api_key = os.environ.get("OPENAI_API_KEY")
            if not api_key:
                raise RuntimeError("Missing OPENAI_API_KEY in environment / .env")
            base_url = os.environ.get("OPENAI_BASE_URL") or self.cfg.get("openai_base_url")
            self._client = OpenAI(api_key=api_key, base_url=base_url)
        else:
            raise ValueError(f"Unsupported provider: {self.provider}")

    def _cache_key(self, model: str, prompt: str, temperature: float, expect_json: bool) -> Path:
        raw = f"{self.provider}|{model}|{temperature:.3f}|{expect_json}|{prompt}"
        digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
        return self.cache_dir / f"{digest}.json"

    def call(
        self,
        prompt: str,
        tier: str = "fast",
        temperature: Optional[float] = None,
        expect_json: bool = True,
        use_cache: bool = True,
        system_instruction: Optional[str] = None,
    ) -> Any:
        model = self.cfg["fast_model"] if tier == "fast" else self.cfg["reasoning_model"]
        if temperature is None:
            temperature = float(self.cfg.get("temperature_inference", 0.2))

        full_prompt_for_key = f"{system_instruction or ''}\n---\n{prompt}"
        cache_path = self._cache_key(model, full_prompt_for_key, temperature, expect_json)
        if use_cache and cache_path.exists():
            with open(cache_path, "r", encoding="utf-8") as f:
                cached = json.load(f)
            return cached["parsed"] if expect_json else cached["raw_text"]

        last_err = None
        for attempt in range(1, self.max_retries + 1):
            try:
                raw_text = self._dispatch(model, tier, prompt, temperature, expect_json, system_instruction)
                parsed = extract_json_payload(raw_text) if expect_json else None
                if use_cache:
                    with open(cache_path, "w", encoding="utf-8") as f:
                        json.dump(
                            {
                                "provider": self.provider,
                                "model": model,
                                "tier": tier,
                                "raw_text": raw_text,
                                "parsed": parsed,
                            },
                            f,
                            ensure_ascii=False,
                            indent=2,
                        )
                return parsed if expect_json else raw_text
            except Exception as exc:
                last_err = exc
                wait = min(2 ** attempt, 20)
                print(f"[LLM Retry {attempt}/{self.max_retries}] {type(exc).__name__}: {exc} -> sleeping {wait}s")
                time.sleep(wait)

        raise RuntimeError(f"LLM call failed after {self.max_retries} retries: {last_err}")

    def _dispatch(
        self,
        model: str,
        tier: str,
        prompt: str,
        temperature: float,
        expect_json: bool,
        system_instruction: Optional[str],
    ) -> str:
        if self.provider == "gemini":
            from google.genai import types

            cfg_kwargs: Dict[str, Any] = {"temperature": temperature}
            if expect_json:
                cfg_kwargs["response_mime_type"] = "application/json"
            if system_instruction:
                cfg_kwargs["system_instruction"] = system_instruction

            fast_budget = self.cfg.get("gemini_fast_thinking_budget")
            if tier == "fast" and fast_budget is not None:
                try:
                    cfg_kwargs["thinking_config"] = types.ThinkingConfig(thinking_budget=int(fast_budget))
                except Exception:
                    pass

            resp = self._client.models.generate_content(
                model=model,
                contents=prompt,
                config=types.GenerateContentConfig(**cfg_kwargs),
            )
            return resp.text or ""
        else:
            messages = []
            if system_instruction:
                messages.append({"role": "system", "content": system_instruction})
            messages.append({"role": "user", "content": prompt})

            kwargs: Dict[str, Any] = {
                "model": model,
                "messages": messages,
                "temperature": temperature,
            }
            effort = (
                self.cfg.get("fast_reasoning_effort")
                if tier == "fast"
                else self.cfg.get("reasoning_effort")
            )
            if effort:
                kwargs["reasoning_effort"] = effort

            try:
                resp = self._client.chat.completions.create(**kwargs)
            except Exception as exc:
                # Graceful fallback if a specific endpoint rejects reasoning_effort
                if "reasoning_effort" in kwargs and ("reasoning_effort" in str(exc) or "400" in str(exc)):
                    kwargs.pop("reasoning_effort", None)
                    resp = self._client.chat.completions.create(**kwargs)
                else:
                    raise
            return resp.choices[0].message.content or ""


def read_jsonl(path: str):
    items = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                items.append(json.loads(line))
    return items


def write_jsonl(path: str, items):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        for it in items:
            f.write(json.dumps(it, ensure_ascii=False) + "\n")


def read_prompt_part(prompt_path: str, part_marker: Optional[str] = None) -> str:
    with open(prompt_path, "r", encoding="utf-8") as f:
        text = f.read()
    if not part_marker:
        return text
    parts = text.split("\n---\n")
    for p in parts:
        if part_marker in p:
            return p.strip()
    raise ValueError(f"Part marker '{part_marker}' not found in {prompt_path}")
