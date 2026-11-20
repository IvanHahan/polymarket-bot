# Graph Report - polymarket-bot  (2026-11-20)

## Corpus Check
- 214 files · ~205,068 words
- Verdict: corpus is large enough that graph structure adds value.
- Unclassified: 6 file(s) not represented in the graph (top: (none) 4, .example 1, .lock 1)

## Summary
- 5647 nodes · 13335 edges · 226 communities (137 shown, 89 thin omitted)
- Extraction: 85% EXTRACTED · 15% INFERRED · 0% AMBIGUOUS · INFERRED: 2029 edges (avg confidence: 0.89)
- Token cost: 0 input · 0 output

## Graph Freshness
- Built from commit: `a0e4bb6f`
- Run `git rev-parse HEAD` and compare to check if the graph is stale.
- Run `graphify update .` after code changes (no API cost).

## Community Hubs (Navigation)
- trading_service.py
- backtest.py
- Service
- Statistics
- date
- station_registry.py
- Pnl Cache
- WeatherStrategyConfig
- Open Meteo
- weather_strategy.py
- EventBus
- Bias Recalculation
- Health
- Position
- Scheduler
- Scheduler Handlers
- Redis Events
- Formatting
- Job
- Formatting
- Cache
- lookup_icao
- EventBusService
- Config
- Gamma
- Position Monitor Ws
- Queries
- Async Backends
- Price Monitor Service
- typing
- _patched_db
- Position Resolver
- Weather Strategy
- pytest
- Position
- Position Lock
- Tracker
- Callbacks
- Tracker
- Docker Compose
- Events
- Adr 014 Global Opportunity Discovery
- Gamma
- _parse_temperature
- ._apply_tick
- Price Monitor Service
- .test_streak_resets_when_market_reappears
- Service Abc
- Design
- City Discovery
- test_bot.py
- Queries
- main.py
- Gamma
- Redis Service
- Todo
- Trading Service
- Keyboards
- Trading Service
- historical_markets.py
- Adr 009 Position Resolution
- Async Translation
- Position Resolver
- Services Handlers
- Plan
- Telegram Notifier
- CityRegistry
- Auth
- Trading Service
- Bot
- Open Meteo
- Scope
- Events
- TestComputeEnsemble
- EnsembleForecast
- Gamma
- Gamma
- Price Monitor Service
- TestMarketList
- test_service.py
- ServiceRegistry
- Trading Service
- Scheduler
- .fetch_station_data_async
- weather_forecast/fetcher/__init__.py
- _noop
- Tracker
- compute_emission_cap
- Probabilities
- Resolution
- Redeemer
- Telegram Notifier
- Price Monitor Service
- Default
- sqlite_backend.py
- Fees
- Fees
- Gamma
- Formatting
- Sqlite Async Backend
- PositionsCallback
- test_trading_service.py
- PositionEnricher
- Config
- Probabilities
- sqlite_async_backend.py
- Main
- historical_backtest.py
- Redeemer
- Resolution
- AsyncSqliteConnection
- Price Monitor Service
- ._execute
- OperatorService
- Events
- formatting.py
- .from_db_rows
- _hourly_to_daily_extreme
- PositionCrud
- Noaa
- Keyboards
- Events
- OpenMeteoClientConfig
- os
- test_events.py
- Queries Async
- Noaa
- Redeemer
- Weather Strategy
- TestEmit
- keyboards.py
- _parse_observation_datetime
- Default
- CloseReason
- Schema
- ._schedule_job
- Pricing
- Start
- Registry
- Default
- Default
- redeemer.py
- Bias
- parse_city_from_title
- Registry
- _render_listeners
- Async Backends
- Events
- TestWritePathsCommit
- TestMessageHandlingNewProtocol
- CityDiscoveryConfig
- _execute_async
- Bootstrap Discovery
- .test_invalid_market_emits_resolution_unknown
- Default
- Cli
- Trading Service
- Open Meteo
- PositionResolverState
- Resolution
- _build_subscribe_msg
- Add Endpoint
- Add Integration Client
- Write Test
- Skill
- ._handle_open_locked
- Pricing
- Pricing
- Job
- Redeemer
- Async Backends
- on_list_positions
- Docker Build
- Review Changes
- Review
- Pricing
- Pricing
- Pricing
- Bot
- Cities Crud
- Events
- Add Test
- Commit
- Docker Debug
- Explain Stage
- Handoff
- Skill
- Bias
- Market
- City Discovery
- Bump Version
- Check Openapi Sync
- Coverage
- Test
- Test File
- Default
- Default
- PositionResolverService
- City Discovery
- Deploy
- Position Monitor
- Open Meteo
- ._mark_running
- Pyproject

## God Nodes (most connected - your core abstractions)
1. `OpenMeteoClient` - 120 edges
2. `GammaClient` - 112 edges
3. `PositionCrud` - 100 edges
4. `tracker.md` - 87 edges
5. `PositionResolverService` - 84 edges
6. `EventBus` - 79 edges
7. `WeatherStrategy` - 79 edges
8. `TradingService` - 79 edges
9. `ServiceRegistry` - 73 edges
10. `ClobClientWrapper` - 73 edges

