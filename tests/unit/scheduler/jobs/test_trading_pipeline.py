"""Unit tests for TradingPipelineJob."""

from __future__ import annotations

from unittest.mock import patch

from weather_forecast.scheduler.job import JobContext
from weather_forecast.scheduler.jobs.trading_pipeline import TradingPipelineJob


class TestTradingPipelineJob:
    """Tests for the trading pipeline job."""

    async def test_execute_calls_run_pipeline(self) -> None:
        job = TradingPipelineJob()
        with patch("weather_forecast.scheduler.jobs.trading_pipeline.run_pipeline") as mock_run:
            mock_run.return_value = []
            result = await job.execute(JobContext())
        mock_run.assert_called_once()
        assert result.success

    async def test_execute_returns_failure_on_exception(self) -> None:
        job = TradingPipelineJob()
        with patch("weather_forecast.scheduler.jobs.trading_pipeline.run_pipeline") as mock_run:
            mock_run.side_effect = RuntimeError("pipeline failed")
            result = await job.run(JobContext())
        assert not result.success
        assert "pipeline failed" in (result.error or "")

    async def test_execute_summarises_results(self) -> None:
        from weather_forecast.pipeline import PipelineResult

        job = TradingPipelineJob()
        results = [
            PipelineResult(
                city="London",
                run_id="r1",
                success=True,
                signals_found=2,
                trades_placed=1,
            ),
            PipelineResult(
                city="Tokyo",
                run_id="r1",
                success=True,
                signals_found=1,
                trades_placed=1,
            ),
        ]
        with patch("weather_forecast.scheduler.jobs.trading_pipeline.run_pipeline") as mock_run:
            mock_run.return_value = results
            result = await job.execute(JobContext())
        assert result.success
        assert result.data == {"cities": 2, "signals": 3, "trades": 2}
