"""
backend/llm/schemas.py
~~~~~~~~~~~~~~~~~~~~~~
Pydantic v2 structured-output schemas for LLM responses.
"""
from __future__ import annotations

from typing import List, Literal, Optional
from pydantic import BaseModel, Field


class KeyLevelsSchema(BaseModel):
    entry_trigger: str = Field(default="N/A", description="Actionable entry trigger price or condition")
    stop_loss: str = Field(default="N/A", description="Hard stop-loss level")
    invalidation_level: str = Field(default="N/A", description="Price or event invalidating thesis")
    targets: List[str] = Field(default_factory=list, description="Profit target levels")
    support_levels: List[str] = Field(default_factory=list, description="Key intraday / daily support levels")
    resistance_levels: List[str] = Field(default_factory=list, description="Key intraday / daily resistance levels")
    vwap_context: str = Field(default="N/A", description="Price relation to VWAP and key moving averages")


class TradePlanSchema(BaseModel):
    """Unified Go/No-Go Trade Plan structured verdict."""

    ticker: str = Field(..., description="Uppercase ticker symbol")
    verdict: Literal["GO", "NO_GO", "WATCH"] = Field(
        default="WATCH", description="Actionable Go / No-Go / Watch decision"
    )
    setup_grade: Literal["A", "B", "C", "D", "F"] = Field(
        default="C", description="Overall setup quality grade A-F"
    )
    conviction_score: int = Field(
        default=50, ge=0, le=100, description="0-100 composite conviction score"
    )
    catalyst_tier: str = Field(
        default="Unknown", description="Catalyst classification (Tier 1, Tier 2, Tier 3, or No-News)"
    )
    catalyst_summary: str = Field(
        default="", description="Concise summary of primary news / 8-K catalyst"
    )
    dilution_pipe_risk_score: int = Field(
        default=5, ge=0, le=10, description="0-10 dilution / PIPE / shelf toxicity risk (10 = extreme)"
    )
    dilution_pipe_flags: List[str] = Field(
        default_factory=list, description="Specific S-3/424B5/ATM/PIPE/reverse-split risk flags"
    )
    key_levels: KeyLevelsSchema = Field(default_factory=KeyLevelsSchema)
    bull_case: List[str] = Field(default_factory=list, description="Top bullish catalysts / technical drivers")
    bear_invalidation: List[str] = Field(
        default_factory=list, description="Bear thesis, overhead supply, and invalidation triggers"
    )
    chart_vision_notes: str = Field(
        default="", description="Multimodal intraday chart & structure observations"
    )
    execution_plan: str = Field(
        default="", description="Concrete step-by-step execution & risk sizing plan"
    )
    summary_markdown: Optional[str] = Field(
        default=None, description="Optional full streamed markdown analysis"
    )


class TapeCoachCalloutSchema(BaseModel):
    """Structured callout for real-time AI Tape Coach."""

    callout: str = Field(..., description="1-2 sentence urgent spoken commentary")
    actionable_play: str = Field(..., description="Crisp 1-sentence entry/stop action")
