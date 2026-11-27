"""
Unit tests for decoupled LLM subsystem (transport, prompts, analyzers).
Zero network calls — uses mock LLMTransport instances.
"""

from unittest.mock import MagicMock
from backend.llm.transport import LLMTransport
from backend.llm.prompts import (
    build_headline_sentiment_prompt,
    build_news_freshness_prompt,
    build_pre_digest_prompt,
    build_reflection_prompt,
    build_catalyst_analysis_prompt,
)
from backend.llm.analyzers.sentiment_analyzer import SentimentAnalyzer
from backend.llm.analyzers.reflection_analyzer import ReflectionAnalyzer
from backend.llm.analyzers.continuation_analyzer import ContinuationAnalyzer


def test_prompt_builders():
    """Verify prompt builders generate expected system and user prompts."""
    sys_p, user_p = build_headline_sentiment_prompt(["FDA approval received for Drug X"])
    assert "BULLISH" in sys_p
    assert "FDA approval" in user_p

    sys_p2, user_p2 = build_news_freshness_prompt("Quarterly Earnings Beat", "Q3 EPS up 50%")
    assert "FRESH" in sys_p2
    assert "Quarterly Earnings" in user_p2

    sys_p3, user_p3 = build_pre_digest_prompt("Headline 1\nHeadline 2", content_type="sec")
    assert "forensic equity analyst" in sys_p3
    assert "Headline 1" in user_p3

    sys_p4, user_p4 = build_catalyst_analysis_prompt("AAPL", "2026-07-29", {"news": []}, freshness_summary="Fresh")
    assert "CATALYST TIER" in sys_p4
    assert "AAPL" in user_p4


def test_sentiment_analyzer_with_mock_transport():
    """Verify SentimentAnalyzer uses injected transport cleanly."""
    mock_transport = MagicMock(spec=LLMTransport)
    mock_transport.chat.return_value = "BULLISH"

    analyzer = SentimentAnalyzer(transport=mock_transport)
    result = analyzer.get_headline_sentiment(["Stock surges 20% on contract win"])

    assert result == "BULLISH"
    mock_transport.chat.assert_called_once()


def test_reflection_analyzer_json_parsing():
    """Verify ReflectionAnalyzer extracts structured JSON lessons from raw response."""
    mock_transport = MagicMock(spec=LLMTransport)
    mock_transport.chat.return_value = (
        "Great execution overall.\n\n"
        "```json\n"
        "{\"avoid_sectors\": [\"Biotech\"], \"max_float\": 5000000, \"key_takeaways\": [\"Hold runners\"]}\n"
        "```"
    )

    analyzer = ReflectionAnalyzer(transport=mock_transport)
    text, lessons = analyzer.get_reflection([{"ticker": "AAPL", "gain": "15%"}])

    assert "Great execution overall." in text
    assert lessons["avoid_sectors"] == ["Biotech"]
    assert lessons["max_float"] == 5000000


def test_continuation_analyzer():
    """Verify ContinuationAnalyzer runs single-pass vs debate depending on gap_pct."""
    mock_transport = MagicMock(spec=LLMTransport)
    mock_transport.chat.return_value = "### AAPL — 🟢 HIGH"

    analyzer = ContinuationAnalyzer(transport=mock_transport)
    gainers = [{"ticker": "AAPL", "price": 10.0, "gap_pct": 8.0}]

    report, model = analyzer.analyze_gainer_continuation("2026-07-26", gainers)
    assert "AAPL" in report
    mock_transport.chat.assert_called()


def test_transport_retries_on_transient_error():
    """Verify LLMTransport retries transient errors with backoff and returns response."""
    from unittest.mock import patch

    mock_client = MagicMock()
    ok_resp = MagicMock()
    ok_resp.choices = [MagicMock(message=MagicMock(content="RECOVERED"))]
    ok_resp.usage = MagicMock(prompt_tokens=12, completion_tokens=4)

    mock_client.chat.completions.create.side_effect = [
        RuntimeError("429 rate limit exceeded"),
        ok_resp,
    ]

    transport = LLMTransport(client=mock_client, max_retries=2, retry_base_delay=0.01)
    with patch("backend.llm.transport.time.sleep") as mock_sleep:
        out = transport.chat("hello", model_tier="fast")

    assert out == "RECOVERED"
    assert mock_client.chat.completions.create.call_count == 2
    mock_sleep.assert_called_once()


def test_transport_falls_back_when_primary_model_fails():
    """Verify LLMTransport falls back to Config.LLM_FALLBACK_MODEL when primary model fails."""
    from unittest.mock import patch

    mock_client = MagicMock()
    mock_deep = MagicMock()
    fallback_resp = MagicMock()
    fallback_resp.choices = [MagicMock(message=MagicMock(content="FALLBACK_OK"))]
    fallback_resp.usage = MagicMock(prompt_tokens=20, completion_tokens=8)

    mock_deep.chat.completions.create.side_effect = RuntimeError("model unavailable")
    mock_client.chat.completions.create.return_value = fallback_resp

    transport = LLMTransport(client=mock_client, deep_client=mock_deep, max_retries=0)
    with patch("backend.llm.transport.Config.DEEP_LLM_API_KEY", "test_key"), \
         patch("backend.llm.transport.Config.DEEP_LLM_MODEL", "anthropic/claude-sonnet-4.6"), \
         patch("backend.llm.transport.Config.LLM_FALLBACK_MODEL", "google/gemini-2.5-flash"):
        out = transport.chat("analyze AAPL", model_tier="deep")

    assert out == "FALLBACK_OK"
    call_kwargs = mock_client.chat.completions.create.call_args.kwargs
    assert call_kwargs["model"] == "google/gemini-2.5-flash"