## Surprising Connections (you probably didn't know these)
- `_list_open_positions()` --calls--> `PositionLeg`  [INFERRED]
  tests/unit/operator_bot/test_bot.py → src/weather_forecast/models/position.py
- `_fetch_historical_station_actuals()` --calls--> `get_city_registry()`  [INFERRED]
  scripts/backtest.py → src/weather_forecast/city_registry.py
- `_fetch_historical_station_actuals()` --calls--> `NoaaClient`  [INFERRED]
  scripts/backtest.py → src/weather_forecast/fetcher/noaa.py
- `_build_historical_ensemble()` --calls--> `get_city_registry()`  [INFERRED]
  scripts/backtest.py → src/weather_forecast/city_registry.py
- `_build_historical_ensemble()` --calls--> `Forecast`  [INFERRED]
  scripts/backtest.py → src/weather_forecast/models/forecast.py

## Import Cycles
- None detected.

## Communities (226 total, 89 thin omitted)

### Community 0 - "trading_service.py"
Cohesion: 0.06
Nodes (7): reset_bus(), main(), compute_taker_fee(), EventType, get_bus(), Listener, PostgresService

### Community 1 - "backtest.py"
Cohesion: 0.04
Nodes (20): BacktestResult, BacktestTrade, _build_historical_ensemble(), _export_json_report(), _fetch_historical_station_actuals(), main(), _parameter_sweep(), _print_results() (+12 more)

### Community 3 - "Statistics"
Cohesion: 0.06
Nodes (9): build_auth_middleware(), build_dispatcher(), ConfirmFSM, build_positions_router(), cmd_positions(), build_scheduler_router(), build_services_router(), build_start_router() (+1 more)

### Community 4 - "date"
Cohesion: 0.13
Nodes (4): _fetch_noaa_sync(), sample_noaa_records(), TestFetchNoaaSync, TestFetchStationData

### Community 6 - "Pnl Cache"
Cohesion: 0.09
Nodes (7): _key(), PnlCache, fake_redis(), TestClear, TestFailureModes, TestReadMany, TestWriteRead

### Community 7 - "WeatherStrategyConfig"
Cohesion: 0.07
Nodes (17): Market, MarketList, WeatherStrategyConfig, _default_strategy_config(), _london_only_registry(), _london_record(), mock_ensemble(), mock_market() (+9 more)

### Community 8 - "Open Meteo"
Cohesion: 0.06
Nodes (13): _http_get_with_retry(), OpenMeteoClient, OpenMeteoError, OpenMeteoHTTPError, OpenMeteoRetryExhaustedError, TestErrorHandling, TestFetchEnsemble, TestFetchHistoricalEnsemble (+5 more)

### Community 9 - "weather_strategy.py"
Cohesion: 0.02
Nodes (50): apply_bias(), BiasFactor, compute_bias(), compute_bias_for_ensemble(), count_bias_factors(), delete_bias_factor(), load_bias_factor(), load_bias_factors_for_city() (+42 more)

### Community 10 - "EventBus"
Cohesion: 0.09
Nodes (5): EventBus, TestClear, TestConstruction, TestExceptionIsolation, TestPublishAndAclose

### Community 11 - "Bias Recalculation"
Cohesion: 0.07
Nodes (16): NoaaClient, BiasRecalculationJob, BiasRecalculationJobConfig, TestNoaaClientConstruction, _london_record(), _make_job(), _registry_with(), _station() (+8 more)

### Community 12 - "Health"
Cohesion: 0.03
Nodes (21): main(), check_clob_api(), check_database(), check_open_meteo(), check_wallet_key(), CheckResult, _compute_overall_status(), _elapsed_ms() (+13 more)

### Community 13 - "Position"
Cohesion: 0.06
Nodes (6): Position, PositionLeg, _fmt_pnl(), format_positions(), TestFormatPositions, TestIsLegProfitable

### Community 14 - "Scheduler"
Cohesion: 0.09
Nodes (9): GlobalScheduler, SchedulerConfig, start_scheduler(), DummyJob, TestGlobalSchedulerBasics, TestGlobalSchedulerNextRun, TestGlobalSchedulerPauseResume, TestGlobalSchedulerRunNow (+1 more)

### Community 15 - "Scheduler Handlers"
Cohesion: 0.07
Nodes (18): SchedulerJobCallback, on_pause_job(), on_resume_job(), on_run_job_now(), on_scheduler_view(), on_status_main(), on_status_menu(), _render_scheduler() (+10 more)

### Community 16 - "Redis Events"
Cohesion: 0.05
Nodes (15): EventEnvelope, RedisEventBus, _slugify(), _stream_key(), bus(), _envelope_json(), fake_redis(), _settle() (+7 more)

