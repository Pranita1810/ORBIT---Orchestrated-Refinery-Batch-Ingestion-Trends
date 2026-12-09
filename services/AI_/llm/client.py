"""Optional OpenAI-compatible LLM narrative enhancer with Default Template fallback."""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from dotenv import dotenv_values
import requests

ROOT_DIR = Path(__file__).resolve().parents[3]
CORE_ENV = ROOT_DIR / "core" / ".env"


def load_llm_defaults() -> tuple[str, str, str]:
    """Return (api_key, base_url, model) from core/.env or environment."""
    env = dotenv_values(CORE_ENV) if CORE_ENV.exists() else {}
    api_key = (os.getenv("LLM_API_KEY") or env.get("LLM_API_KEY") or "").strip()
    base_url = (os.getenv("LLM_BASE_URL") or env.get("LLM_BASE_URL") or "https://api.openai.com/v1").strip().rstrip("/")
    model = (os.getenv("LLM_MODEL") or env.get("LLM_MODEL") or "gpt-4o-mini").strip()
    return api_key, base_url, model


def enhance_with_llm(
    analysis: dict[str, Any],
    *,
    api_key: str | None = None,
    base_url: str | None = None,
    model: str | None = None,
    use_llm: bool = True,
) -> dict[str, Any]:
    """Enhance `analysis['ai_narrative']` with an LLM if an API key is provided.

    Always keeps or falls back cleanly to the deterministic Default Template when
    no API key is configured or if the remote API call fails.
    """
    default_narrative = dict(analysis["ai_narrative"])
    def_key, def_url, def_model = load_llm_defaults()

    key = (api_key if api_key is not None else def_key).strip()
    url = (base_url or def_url).strip().rstrip("/")
    mdl = (model or def_model).strip()

    if not use_llm or not key:
        default_narrative["mode"] = "Default Template (No API Key)"
        default_narrative["used_llm"] = False
        analysis["ai_narrative"] = default_narrative
        return analysis

    digest = {
        "dataset": analysis.get("dataset_name"),
        "target_kpi": analysis.get("target_col"),
        "overview": analysis["summary"].get("overview"),
        "summary_highlights": analysis["summary"].get("highlights"),
        "top_numeric_drivers": analysis["root_cause"].get("numeric_drivers", [])[:5],
        "top_segment_drivers": analysis["root_cause"].get("segment_drivers", [])[:5],
        "predictive_trend": {
            "time_column": analysis["predictive"].get("time_column"),
            "trend_label": analysis["predictive"].get("trend_label"),
            "r2": analysis["predictive"].get("r2"),
            "slope": analysis["predictive"].get("slope"),
            "growth_pct": analysis["predictive"].get("growth_pct"),
            "forecast": analysis["predictive"].get("forecast", []),
            "feature_importance": analysis["predictive"].get("feature_importance", [])[:5],
        },
    }

    prompt = (
        "You are an autonomous data analytics advisor. Using ONLY the metrics JSON below, return a valid JSON object "
        "with exact keys: executive_summary (string), root_cause_narrative (string), predictive_narrative (string), "
        "recommendations (array of 3 objects with keys priority [HIGH|MEDIUM|LOW], title, detail).\n\n"
        f"METRICS:\n{json.dumps(digest, default=str)}"
    )

    try:
        resp = requests.post(
            f"{url}/chat/completions",
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
            json={
                "model": mdl,
                "messages": [{"role": "user", "content": prompt}],
                "temperature": 0.2,
                "response_format": {"type": "json_object"},
            },
            timeout=25,
        )
        resp.raise_for_status()
        content = resp.json()["choices"][0]["message"]["content"]
        parsed = json.loads(content)

        recs = parsed.get("recommendations")
        if not isinstance(recs, list) or not recs:
            recs = default_narrative["recommendations"]

        analysis["ai_narrative"] = {
            "mode": f"AI Enhanced ({mdl})",
            "used_llm": True,
            "executive_summary": str(parsed.get("executive_summary") or default_narrative["executive_summary"]),
            "root_cause_narrative": str(parsed.get("root_cause_narrative") or default_narrative["root_cause_narrative"]),
            "predictive_narrative": str(parsed.get("predictive_narrative") or default_narrative["predictive_narrative"]),
            "recommendations": recs[:5],
        }
    except Exception as exc:
        err = str(exc).splitlines()[0] if str(exc) else "LLM request failed"
        default_narrative["mode"] = f"Default Template (LLM fallback: {err[:60]})"
        default_narrative["used_llm"] = False
        analysis["ai_narrative"] = default_narrative

    return analysis


