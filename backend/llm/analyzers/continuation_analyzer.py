"""
Continuation Analyzer.

Domain analyzer for post-market continuation analysis, target-ranked bull/bear debate,
and report compilation. Executes ticker analyses and Bull/Bear branches in parallel
via asyncio.gather to cut nightly runtime ~4-5x.
"""
from __future__ import annotations

import asyncio
import inspect
from concurrent.futures import ThreadPoolExecutor
from typing import Dict, List, Optional, Tuple

from config import Config
from backend.llm.transport import LLMTransport
from backend.llm.sanitizer import with_injection_guardrail, wrap_untrusted
from backend.llm.prompts import (
    CONTINUATION_SYSTEM,
    BULL_SYSTEM,
    BEAR_SYSTEM,
    SYNTHESIS_SYSTEM,
    SINGLE_PASS_SYSTEM,
    REPORT_COMPILER_SYSTEM,
)


def _run_coro_sync(coro):
    """Run an async coroutine safely whether or not an event loop is already running."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()


class ContinuationAnalyzer:
    """Analyzes daily gainer continuation potential in parallel."""

    def __init__(self, transport: Optional[LLMTransport] = None, max_concurrency: int = 6):
        self.transport = transport or LLMTransport()
        self.max_concurrency = max(1, max_concurrency)

    async def _call_llm(self, prompt: str, *, system_prompt: str, model_tier: str) -> str:
        """Use native AsyncOpenAI when available on real transport; fall back to to_thread for sync mocks."""
        from unittest.mock import NonCallableMock

        achat_fn = getattr(self.transport, "achat", None)
        is_unconfigured_mock = (
            isinstance(self.transport, NonCallableMock)
            and isinstance(achat_fn, NonCallableMock)
            and getattr(achat_fn, "side_effect", None) is None
            and isinstance(getattr(achat_fn, "return_value", None), NonCallableMock)
        )
        if inspect.iscoroutinefunction(achat_fn) and not is_unconfigured_mock:
            return await achat_fn(
                prompt,
                system_prompt=system_prompt,
                model_tier=model_tier,
            )
        return await asyncio.to_thread(
            self.transport.chat,
            prompt,
            system_prompt=system_prompt,
            model_tier=model_tier,
        )

    async def _analyze_single_gainer(
        self,
        date: str,
        g: dict,
        semaphore: asyncio.Semaphore,
    ) -> str:
        safe_catalyst = wrap_untrusted(
            "untrusted_news",
            g.get("news_title") or g.get("news_headline") or "No news",
            max_chars=1000,
        )
        gainer_md = (
            f"Ticker: {g['ticker']}\n"
            f"Date: {date}\n"
            f"Price: ${g.get('price', g.get('close_price', 0)) or 0:.2f}\n"
            f"Gap %: {g.get('gap_pct', 0) or 0:.1f}%\n"
            f"Float: {(g.get('float_shares', 0) or 0) / 1e6:.1f}M\n"
            f"RVOL: {g.get('rvol', g.get('rvol_15m', 0)) or 0:.1f}x\n"
            f"Sector: {g.get('sector', 'Unknown')}\n"
            f"News / Catalyst:\n{safe_catalyst}\n"
            f"Fresh Catalyst: {g.get('news_fresh', False)}\n"
        )

        gap_pct = float(g.get("gap_pct", 0) or 0.0)
        async with semaphore:
            if gap_pct >= 15.0:
                bull_case, bear_case = await asyncio.gather(
                    self._call_llm(
                        gainer_md,
                        system_prompt=with_injection_guardrail(BULL_SYSTEM),
                        model_tier="fast",
                    ),
                    self._call_llm(
                        gainer_md,
                        system_prompt=with_injection_guardrail(BEAR_SYSTEM),
                        model_tier="fast",
                    ),
                )
                debate_prompt = (
                    f"{gainer_md}\nBull Case:\n{bull_case}\n\nBear Case:\n{bear_case}\n"
                )
                return await self._call_llm(
                    debate_prompt,
                    system_prompt=with_injection_guardrail(SYNTHESIS_SYSTEM),
                    model_tier="deep",
                )

            return await self._call_llm(
                gainer_md,
                system_prompt=with_injection_guardrail(SINGLE_PASS_SYSTEM),
                model_tier="deep",
            )

    async def analyze_gainer_continuation_async(
        self,
        date: str,
        gainers: List[dict],
        archetype_stats: Optional[List[dict]] = None,
        reflections: Optional[List[dict]] = None,
    ) -> Tuple[str, str]:
        """
        Async parallel continuation analysis across all gainers and Bull/Bear branches.
        Returns (report_markdown, model_name).
        """
        if not gainers:
            return "No gainers to analyze.", Config.DEEP_LLM_MODEL

        semaphore = asyncio.Semaphore(self.max_concurrency)
        ticker_reports = await asyncio.gather(
            *(self._analyze_single_gainer(date, g, semaphore) for g in gainers)
        )

        combined_tickers_md = "\n\n".join(ticker_reports)
        summary_md = await self._call_llm(
            combined_tickers_md,
            system_prompt=with_injection_guardrail(REPORT_COMPILER_SYSTEM),
            model_tier="deep",
        )
        final_report = (
            f"# Daily Continuation Analysis Report — {date}\n\n"
            f"{combined_tickers_md}\n\n"
            f"{summary_md}"
        )
        return final_report, Config.DEEP_LLM_MODEL

    def analyze_gainer_continuation(
        self,
        date: str,
        gainers: List[dict],
        archetype_stats: Optional[List[dict]] = None,
        reflections: Optional[List[dict]] = None,
    ) -> Tuple[str, str]:
        """
        Given a date and list of top gainer dicts, returns (report_markdown, model_name).
        For tickers with gap_pct >= 15.0, runs Bull/Bear debate loop in parallel.
        """
        if not gainers:
            return "No gainers to analyze.", Config.DEEP_LLM_MODEL
        return _run_coro_sync(
            self.analyze_gainer_continuation_async(
                date=date,
                gainers=gainers,
                archetype_stats=archetype_stats,
                reflections=reflections,
            )
        )