### Community 17 - "Formatting"
Cohesion: 0.11
Nodes (12): format_close_result(), format_close_results(), CloseResult, CloseResults, mock_service(), _close_all_positions(), _close_position_manual(), _close_profitable_positions() (+4 more)

### Community 18 - "Job"
Cohesion: 0.11
Nodes (7): JobContext, JobResult, Schedule, ConcreteJob, TestJobRun, __init__(), TestJobStatus

### Community 19 - "Formatting"
Cohesion: 0.05
Nodes (16): _fmt_money_abs(), format_statistics(), on_statistics_view(), _safe_edit(), StatisticsView, _compute_statistics(), _stats(), TestFormatStatistics (+8 more)

### Community 20 - "Cache"
Cohesion: 0.08
Nodes (6): ForecastCache, TestClear, TestGetSet, TestLen, TestThreadSafety, TestTTL

### Community 21 - "lookup_icao"
Cohesion: 0.06
Nodes (9): extract_settlement(), parse_resolution_source(), parse_station_name(), known_icaos(), lookup_icao(), TestExtractSettlement, TestParseResolutionSource, TestParseStationName (+1 more)

### Community 22 - "EventBusService"
Cohesion: 0.14
Nodes (3): EventBusService, TestConstruction, TestStartStop

### Community 23 - "Config"
Cohesion: 0.05
Nodes (9): _load_yaml(), Settings, _YamlConfigSource, _clear_caches(), temp_yaml(), TestDefaultYamlIntegration, TestLoadYaml, TestSettings (+1 more)

### Community 24 - "Gamma"
Cohesion: 0.05
Nodes (3): parse_question(), ParsedQuestion, TestParseQuestion

### Community 25 - "Position Monitor Ws"
Cohesion: 0.08
Nodes (18): db_file(), _insert_position(), MockWSServer, patch_clob_url(), _reset_bus(), test_book_event_updates_leg_to_midpoint(), test_event_for_unknown_token_is_ignored(), test_initial_subscribe_batches_multiple_tokens() (+10 more)

### Community 26 - "Queries"
Cohesion: 0.05
Nodes (28): _get_cached_registry(), get_city_registry(), load_city_registry(), load_city_registry_from_db(), refresh_city_registry(), reset_city_registry(), CityRow, count_cities() (+20 more)

### Community 27 - "Async Backends"
Cohesion: 0.05
Nodes (7): connect(), connect(), _ensure_schema(), ensure_schema_sql(), _maybe_rebuild_bias_factors(), _translate_sqlite_to_postgres(), TestPostgresAsyncBackend

### Community 28 - "Price Monitor Service"
Cohesion: 0.10
Nodes (11): _leg_gross_pnl(), _position_estimated_net_pnl(), _should_stop_loss(), _should_take_profit(), _leg(), _position(), TestLegGrossPnlDirectionAgnostic, TestLoadAndRebuild (+3 more)

### Community 29 - "typing"
Cohesion: 0.04
Nodes (24): _export_csv(), _export_json(), _get_metrics(), main(), MetricsSummary, _print_table(), _query_scalar(), _build_daily_summary() (+16 more)

### Community 30 - "_patched_db"
Cohesion: 0.13
Nodes (7): _fake_gamma(), _leg(), _patched_db(), _position(), TestPollBehaviour, TestRefresh, TestStartStop

### Community 31 - "Position Resolver"
Cohesion: 0.11
Nodes (5): ResolverConfig, _FakeGamma, _resolution(), TestCheckPosition, TestRedeemFlow

### Community 32 - "Weather Strategy"
Cohesion: 0.11
Nodes (4): EnsembleResult, WeatherStrategy, TestFitNormal, TestEvaluateMarket

### Community 33 - "pytest"
Cohesion: 0.03
Nodes (41): TradeSignal, ClobClientConfig, ClobClientWrapper, OrderValidationError, WalletNotConfiguredError, dry_run_no_key_config(), live_config(), live_no_key_config() (+33 more)

### Community 34 - "Position"
Cohesion: 0.08
Nodes (10): _leg(), _pos(), TestCloseReason, TestPositionLegGrossPnl, TestPositionResolutionOutcomeInvalid, TestPositionResolutionOutcomeLost, TestPositionResolutionOutcomeMixed, TestPositionResolutionOutcomeNone (+2 more)

### Community 35 - "Position Lock"
Cohesion: 0.06
Nodes (14): acquire(), _key(), LockError, _new_token(), PositionLock, try_acquire(), _try_set_lock(), fake_redis() (+6 more)

### Community 36 - "Tracker"
Cohesion: 0.11
Nodes (43): Addendum 2026-07-02 — realized image size (T-031), Addendum 2026-07-06 — migrations/ directory retired (T-060a), ADR-005: PostgreSQL via Docker Compose for Production Deployment, SQLite Retained for Tests, ADR-005 Alternatives Considered, ADR-005 Consequences, ADR-005 Context, ADR-005 Decision, Database URL backend dispatch (+35 more)