def plan_dashboard_with_llm(
    schema_summary: list[dict[str, Any]],
    analysis: dict[str, Any],
    *,
    user_goal: str = "",
    api_key: str | None = None,
    base_url: str | None = None,
    model: str | None = None,
    use_llm: bool = True,
) -> dict[str, Any] | None:
    """Ask LLM which charts to use where, what to build, and how to present output.

    Returns parsed blueprint dict when LLM succeeds, or None to use deterministic planner.
    """
    def_key, def_url, def_model = load_llm_defaults()
    key = (api_key if api_key is not None else def_key).strip()
    if not use_llm or not key:
        return None

    url = (base_url or def_url).strip().rstrip("/")
    mdl = (model or def_model).strip()

    digest = {
        "dataset": analysis.get("dataset_name"),
        "target_kpi": analysis.get("target_col"),
        "user_goal": user_goal or "Executive overview, key drivers, trends, and anomalies",
        "columns": schema_summary,
        "top_numeric_drivers": (analysis.get("root_cause") or {}).get("numeric_drivers", [])[:5],
        "top_segment_drivers": (analysis.get("root_cause") or {}).get("segment_drivers", [])[:5],
        "trend": {
            "time_column": (analysis.get("predictive") or {}).get("time_column"),
            "trend_label": (analysis.get("predictive") or {}).get("trend_label"),
            "r2": (analysis.get("predictive") or {}).get("r2"),
        },
        "allowed_chart_types": ["line", "bar", "donut", "scatter", "histogram", "heatmap"],
    }

    prompt = (
        "You are an expert BI & Data Visualization AI. Given the dataset schema and statistics below, decide:\n"
        "1) Which chart types to use where and what columns to plot (4 to 6 charts).\n"
        "2) Why each chart fits that data.\n"
        "3) How to present the final dashboard output.\n"
        "Return ONLY valid JSON with keys:\n"
        "  strategy_summary (string),\n"
        "  output_recommendation (string),\n"
        "  charts (array of objects with keys: chart_type [one of line|bar|donut|scatter|histogram|heatmap], "
        "title, subtitle, x_col, y_col [nullable], agg [mean|sum|count], reason).\n"
        f"DATA:\n{json.dumps(digest, default=str)}"
    )

    try:
        resp = requests.post(
            f"{url}/chat/completions",
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
            json={
                "model": mdl,
                "messages": [{"role": "user", "content": prompt}],
                "temperature": 0.2,
                "response_format": {"type": "json_object"},
            },
            timeout=25,
        )
        resp.raise_for_status()
        parsed = json.loads(resp.json()["choices"][0]["message"]["content"])
        if not isinstance(parsed.get("charts"), list):
            return None
        parsed["_model"] = mdl
        return parsed
    except Exception:
        return None