### Community 37 - "Callbacks"
Cohesion: 0.11
Nodes (6): StatisticsCallback, StatusCallback, statistics_keyboard(), TestStatisticsCallback, TestStatusCallback, TestStatisticsKeyboard

### Community 38 - "Tracker"
Cohesion: 0.09
Nodes (40): Acceptance criteria — results, Active Tasks, Backlog (Not Started), Blocked Tasks, Completed Tasks, Documentation & Polish, Monitoring & Operations, Phase 2: Data Stack (+32 more)

### Community 39 - "Docker Compose"
Cohesion: 0.05
Nodes (40): build, depends_on, env_file, environment, image, restart, context, dockerfile (+32 more)

### Community 41 - "Adr 014 Global Opportunity Discovery"
Cohesion: 0.11
Nodes (40): ADR-014: Global opportunity discovery with settlement-gated city registry, ADR-014 Alternatives considered, ADR-014 Consequences, ADR-014 Context, ADR-014 Decision, Forces and constraints, Forecast cache within a run, Global opportunity ranker (+32 more)

### Community 42 - "Gamma"
Cohesion: 0.07
Nodes (5): GammaClient, TestGammaWeatherEvents, TestGammaClientAsync, TestGammaClientConfig, TestMarketsInheritEventCity

### Community 43 - "_parse_temperature"
Cohesion: 0.14
Nodes (3): _parse_isd_temperature(), _parse_temperature(), TestParseTemperature

### Community 44 - "._apply_tick"
Cohesion: 0.10
Nodes (3): ExitSignal, _raw_ticks_by_asset(), TestPersistLegPriceWritesRedis

### Community 45 - "Price Monitor Service"
Cohesion: 0.13
Nodes (9): PositionMonitorService, PriceMonitorConfig, test_load_and_rebuild_triggers_reconnect(), _patched_db(), __enter__(), fake_get_async_connection(), TestMessageHandling, TestServiceLifecycle (+1 more)

### Community 47 - "Service Abc"
Cohesion: 0.07
Nodes (7): FailingService, NoOpService, ReturnsEarlyService, TestServiceConstructor, TestServicePauseResume, TestServiceSnapshot, TestServiceStartStop

### Community 48 - "Design"
Cohesion: 0.05
Nodes (39): Alerting, Architecture Overview, Authentication & Authorization, Caching Strategy, Changelog, Coding Standards, Comments & Documentation, Core Principles (+31 more)

### Community 50 - "City Discovery"
Cohesion: 0.08
Nodes (13): main(), _CityCandidate, CityDiscoveryJob, _DiscoveryState, SkipReason, WeatherEvent, WeatherEventList, test_london_event_settlement_is_eglc() (+5 more)

### Community 51 - "test_bot.py"
Cohesion: 0.05
Nodes (21): ConfirmCallback, build_close_router(), on_close_all_request(), on_close_position(), on_close_profitable_request(), on_confirm_no(), on_confirm_yes(), dispatcher() (+13 more)

### Community 52 - "Queries"
Cohesion: 0.09
Nodes (16): conn(), _insert_position_with_leg(), patch_get_connection(), sample_run_id(), test_close_position_leg(), test_execute_helper_uses_qmark_for_sqlite(), test_get_open_position_for_market(), test_get_open_position_for_market_empty() (+8 more)

### Community 53 - "main.py"
Cohesion: 0.06
Nodes (8): amain(), _build_services(), configure_loguru(), main(), OperatorBot, OperatorBotConfig, OperatorBotService, TestOperatorBotServiceContract

### Community 55 - "Redis Service"
Cohesion: 0.10
Nodes (6): build_redis(), close_redis(), _redact(), RedisService, TestConstruction, TestStartStop

### Community 56 - "Todo"
Cohesion: 0.07
Nodes (30): Conventions, Docs, Jira, Stack and commands, Appendix A: Useful References, Active Task(s), Artifacts Touched, Decisions Made (+22 more)

### Community 57 - "Trading Service"
Cohesion: 0.12
Nodes (3): TradingService, TestHandlers, TestPositionClosedEmission

### Community 58 - "Keyboards"
Cohesion: 0.12
Nodes (3): positions_keyboard(), _make_view(), TestPositionsKeyboard

### Community 59 - "Trading Service"
Cohesion: 0.13
Nodes (5): OrderResult, CloseRequest, _seed_position(), TestCloseDiagnosticsLogging, TestCloseRequest

### Community 60 - "historical_markets.py"
Cohesion: 0.07
Nodes (14): ArchivedRun, get_archived_temperatures(), get_event(), get_recent_trades(), HistoricalEvent, HistoricalMarket, HourlyTemperature, TradePage (+6 more)

### Community 61 - "Adr 009 Position Resolution"
Cohesion: 0.09
Nodes (30): ADR-009: Position resolution architecture, ADR-009 Alternatives considered, ADR-009 Context, ADR-009 Decision, Direct on-chain redemption, Gamma resolution polling, Idempotent position resolution, Implementation (+22 more)

### Community 62 - "Async Translation"
Cohesion: 0.09
Nodes (3): translate_sql(), test_translate_sql_table(), TestTranslateSql

### Community 63 - "Position Resolver"
Cohesion: 0.08
Nodes (9): _FakeConn, _FakeCursor, __enter__(), fake_get_async_connection(), _patched_db_raising(), __enter__(), raising(), _reset_bus_each_test() (+1 more)

### Community 64 - "Services Handlers"
Cohesion: 0.13
Nodes (8): on_services_view(), _render_services(), ServiceSnapshot, _make_callback(), _make_message(), _make_registry(), _snapshot(), TestServicesView

### Community 65 - "Plan"
Cohesion: 0.07
Nodes (28): API Architecture, Background: Who Are the Traders?, Backtesting (Week 3–4), Calibration — NOAA Station vs Model Grid, Estimated Timeline, Finding Weather Markets (Gamma API), Gopfan2-Style Micro-Bet Rules (Simplified), How Polymarket Weather Markets Work (+20 more)

### Community 66 - "Telegram Notifier"
Cohesion: 0.14
Nodes (9): _extract_id(), _format_opened(), TelegramNotifier, _make_bot(), _start_and_wait(), TestOnRedeemFailed, TestOnResolutionUnknown, TestOnResolved (+1 more)

### Community 67 - "CityRegistry"
Cohesion: 0.09
Nodes (9): CityRecord, CityRegistry, StationRecord, build_city_discovery_job(), CityDiscoveryJobConfig, _record(), TestCityRecord, TestCityRegistry (+1 more)

### Community 68 - "Auth"
Cohesion: 0.12
Nodes (4): AuthMiddleware, _make_event(), _noop_handler(), TestAuthMiddleware

### Community 69 - "Trading Service"
Cohesion: 0.14
Nodes (7): OpenLeg, OpenRequest, PositionOpenedEvent, TestOpenLeg, TestOpenRequest, TestPositionOpenedEmission, TestRedeliveryIdempotency

### Community 71 - "Open Meteo"
Cohesion: 0.11
Nodes (6): pytest_configure(), skip_if_unreachable(), test_fetch_station_data_heathrow(), test_fetch_ensemble_returns_multiple_models(), test_fetch_single_model_returns_valid_forecast(), test_temperatures_are_within_sane_bounds()

### Community 72 - "Scope"
Cohesion: 0.13
Nodes (26): ADR-006: Telegram Operator Interface via aiogram (Separate Compose Service), ADR-006 Consequences, ADR-006 Context, ADR-006 Decision, Alternatives, ADR-007 Alternatives Considered, ADR-007 Consequences, ADR-006: Telegram Operator Interface via aiogram (Separate Compose Service) (+18 more)

### Community 74 - "TestComputeEnsemble"
Cohesion: 0.11
Nodes (3): _ensemble(), _forecast(), TestComputeEnsemble

### Community 75 - "EnsembleForecast"
Cohesion: 0.03
Nodes (21): detect_edge(), detect_edges_for_buckets(), SignalDirection, compute_ensemble(), fit_normal(), map_to_buckets(), EnsembleForecast, compute_opportunity_score() (+13 more)

### Community 76 - "Gamma"
Cohesion: 0.06
Nodes (8): test_fetch_weather_markets_returns_at_least_one_market(), test_markets_have_required_fields(), gamma_client(), sample_market_json(), sample_market_list_json(), TestGammaClientCache, TestGammaClientFetch, TestGammaClientRateLimit

### Community 80 - "test_service.py"
Cohesion: 0.05
Nodes (14): _CommitTrackingConn, db_conn(), _FakeCursor, _make_patched_get_async_connection(), mock_clob(), _seed_closed_position(), _seed_open_position(), settings() (+6 more)

### Community 81 - "ServiceRegistry"
Cohesion: 0.06
Nodes (7): ServiceRegistry, FlakyStartService, TestRegistryGetStatus, TestRegistryPerService, TestRegistryRegistration, TestRegistryStartAll, WorkerService

### Community 83 - "Scheduler"
Cohesion: 0.14
Nodes (5): get_global_scheduler(), reset_global_scheduler(), set_global_scheduler(), TestGlobalSchedulerSingleton, TestStartScheduler

### Community 84 - ".fetch_station_data_async"
Cohesion: 0.16
Nodes (6): _cache_key(), TestFetchStationDataAsync, TestResolveCalibrationWindow, fake_fetch(), fake_fetch(), empty_fetch()

### Community 85 - "weather_forecast/fetcher/__init__.py"
Cohesion: 0.13
Nodes (7): _extract_records(), _fetch_noaa_async(), NOAAError, NOAAParseError, NOAARequestError, _parse_status_error(), TestFetchNoaaAsync

### Community 86 - "_noop"
Cohesion: 0.16
Nodes (3): _noop(), TestListeners, TestOnOff