def generate_action_summary_with_llm(
    analysis: dict[str, Any],
    *,
    api_key: str | None = None,
    base_url: str | None = None,
    model: str | None = None,
) -> dict[str, Any]:
    """Generate AI Action Summary, Business Logic, and Solutions.

    Strictly gated on an API key: if no key is provided, returns `available=False`
    so the UI/report marks Action Summary as unavailable until an API key is supplied.
    """
    def_key, def_url, def_model = load_llm_defaults()
    key = (def_key if api_key is None else api_key).strip()
    url = (base_url or def_url).strip().rstrip("/")
    mdl = (model or def_model).strip()

    if not key:
        result = {
            "available": False,
            "used_llm": False,
            "mode": "Unavailable (API Key Required)",
            "business_logic": "",
            "solutions": [],
            "actions": [],
            "message": "AI Action Summary is not available until an AI API key is provided.",
        }
        analysis["ai_action_summary"] = result
        return result

    digest = {
        "dataset": analysis.get("dataset_name"),
        "target_kpi": analysis.get("target_col"),
        "overview": (analysis.get("summary") or {}).get("overview"),
        "highlights": (analysis.get("summary") or {}).get("highlights"),
        "business_problems": analysis.get("business_problems") or (analysis.get("root_cause") or {}).get("business_problems", []),
        "numeric_drivers": (analysis.get("root_cause") or {}).get("numeric_drivers", [])[:6],
        "segment_drivers": (analysis.get("root_cause") or {}).get("segment_drivers", [])[:6],
        "predictive": {
            "trend_label": (analysis.get("predictive") or {}).get("trend_label"),
            "growth_pct": (analysis.get("predictive") or {}).get("growth_pct"),
            "r2": (analysis.get("predictive") or {}).get("r2"),
            "forecast": (analysis.get("predictive") or {}).get("forecast", []),
            "feature_importance": (analysis.get("predictive") or {}).get("feature_importance", [])[:5],
        },
    }

    prompt = (
        "You are a senior Business Strategy & Analytics AI. Based ONLY on the metrics and business problems JSON below, "
        "return valid JSON with exact keys:\n"
        "  executive_summary (string: crisp business overview),\n"
        "  business_logic (string: clear explanation of the business mechanics & KPI drivers),\n"
        "  diagnostic_narrative (string: business problem diagnosis),\n"
        "  predictive_narrative (string: forecast outlook),\n"
        "  solutions (array of 2-4 objects with keys: problem, solution, expected_impact),\n"
        "  actions (array of 3-4 objects with keys: priority [HIGH|MEDIUM|LOW], title, owner, detail).\n\n"
        f"METRICS:\n{json.dumps(digest, default=str)}"
    )

    try:
        resp = requests.post(
            f"{url}/chat/completions",
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
            json={
                "model": mdl,
                "messages": [{"role": "user", "content": prompt}],
                "temperature": 0.2,
                "response_format": {"type": "json_object"},
            },
            timeout=30,
        )
        resp.raise_for_status()
        parsed = json.loads(resp.json()["choices"][0]["message"]["content"])

        actions = parsed.get("actions")
        if not isinstance(actions, list):
            actions = []
        solutions = parsed.get("solutions")
        if not isinstance(solutions, list):
            solutions = []

        result = {
            "available": True,
            "used_llm": True,
            "mode": f"AI Generated ({mdl})",
            "business_logic": str(parsed.get("business_logic") or ""),
            "solutions": solutions[:5],
            "actions": actions[:5],
            "message": f"Generated with {mdl}",
        }
        analysis["ai_action_summary"] = result
        analysis["ai_narrative"] = {
            "mode": f"AI Enhanced ({mdl})",
            "used_llm": True,
            "executive_summary": str(parsed.get("executive_summary") or analysis["ai_narrative"]["executive_summary"]),
            "root_cause_narrative": str(parsed.get("diagnostic_narrative") or analysis["ai_narrative"]["root_cause_narrative"]),
            "predictive_narrative": str(parsed.get("predictive_narrative") or analysis["ai_narrative"]["predictive_narrative"]),
            "recommendations": actions[:5] or analysis["ai_narrative"]["recommendations"],
        }
        return result
    except Exception as exc:
        err = str(exc).splitlines()[0] if str(exc) else "LLM request failed"
        result = {
            "available": False,
            "used_llm": False,
            "mode": "Unavailable (API Error)",
            "business_logic": "",
            "solutions": [],
            "actions": [],
            "message": f"AI API request failed: {err[:90]}",
        }
        analysis["ai_action_summary"] = result
        return result