### Community 87 - "Tracker"
Cohesion: 0.24
Nodes (25): ADR-007: Operator Bot Runs In-Process with the Scheduler, ADR-007 Context, ADR-007 Decision, In-process Telegram operator bot, ADR-008: Service Abstraction for Long-Lived Processes, ADR-008 Alternatives Considered, ADR-008 Consequences, ADR-008 Context (+17 more)

### Community 92 - "Telegram Notifier"
Cohesion: 0.07
Nodes (7): _fmt_money(), _format_close_reason(), _format_closed(), _format_redeem_failed(), _format_resolution_unknown(), _format_resolved(), TestFormatters

### Community 94 - "Price Monitor Service"
Cohesion: 0.12
Nodes (6): _CommitTrackingConn, _FakeConn, _FakeCursor, _patched_db_raising(), __enter__(), raising()

### Community 95 - "Default"
Cohesion: 0.09
Nodes (22): weather_strategy, allowed_sides, city_denylist, ensemble_max_std, ensemble_min_std, exact_no_fade_top_k, fixed_position_ratio, forecast_days (+14 more)

### Community 96 - "sqlite_backend.py"
Cohesion: 0.27
Nodes (4): connect(), _ensure_schema(), _maybe_rebuild_bias_factors(), _set_permissions()

### Community 98 - "Fees"
Cohesion: 0.14
Nodes (3): FeesConfig, resolve_fee_rate(), TestResolveFeeRate

### Community 100 - "Formatting"
Cohesion: 0.20
Nodes (3): format_services(), _service(), TestFormatServices

### Community 103 - "test_trading_service.py"
Cohesion: 0.24
Nodes (6): db_path(), mock_clob(), _patch_db(), _fake_db_connection(), _reset_bus(), service()

### Community 104 - "PositionEnricher"
Cohesion: 0.13
Nodes (6): PositionEnricher, fake_redis(), _make_position(), TestEnricherSilentOnRedisError, TestEnrichMany, TestEnrichSingle

### Community 105 - "Config"
Cohesion: 0.17
Nodes (3): JobScheduleConfig, TestConstruction, TestJobScheduleConfig

### Community 106 - "Probabilities"
Cohesion: 0.10
Nodes (5): FrozenDistribution, probability_for_bucket(), _top_degrees(), TestProbabilityForBucket, TestTopDegrees

### Community 107 - "sqlite_async_backend.py"
Cohesion: 0.24
Nodes (4): _connect_by_url(), get_async_connection(), connect(), _ensure_schema()

### Community 108 - "Main"
Cohesion: 0.09
Nodes (3): _settings(), TestAmainAsyncFlow, TestBuildServices

### Community 109 - "historical_backtest.py"
Cohesion: 0.08
Nodes (9): has_net_edge(), open_fee_drag(), replay(), ReplayReport, simulate_trade(), SimulatedTrade, TestHasNetEdge, TestOpenFeeDrag (+1 more)

### Community 110 - "Redeemer"
Cohesion: 0.13
Nodes (6): Web3Redeemer, TestWeb3RedeemerConstruction, TestWeb3RedeemerRedeem, post(), ctx(), TestWeb3RedeemerRPC

### Community 113 - "Price Monitor Service"
Cohesion: 0.10
Nodes (7): FakeWS, make_fake_ws_factory(), factory(), TestWsLoopSendsCorrectProtocol, capturing_factory(), spy_connect(), __enter__()

### Community 115 - "OperatorService"
Cohesion: 0.06
Nodes (6): db_connection(), _render_positions(), cmd_statistics(), _render_statistics(), OperatorService, TestGetById

### Community 116 - "Events"
Cohesion: 0.12
Nodes (6): reset_bus(), set_bus(), _reset_bus_each_test(), _reset_bus_each_test(), _reset_bus_each_test(), TestSingleton

### Community 117 - "formatting.py"
Cohesion: 0.09
Nodes (8): escape_md2(), _fmt_dt(), _fmt_money(), format_listeners(), format_scheduler(), _snapshot(), TestEscapeMd2, TestFormatScheduler

### Community 120 - "PositionCrud"
Cohesion: 0.14
Nodes (7): PositionCrud, _sample_leg(), TestCreate, TestGetOpenPositionsByCondition, TestHasOpenLegForToken, TestMarkResolvedLeg, TestMaybeClose

### Community 121 - "Noaa"
Cohesion: 0.18
Nodes (6): count_valid_observation_days(), _try_window(), client(), date_range(), station_id(), station_name()

### Community 122 - "Keyboards"
Cohesion: 0.17
Nodes (3): cmd_status(), status_menu_keyboard(), TestStatusMenuKeyboard

### Community 123 - "Events"
Cohesion: 0.21
Nodes (3): a(), b(), a()

### Community 125 - "os"
Cohesion: 0.06
Nodes (6): redis_client(), test_acquire_and_release_against_real_redis(), test_lua_release_token_mismatch(), test_pnl_cache_mget_against_real_redis(), TestExitConfig, TestMicroBetsConfig

### Community 127 - "Queries Async"
Cohesion: 0.15
Nodes (6): conn(), crud(), TestCloseLeg, TestExecuteAsyncDispatch, TestGetClosedPositions, TestUpdateLegPrice

### Community 128 - "Noaa"
Cohesion: 0.21
Nodes (4): _build_async_client(), _build_client(), NoaaClientConfig, TestBuildClient

### Community 131 - "Weather Strategy"
Cohesion: 0.18
Nodes (5): Strategy, CityResult, TestCityResult, TestExecute, fake_run_cities()

### Community 133 - "keyboards.py"
Cohesion: 0.07
Nodes (10): JobSnapshot, confirm_keyboard(), listeners_keyboard(), scheduler_keyboard(), services_keyboard(), _make_service_snapshot(), _make_snapshot(), TestConfirmKeyboard (+2 more)

### Community 135 - "Default"
Cohesion: 0.15
Nodes (12): noaa, cache_ttl_hours, max_retries, request_timeout_seconds, position_monitor, hold_to_resolution, price_target_delta, stop_loss_delta (+4 more)

### Community 137 - "Schema"
Cohesion: 0.27
Nodes (12): bias_factors, cities, idx_bias_factors_city, idx_cities_active, idx_position_legs_condition_id, idx_position_legs_position_id, idx_position_legs_status, idx_position_legs_token_id (+4 more)

### Community 139 - "Pricing"
Cohesion: 0.23
Nodes (4): buy_vwap_for_usdc(), _level_price(), _level_size(), TestBuyVwapForUsdc

### Community 140 - "Start"
Cohesion: 0.11
Nodes (5): cmd_help(), cmd_start(), main_menu_keyboard(), TestStartHandler, TestMainMenuKeyboard

### Community 143 - "Default"
Cohesion: 0.17
Nodes (12): crypto, culture, economics, finance, geopolitics, mentions, other, politics (+4 more)

### Community 144 - "Default"
Cohesion: 0.17
Nodes (12): apply_to_realized_pnl, conservative_taker, default, trading, fees, kelly_fraction, max_open_positions, min_edge (+4 more)

### Community 145 - "redeemer.py"
Cohesion: 0.11
Nodes (5): _polygon_usdc_to_wei_estimate(), Redeemer, RedeemResult, TestRedeemerProtocolShape, TestRedeemResult

### Community 149 - "_render_listeners"
Cohesion: 0.32
Nodes (3): on_listeners_view(), _render_listeners(), _safe_edit()

### Community 157 - "Bootstrap Discovery"
Cohesion: 0.29
Nodes (3): test_bootstrap_runs_when_bias_empty_but_cities_exist(), test_bootstrap_runs_when_cities_empty(), test_bootstrap_skips_when_cities_and_bias_present()

### Community 159 - "Default"
Cohesion: 0.25
Nodes (9): city_discovery, gamma_fetch_limit, historical_days, max_cities, min_event_liquidity, schedule, delay_minutes, frequency_hours (+1 more)

### Community 160 - "Cli"
Cohesion: 0.31
Nodes (3): _reload(), test_cli_module_exposes_main(), test_dunder_main_module_is_importable()

### Community 163 - "Open Meteo"
Cohesion: 0.22
Nodes (4): best_match_response(), client(), ecmwf_response(), gfs_response()

### Community 171 - "Add Endpoint"
Cohesion: 0.29
Nodes (7): FastAPI endpoint scaffolding, OpenAPI contract update, Pydantic v2 DTO validation, Router and service tests, Router registration, Stage service delegation, Thin Pydantic router

### Community 172 - "Add Integration Client"
Cohesion: 0.29
Nodes (7): Configurable timeout fields, Correlation ID logging, Environment test stubs, HTTP integration client scaffolding, HTTPX async integration client, Mocked integration client tests, ScreenNamingError handling

### Community 173 - "Write Test"
Cohesion: 0.29
Nodes (7): Behavioral test plan, Contract-driven test authoring, Deterministic fixtures, Inline async stubs, Observable behavior assertions, Pydantic boundary models, Test framework by behavior

### Community 174 - "Skill"
Cohesion: 0.29
Nodes (7): Architecture and design, Milestone completion, Ordered implementation plan, Scope requirements, Spec drift decisions, Specification-first development, Task tracker and ADRs

### Community 175 - "._handle_open_locked"
Cohesion: 0.12
Nodes (3): LegCreate, default_count_open_positions(), TestCountOpen

### Community 184 - "Docker Build"
Cohesion: 0.33
Nodes (6): Azure feed authentication, Development and production modes, Docker Bake targets, Docker build and deployment workflow, Production wheel publication, Registry image tag check

### Community 185 - "Review Changes"
Cohesion: 0.33
Nodes (6): Async correctness, Branch diff review, Configuration isolation, Milvus filter hygiene, OpenAPI change review, Typed public contracts

### Community 186 - "Review"
Cohesion: 0.33
Nodes (6): Import hygiene, Pydantic v2 conventions, Regression coverage, Scoped code quality review, Thin routers, Typed interfaces

### Community 194 - "Add Test"
Cohesion: 0.40
Nodes (5): Configuration isolation, Deterministic module tests, Existing test discovery, FastAPI dependency overrides, Success, validation and boundary cases

### Community 195 - "Commit"
Cohesion: 0.40
Nodes (5): Change classification, Conventional Commit workflow, Protected branch check, Secret and scope checks, Upstream branch fallback

### Community 196 - "Docker Debug"
Cohesion: 0.40
Nodes (5): Azure private dependencies, BuildKit, Docker build diagnosis, In-container tests, Multi-stage Dockerfile

### Community 197 - "Explain Stage"
Cohesion: 0.40
Nodes (5): Error paths, Processing stage worklet, Request lifecycle investigation, Router-service-client data flow, Stage concurrency

### Community 198 - "Handoff"
Cohesion: 0.40
Nodes (5): Change and validation evidence, Environment notes, Risks and next steps, Session handoff schema, Task acceptance criteria

### Community 199 - "Skill"
Cohesion: 0.40
Nodes (5): Baseline validation, Branch selection, Development task classification, Protected branches, Regression tests

### Community 206 - "Bump Version"
Cohesion: 0.50
Nodes (4): Container image tags, Project version metadata, Runtime version verification, Semantic version bump

### Community 207 - "Check Openapi Sync"
Cohesion: 0.50
Nodes (4): FastAPI route comparison, HTTP status-code drift, OpenAPI-first contract, Pydantic schema comparison

### Community 208 - "Coverage"
Cohesion: 0.50
Nodes (4): Coverage gap analysis, Critical application layers, Legacy package exclusion, Missing line ranges

### Community 209 - "Test"
Cohesion: 0.50
Nodes (4): Failure root causes, Full application test suite, Legacy package exclusion, Pass and fail totals

### Community 210 - "Test File"
Cohesion: 0.50
Nodes (4): Detailed traceback, Targeted pytest execution, Test file routing, Test name filters

### Community 211 - "Default"
Cohesion: 0.50
Nodes (4): best_match, ecmwf, gfs, model_weights

### Community 212 - "Default"
Cohesion: 0.50
Nodes (4): open_meteo, cache_ttl_hours, request_timeout_seconds, retry_delays

### Community 213 - "PositionResolverService"
Cohesion: 0.08
Nodes (4): _is_paper_leg(), PositionResolverService, _unused_marker(), TestConstruction

## Knowledge Gaps
- **218 isolated node(s):** `weather-forecast`, `OpenAPI contract update`, `Pydantic v2 DTO validation`, `Router and service tests`, `Router registration` (+213 more)
  These have ≤1 connection - possible missing edges or undocumented components. (Counts symbols only; 2379 node(s) total have ≤1 connection when file, concept and rationale nodes are included.)
- **89 thin communities (<3 nodes) omitted from report** — run `graphify query` to explore isolated nodes.

## Suggested Questions
_Questions this graph is uniquely positioned to answer:_

- **Why does `GammaClient` connect `Gamma` to `trading_service.py`, `Weather Strategy`, `Gamma`, `CityRegistry`, `WeatherStrategyConfig`, `weather_strategy.py`, `Gamma`, `Gamma`, `Resolution`, `City Discovery`, `parse_city_from_title`, `weather_forecast/fetcher/__init__.py`, `Gamma`, `main.py`, `PositionResolverService`, `Queries`, `typing`?**
  _High betweenness centrality (0.051) - this node is a cross-community bridge._
- **Are the 34 inferred relationships involving `OpenMeteoClient` (e.g. with `ForecastCache` and `EnsembleForecast`) actually correct?**
  _`OpenMeteoClient` has 34 INFERRED edges - model-reasoned connections that need verification._
- **What connects `weather-forecast`, `OpenAPI contract update`, `Pydantic v2 DTO validation` to the rest of the system?**
  _218 weakly-connected nodes found - possible documentation gaps or missing edges._
- **Should `trading_service.py` be split into smaller, more focused modules?**
  _Cohesion score 0.05981981981981982 - nodes in this community are weakly interconnected._
- **Why does `PositionResolverService` connect `PositionResolverService` to `trading_service.py`, `Service`, `Position Lock`, `CloseReason`, `Gamma`, `Position`, `.test_streak_resets_when_market_reappears`, `Resolution`, `redeemer.py`, `OperatorService`, `Redeemer`, `main.py`, `PositionCrud`, `Resolution`, `.test_invalid_market_emits_resolution_unknown`, `Position Resolver`, `_patched_db`, `Position Resolver`?**
  _High betweenness centrality (0.048) - this node is a cross-community bridge._
- **Are the 29 inferred relationships involving `GammaClient` (e.g. with `main()` and `Market`) actually correct?**
  _`GammaClient` has 29 INFERRED edges - model-reasoned connections that need verification._
- **Should `backtest.py` be split into smaller, more focused modules?**
  _Cohesion score 0.03614457831325301 - nodes in this community are weakly interconnected._