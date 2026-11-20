# Graph Report - polymarket-bot  (2026-11-20)

## Corpus Check
- 214 files · ~206,570 words
- Verdict: corpus is large enough that graph structure adds value.
- Unclassified: 6 file(s) not represented in the graph (top: (none) 4, .example 1, .lock 1)

## Summary
- 5687 nodes · 13431 edges · 234 communities (147 shown, 87 thin omitted)
- Extraction: 85% EXTRACTED · 15% INFERRED · 0% AMBIGUOUS · INFERRED: 2017 edges (avg confidence: 0.89)
- Token cost: 0 input · 0 output

## Graph Freshness
- Built from commit: `c2eb4c6c`
- Run `git rev-parse HEAD` and compare to check if the graph is stale.
- Run `graphify update .` after code changes (no API cost).

## Community Hubs (Navigation)
- typing
- backtest.py
- os
- Statistics
- get_connection
- sys
- Pnl Cache
- WeatherStrategyConfig
- Open Meteo
- Forecast
- EventBus
- JobScheduleConfig
- test_health.py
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
- connect
- Price Monitor Service
- typing
- _patched_db
- Position Resolver
- TestFitNormal
- ClobClientConfig
- Position
- Position Lock
- Tracker
- Callbacks
- Tracker
- Docker Compose
- Events
- Adr 014 Global Opportunity Discovery
- Gamma
- _hourly_to_daily_extreme
- PositionMonitorService
- Price Monitor Service
- ResolverConfig
- Service Abc
- Design
- City Discovery
- _make_message
- Queries
- Service
- Gamma
- Redis Service
- Todo
- Trading Service
- Keyboards
- Trading Service
- historical_backtest.py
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
- open_meteo.py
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
- NoaaClient
- noaa.py
- test_bias_recalculation.py
- Tracker
- test_redis_events.py
- Probabilities
- Resolution
- Redeemer
- Telegram Notifier
- WorkerService
- Price Monitor Service
- Default
- compute_kelly_fraction
- Fees
- Fees
- test_gamma.py
- test_service.py
- Sqlite Async Backend
- PositionsCallback
- ClobClientWrapper
- PositionEnricher
- test_clob.py
- weather_forecast/health.py
- sqlite_async_backend.py
- Main
- has_net_edge
- Redeemer
- Resolution
- AsyncSqliteConnection
- Price Monitor Service
- postgres_backend.py
- ._execute
- Events
- formatting.py
- .from_db_rows
- test_backtest.py
- PositionCrud
- Noaa
- Keyboards
- Events
- OpenMeteoClientConfig
- pytest
- build_close_router
- TestExecuteAsyncDispatch
- test_bias.py
- Redeemer
- .redeem
- ._build_scored_opportunity
- ConfirmCallback
- services_keyboard
- .place_market_order
- Default
- scheduler_keyboard
- Schema
- StatisticsView
- Pricing
- Start
- .get_midpoint_price
- Registry
- Default
- Default
- RedeemResult
- OrderValidationError
- fetcher/settlement.py
- TestCheckOpenMeteo
- _render_listeners
- Async Backends
- Events
- _CommitTrackingConn
- _make_httpx_response
- config.py
- TestCheckWalletKey
- Bootstrap Discovery
- main_menu_keyboard
- Default
- Cli
- StatusCallback
- Trading Service
- parse_resolution_source
- HealthReport
- Resolution
- test_registry.py
- db_connection
- Add Endpoint
- Add Integration Client
- Write Test
- Skill
- ._handle_open_locked
- Pricing
- Pricing
- TempMetric
- Redeemer
- Async Backends
- confirm_keyboard
- TestPositionsHandler
- Docker Build
- Review Changes
- Review
- Pricing
- Pricing
- Pricing
- .__init__
- Bot
- Cities Crud
- Events
- Add Test
- Commit
- Docker Debug
- Explain Stage
- Handoff
- Skill
- LoopOwnerService
- TestCheckDatabase
- Bias
- TestAmainAsyncFlow
- City Discovery
- test_redeemer.py
- Bump Version
- Check Openapi Sync
- Coverage
- Test
- Test File
- Default
- Default
- _unused_marker
- TestCloseIndividual
- Deploy
- Position Monitor
- db_conn
- Pyproject

## God Nodes (most connected - your core abstractions)
1. `OpenMeteoClient` - 121 edges
2. `GammaClient` - 111 edges
3. `PositionCrud` - 100 edges
4. `tracker.md` - 87 edges
5. `PositionResolverService` - 84 edges
6. `EventBus` - 79 edges
7. `TradingService` - 79 edges
8. `ServiceRegistry` - 73 edges
9. `PositionMonitorService` - 72 edges
10. `Position` - 70 edges

## Surprising Connections (you probably didn't know these)
- `_list_open_positions()` --calls--> `PositionLeg`  [INFERRED]
  tests/unit/operator_bot/test_bot.py → src/weather_forecast/models/position.py
- `TestExecute` --uses--> `CityResult`  [INFERRED]
  tests/unit/strategies/test_weather_strategy.py → src/weather_forecast/strategies/weather_strategy.py
- `_run_paper_trade()` --calls--> `WeatherStrategy`  [INFERRED]
  scripts/paper_trade.py → src/weather_forecast/strategies/weather_strategy.py
- `main()` --calls--> `WeatherStrategy`  [INFERRED]
  scripts/run_once.py → src/weather_forecast/strategies/weather_strategy.py
- `test_stop_loss_emits_position_close()` --uses--> `EventType`  [INFERRED]
  tests/integration/test_position_monitor_ws.py → src/weather_forecast/events.py

## Import Cycles
- None detected.

## Communities (234 total, 87 thin omitted)

### Community 0 - "typing"
Cohesion: 0.04
Nodes (7): reset_bus(), CloseReason, _build_subscribe_msg(), ExitSignal, _polygon_usdc_to_wei_estimate(), ServiceStatus, PositionClosedEvent

### Community 1 - "backtest.py"
Cohesion: 0.09
Nodes (10): BacktestResult, BacktestTrade, _build_historical_ensemble(), _export_json_report(), _fetch_historical_station_actuals(), main(), _parameter_sweep(), _print_results() (+2 more)

### Community 3 - "Statistics"
Cohesion: 0.04
Nodes (16): JobSnapshot, build_auth_middleware(), build_dispatcher(), ConfirmFSM, build_positions_router(), cmd_positions(), on_list_positions(), _render_positions() (+8 more)

### Community 4 - "get_connection"
Cohesion: 0.11
Nodes (12): _connect_by_url(), _connect_sqlite(), get_connection(), close_position_leg(), _execute(), get_open_position_for_market(), get_open_positions(), get_position_with_legs() (+4 more)

### Community 6 - "Pnl Cache"
Cohesion: 0.10
Nodes (6): _key(), fake_redis(), TestClear, TestFailureModes, TestReadMany, TestWriteRead

### Community 7 - "WeatherStrategyConfig"
Cohesion: 0.06
Nodes (22): EnsembleResult, Market, MarketList, WeatherStrategy, WeatherStrategyConfig, _default_strategy_config(), _london_only_registry(), _london_record() (+14 more)

### Community 8 - "Open Meteo"
Cohesion: 0.06
Nodes (17): _http_get_with_retry(), OpenMeteoClient, OpenMeteoError, OpenMeteoHTTPError, OpenMeteoRetryExhaustedError, best_match_response(), client(), ecmwf_response() (+9 more)

### Community 9 - "Forecast"
Cohesion: 0.04
Nodes (24): apply_bias(), BiasFactor, compute_bias(), compute_bias_for_ensemble(), _computed_at_from_row(), delete_bias_factor(), load_bias_factor(), load_bias_factors_for_city() (+16 more)

### Community 10 - "EventBus"
Cohesion: 0.06
Nodes (11): EventBus, _noop(), TestClear, TestConstruction, TestContains, TestEmit, collect(), TestExceptionIsolation (+3 more)

### Community 11 - "JobScheduleConfig"
Cohesion: 0.09
Nodes (7): BiasRecalculationJob, BiasRecalculationJobConfig, JobScheduleConfig, _make_job(), TestBiasRecalculationJobConfig, TestBiasRecalculationJobConstruction, TestJobScheduleConfig

### Community 12 - "test_health.py"
Cohesion: 0.11
Nodes (5): main(), _fail(), _ok(), TestHealthScript, TestRunAllChecks

### Community 13 - "Position"
Cohesion: 0.07
Nodes (6): Position, PositionLeg, _fmt_pnl(), format_positions(), TestFormatPositions, TestIsLegProfitable

### Community 14 - "Scheduler"
Cohesion: 0.09
Nodes (8): GlobalScheduler, SchedulerConfig, DummyJob, TestGlobalSchedulerBasics, TestGlobalSchedulerNextRun, TestGlobalSchedulerPauseResume, TestGlobalSchedulerRunNow, TestGlobalSchedulerStatus

### Community 15 - "Scheduler Handlers"
Cohesion: 0.07
Nodes (18): SchedulerJobCallback, on_pause_job(), on_resume_job(), on_run_job_now(), on_scheduler_view(), on_status_main(), on_status_menu(), _render_scheduler() (+10 more)

### Community 16 - "Redis Events"
Cohesion: 0.06
Nodes (8): RedisEventBus, _slugify(), _stream_key(), TestExceptionIsolation, TestFanOut, TestInterfaceParity, TestRemoveListener, TestRoundTrip

### Community 17 - "Formatting"
Cohesion: 0.10
Nodes (13): _fmt_money(), format_close_result(), format_close_results(), CloseResult, CloseResults, mock_service(), _close_all_positions(), _close_position_manual() (+5 more)

### Community 18 - "Job"
Cohesion: 0.06
Nodes (10): Job, JobContext, JobResult, JobStatus, Schedule, runner(), ConcreteJob, TestJobRun (+2 more)

### Community 19 - "Formatting"
Cohesion: 0.07
Nodes (13): _fmt_money_abs(), format_statistics(), on_statistics_view(), _render_statistics(), _safe_edit(), _stats(), TestFormatStatistics, _make_callback() (+5 more)

### Community 20 - "Cache"
Cohesion: 0.08
Nodes (6): ForecastCache, TestClear, TestGetSet, TestLen, TestThreadSafety, TestTTL

### Community 21 - "lookup_icao"
Cohesion: 0.12
Nodes (4): main(), known_icaos(), lookup_icao(), TestLookupIcao

### Community 22 - "EventBusService"
Cohesion: 0.14
Nodes (4): get_bus(), EventBusService, TestConstruction, TestStartStop

### Community 23 - "Config"
Cohesion: 0.07
Nodes (10): get_settings(), Settings, main(), dispatcher(), mock_registry(), mock_scheduler(), _reset_settings_cache(), settings() (+2 more)

### Community 25 - "Position Monitor Ws"
Cohesion: 0.08
Nodes (18): db_file(), _insert_position(), MockWSServer, patch_clob_url(), _reset_bus(), test_book_event_updates_leg_to_midpoint(), test_event_for_unknown_token_is_ignored(), test_initial_subscribe_batches_multiple_tokens() (+10 more)

### Community 26 - "Queries"
Cohesion: 0.07
Nodes (17): _get_cached_registry(), get_city_registry(), load_city_registry(), load_city_registry_from_db(), refresh_city_registry(), reset_city_registry(), CityRow, count_cities() (+9 more)

### Community 28 - "Price Monitor Service"
Cohesion: 0.09
Nodes (12): _leg_gross_pnl(), _position_estimated_net_pnl(), _should_stop_loss(), _should_take_profit(), _leg(), _position(), TestLegGrossPnlDirectionAgnostic, TestLoadAndRebuild (+4 more)

### Community 29 - "typing"
Cohesion: 0.05
Nodes (23): _export_csv(), _export_json(), _get_metrics(), main(), MetricsSummary, _print_table(), _query_scalar(), _build_daily_summary() (+15 more)

### Community 30 - "_patched_db"
Cohesion: 0.08
Nodes (6): PositionResolverService, PositionResolverState, _fake_gamma(), TestPollBehaviour, TestRefresh, TestStartStop

### Community 31 - "Position Resolver"
Cohesion: 0.11
Nodes (7): _FakeGamma, _leg(), _patched_db(), _position(), _resolution(), TestCheckPosition, TestRedeemFlow

### Community 33 - "ClobClientConfig"
Cohesion: 0.11
Nodes (11): ClobClientConfig, test_dry_run_does_not_instantiate_sdk(), test_live_mode_calls_post_order(), test_live_mode_returns_failure_on_exception(), test_place_limit_order_crypto_fee_in_dry_run(), test_place_limit_order_failure_has_zero_fee(), test_place_limit_order_geopolitics_fee_is_zero(), test_place_limit_order_live_mode_attaches_fee() (+3 more)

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
Cohesion: 0.17
Nodes (4): StatisticsCallback, statistics_keyboard(), TestStatisticsCallback, TestStatisticsKeyboard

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
Cohesion: 0.06
Nodes (6): GammaAPIError, GammaClient, TestGammaWeatherEvents, TestGammaClientAsync, TestGammaClientConfig, TestMarketsInheritEventCity

### Community 43 - "_hourly_to_daily_extreme"
Cohesion: 0.07
Nodes (7): _hourly_to_daily_extreme(), _parse_isd_temperature(), _parse_observation_datetime(), _parse_temperature(), TestHourlyToDailyMax, TestParseObservationDatetime, TestParseTemperature

### Community 44 - "PositionMonitorService"
Cohesion: 0.07
Nodes (5): PositionMonitorService, _raw_ticks_by_asset(), test_load_and_rebuild_triggers_reconnect(), TestPersistLegPriceWritesRedis, TestWsLoopSendsCorrectProtocol

### Community 45 - "Price Monitor Service"
Cohesion: 0.16
Nodes (5): PriceMonitorConfig, _patched_db(), TestMessageHandling, TestServiceLifecycle, _ws_cm()

### Community 46 - "ResolverConfig"
Cohesion: 0.11
Nodes (4): ResolverConfig, TestCheckCondition, TestCheckConditionNotFound, TestConstruction

### Community 47 - "Service Abc"
Cohesion: 0.07
Nodes (7): FailingService, NoOpService, ReturnsEarlyService, TestServiceConstructor, TestServicePauseResume, TestServiceSnapshot, TestServiceStartStop

### Community 48 - "Design"
Cohesion: 0.05
Nodes (39): Alerting, Architecture Overview, Authentication & Authorization, Caching Strategy, Changelog, Coding Standards, Comments & Documentation, Core Principles (+31 more)

### Community 50 - "City Discovery"
Cohesion: 0.07
Nodes (15): build_city_discovery_job(), _CityCandidate, CityDiscoveryJob, CityDiscoveryJobConfig, _DiscoveryState, SkipReason, WeatherEvent, WeatherEventList (+7 more)

### Community 51 - "_make_message"
Cohesion: 0.15
Nodes (5): on_confirm_yes(), _make_callback(), _make_message(), _make_state(), TestCloseAllFlow

### Community 52 - "Queries"
Cohesion: 0.09
Nodes (16): conn(), _insert_position_with_leg(), patch_get_connection(), sample_run_id(), test_close_position_leg(), test_execute_helper_uses_qmark_for_sqlite(), test_get_open_position_for_market(), test_get_open_position_for_market_empty() (+8 more)

### Community 53 - "Service"
Cohesion: 0.02
Nodes (13): build_pool(), amain(), _build_services(), configure_loguru(), main(), _maybe_trigger_city_discovery(), OperatorBot, OperatorBotConfig (+5 more)

### Community 55 - "Redis Service"
Cohesion: 0.10
Nodes (6): build_redis(), close_redis(), _redact(), RedisService, TestConstruction, TestStartStop

### Community 56 - "Todo"
Cohesion: 0.07
Nodes (30): Conventions, Docs, Jira, Stack and commands, Appendix A: Useful References, Active Task(s), Artifacts Touched, Decisions Made (+22 more)

### Community 57 - "Trading Service"
Cohesion: 0.11
Nodes (3): TradingService, TestHandlers, TestSpawn

### Community 58 - "Keyboards"
Cohesion: 0.12
Nodes (3): positions_keyboard(), _make_view(), TestPositionsKeyboard

### Community 59 - "Trading Service"
Cohesion: 0.13
Nodes (6): OrderResult, CloseRequest, _seed_position(), TestCloseDiagnosticsLogging, TestCloseRequest, TestPositionClosedEmission

### Community 60 - "historical_backtest.py"
Cohesion: 0.04
Nodes (29): ArchivedRun, get_archived_temperatures(), get_event(), get_recent_trades(), HistoricalEvent, HistoricalMarket, HourlyTemperature, iter_trade_history() (+21 more)

### Community 61 - "Adr 009 Position Resolution"
Cohesion: 0.09
Nodes (30): ADR-009: Position resolution architecture, ADR-009 Alternatives considered, ADR-009 Context, ADR-009 Decision, Direct on-chain redemption, Gamma resolution polling, Idempotent position resolution, Implementation (+22 more)

### Community 62 - "Async Translation"
Cohesion: 0.10
Nodes (3): translate_sql(), test_translate_sql_table(), TestTranslateSql

### Community 63 - "Position Resolver"
Cohesion: 0.09
Nodes (9): _FakeConn, _FakeCursor, __enter__(), fake_get_async_connection(), _patched_db_raising(), __enter__(), raising(), _reset_bus_each_test() (+1 more)

### Community 64 - "Services Handlers"
Cohesion: 0.18
Nodes (6): on_services_view(), _make_callback(), _make_message(), _make_registry(), _snapshot(), TestServicesView

### Community 65 - "Plan"
Cohesion: 0.07
Nodes (28): API Architecture, Background: Who Are the Traders?, Backtesting (Week 3–4), Calibration — NOAA Station vs Model Grid, Estimated Timeline, Finding Weather Markets (Gamma API), Gopfan2-Style Micro-Bet Rules (Simplified), How Polymarket Weather Markets Work (+20 more)

### Community 66 - "Telegram Notifier"
Cohesion: 0.16
Nodes (8): EventType, TelegramNotifier, _make_bot(), _start_and_wait(), TestOnRedeemFailed, TestOnResolutionUnknown, TestOnResolved, TestSubscriptionCount

### Community 67 - "CityRegistry"
Cohesion: 0.10
Nodes (7): CityRecord, CityRegistry, StationRecord, _record(), TestCityRecord, TestCityRegistry, TestStationRecord

### Community 68 - "Auth"
Cohesion: 0.12
Nodes (4): AuthMiddleware, _make_event(), _noop_handler(), TestAuthMiddleware

### Community 69 - "Trading Service"
Cohesion: 0.15
Nodes (7): OpenLeg, OpenRequest, PositionOpenedEvent, TestOpenLeg, TestOpenRequest, TestPositionOpenedEmission, TestRedeliveryIdempotency

### Community 71 - "open_meteo.py"
Cohesion: 0.06
Nodes (15): _archive_cache_key(), _cache_key(), _daily_temp_field(), OpenMeteoParseError, _parse_archive_response(), _parse_best_match_response(), _parse_hourly_to_daily_extreme(), pytest_configure() (+7 more)

### Community 72 - "Scope"
Cohesion: 0.13
Nodes (26): ADR-006: Telegram Operator Interface via aiogram (Separate Compose Service), ADR-006 Consequences, ADR-006 Context, ADR-006 Decision, Alternatives, ADR-007 Alternatives Considered, ADR-007 Consequences, ADR-006: Telegram Operator Interface via aiogram (Separate Compose Service) (+18 more)

### Community 74 - "TestComputeEnsemble"
Cohesion: 0.11
Nodes (3): _ensemble(), _forecast(), TestComputeEnsemble

### Community 75 - "EnsembleForecast"
Cohesion: 0.03
Nodes (21): _simulate_trade(), detect_edge(), detect_edges_for_buckets(), SignalDirection, compute_ensemble(), fit_normal(), FrozenDistribution, map_to_buckets() (+13 more)

### Community 76 - "Gamma"
Cohesion: 0.10
Nodes (3): test_fetch_weather_markets_returns_at_least_one_market(), test_markets_have_required_fields(), TestGammaClientFetch

### Community 80 - "test_service.py"
Cohesion: 0.10
Nodes (5): _make_patched_get_async_connection(), _seed_closed_position(), _seed_open_position(), TestComputeStatistics, TestComputeStatisticsFees

### Community 81 - "ServiceRegistry"
Cohesion: 0.07
Nodes (3): ServiceRegistry, TestRegistryGetStatus, TestRegistryRegistration

### Community 82 - "Trading Service"
Cohesion: 0.11
Nodes (5): db_path(), mock_clob(), _patch_db(), _fake_db_connection(), TestRedisLockOnClose

### Community 83 - "Scheduler"
Cohesion: 0.18
Nodes (6): get_global_scheduler(), reset_global_scheduler(), set_global_scheduler(), start_scheduler(), TestGlobalSchedulerSingleton, TestStartScheduler

### Community 84 - "NoaaClient"
Cohesion: 0.08
Nodes (10): _build_station_data(), _cache_key(), NoaaClient, TestFetchStationData, TestFetchStationDataAsync, TestNoaaClientConstruction, TestResolveCalibrationWindow, fake_fetch() (+2 more)

### Community 85 - "noaa.py"
Cohesion: 0.08
Nodes (13): _build_async_client(), _build_client(), _extract_records(), _fetch_noaa_async(), _fetch_noaa_sync(), NoaaClientConfig, NOAAError, NOAAParseError (+5 more)

### Community 86 - "test_bias_recalculation.py"
Cohesion: 0.13
Nodes (13): _london_record(), mock_ensemble(), mock_station_data(), noaa(), open_meteo(), _registry_with(), _station(), TestBiasRecalculationJobExecute (+5 more)

### Community 87 - "Tracker"
Cohesion: 0.24
Nodes (25): ADR-007: Operator Bot Runs In-Process with the Scheduler, ADR-007 Context, ADR-007 Decision, In-process Telegram operator bot, ADR-008: Service Abstraction for Long-Lived Processes, ADR-008 Alternatives Considered, ADR-008 Consequences, ADR-008 Context (+17 more)

### Community 88 - "test_redis_events.py"
Cohesion: 0.14
Nodes (7): EventEnvelope, bus(), _envelope_json(), fake_redis(), _settle(), TestBacklogDiscard, TestDurability

### Community 92 - "Telegram Notifier"
Cohesion: 0.08
Nodes (5): _format_close_reason(), _format_redeem_failed(), _format_resolution_unknown(), _format_resolved(), TestFormatters

### Community 93 - "WorkerService"
Cohesion: 0.14
Nodes (3): TestRegistryPerService, TestRegistryStartAll, WorkerService

### Community 94 - "Price Monitor Service"
Cohesion: 0.11
Nodes (8): _CommitTrackingConn, _FakeConn, _FakeCursor, __enter__(), fake_get_async_connection(), _patched_db_raising(), __enter__(), raising()

### Community 95 - "Default"
Cohesion: 0.09
Nodes (22): weather_strategy, allowed_sides, city_denylist, ensemble_max_std, ensemble_min_std, exact_no_fade_top_k, fixed_position_ratio, forecast_days (+14 more)

### Community 96 - "compute_kelly_fraction"
Cohesion: 0.11
Nodes (3): compute_kelly_fraction(), _decimal_odds(), TestComputeKellyFraction

### Community 98 - "Fees"
Cohesion: 0.14
Nodes (3): FeesConfig, resolve_fee_rate(), TestResolveFeeRate

### Community 99 - "test_gamma.py"
Cohesion: 0.08
Nodes (6): gamma_client(), sample_market_json(), sample_market_list_json(), TestGammaClientCache, TestGammaClientRateLimit, TestParseMarketResolutionStatic

### Community 100 - "test_service.py"
Cohesion: 0.11
Nodes (7): db_conn(), mock_clob(), settings(), TestCloseWithSharedDb, _side_effect(), TestEnricherIntegration, TestServiceNotFoundPaths

### Community 103 - "ClobClientWrapper"
Cohesion: 0.12
Nodes (5): ClobClientWrapper, test_get_mark_price_returns_none_for_degenerate_book(), test_get_mark_price_scans_book_levels(), test_get_order_book_depth_empty_book(), test_get_order_book_depth_returns_liquidity()

### Community 104 - "PositionEnricher"
Cohesion: 0.12
Nodes (7): PnlCache, PositionEnricher, fake_redis(), _make_position(), TestEnricherSilentOnRedisError, TestEnrichMany, TestEnrichSingle

### Community 105 - "test_clob.py"
Cohesion: 0.11
Nodes (9): dry_run_no_key_config(), live_config(), live_no_key_config(), mock_config(), test_init_creates_clob_client_in_live_mode(), test_init_never_logs_private_key(), test_init_skips_sdk_in_dry_run(), test_validation_price_boundary_valid() (+1 more)

### Community 106 - "weather_forecast/health.py"
Cohesion: 0.20
Nodes (8): check_clob_api(), check_database(), check_open_meteo(), check_wallet_key(), CheckResult, _compute_overall_status(), _elapsed_ms(), run_all_checks()

### Community 107 - "sqlite_async_backend.py"
Cohesion: 0.22
Nodes (4): _connect_by_url(), get_async_connection(), connect(), _ensure_schema()

### Community 109 - "has_net_edge"
Cohesion: 0.09
Nodes (5): has_net_edge(), open_fee_drag(), TestDetectEdgesForBuckets, TestHasNetEdge, TestOpenFeeDrag

### Community 110 - "Redeemer"
Cohesion: 0.12
Nodes (3): Web3Redeemer, TestWeb3RedeemerConstruction, TestWeb3RedeemerRPC

### Community 113 - "Price Monitor Service"
Cohesion: 0.11
Nodes (6): FakeWS, make_fake_ws_factory(), factory(), capturing_factory(), spy_connect(), __enter__()

### Community 114 - "postgres_backend.py"
Cohesion: 0.16
Nodes (5): connect(), _ensure_schema(), ensure_schema_sql(), _maybe_rebuild_bias_factors(), _translate_sqlite_to_postgres()

### Community 116 - "Events"
Cohesion: 0.12
Nodes (7): reset_bus(), set_bus(), _reset_bus_each_test(), _reset_bus_each_test(), _reset_bus_each_test(), _reset_bus(), TestSingleton

### Community 117 - "formatting.py"
Cohesion: 0.06
Nodes (11): escape_md2(), _fmt_dt(), format_listeners(), format_scheduler(), format_services(), _format_opened(), _service(), _snapshot() (+3 more)

### Community 118 - ".from_db_rows"
Cohesion: 0.11
Nodes (4): _fmt_money(), _format_closed(), TestGetLegWithPosition, TestPositionFromDbRows

### Community 119 - "test_backtest.py"
Cohesion: 0.13
Nodes (4): _make_ensemble(), _mock_settings(), patch_settings(), TestSimulateTrade

### Community 120 - "PositionCrud"
Cohesion: 0.09
Nodes (13): PositionCrud, conn(), crud(), _sample_leg(), TestCloseLeg, TestCreate, TestGetClosedPositions, TestGetOpenPositions (+5 more)

### Community 121 - "Noaa"
Cohesion: 0.15
Nodes (7): count_valid_observation_days(), _try_window(), client(), date_range(), sample_noaa_records(), station_id(), station_name()

### Community 123 - "Events"
Cohesion: 0.15
Nodes (4): a(), b(), TestReentrancy, a()

### Community 125 - "pytest"
Cohesion: 0.16
Nodes (5): redis_client(), test_acquire_and_release_against_real_redis(), test_lua_release_token_mismatch(), test_pnl_cache_mget_against_real_redis(), test_init_raises_wallet_not_configured_in_live_mode()

### Community 126 - "build_close_router"
Cohesion: 0.16
Nodes (5): build_close_router(), on_close_all_request(), on_close_position(), on_close_profitable_request(), on_confirm_no()

### Community 128 - "test_bias.py"
Cohesion: 0.16
Nodes (6): conn(), patch_get_connection(), sample_forecast(), sample_station_data(), short_forecast(), short_station_data()

### Community 130 - ".redeem"
Cohesion: 0.21
Nodes (3): TestWeb3RedeemerRedeem, post(), ctx()

### Community 131 - "._build_scored_opportunity"
Cohesion: 0.05
Nodes (14): Strategy, compute_emission_cap(), compute_opportunity_score(), ScoredOpportunity, _city_on_denylist(), CityResult, _market_blocked_by_config(), MarketPricing (+6 more)

### Community 132 - "ConfirmCallback"
Cohesion: 0.19
Nodes (3): ConfirmCallback, TestCloseProfitableFlow, TestConfirmCallback

### Community 133 - "services_keyboard"
Cohesion: 0.21
Nodes (4): listeners_keyboard(), services_keyboard(), _make_service_snapshot(), TestServicesKeyboard

### Community 134 - ".place_market_order"
Cohesion: 0.15
Nodes (5): TradeSignal, test_place_market_order_accepts_sell_in_dry_run(), test_place_market_order_rejects_unknown_side(), test_place_market_order_sell_fee_uses_share_formula(), test_place_order_from_signal()

### Community 135 - "Default"
Cohesion: 0.15
Nodes (12): noaa, cache_ttl_hours, max_retries, request_timeout_seconds, position_monitor, hold_to_resolution, price_target_delta, stop_loss_delta (+4 more)

### Community 136 - "scheduler_keyboard"
Cohesion: 0.24
Nodes (3): scheduler_keyboard(), _make_snapshot(), TestSchedulerKeyboard

### Community 137 - "Schema"
Cohesion: 0.27
Nodes (12): bias_factors, cities, idx_bias_factors_city, idx_cities_active, idx_position_legs_condition_id, idx_position_legs_position_id, idx_position_legs_status, idx_position_legs_token_id (+4 more)

### Community 138 - "StatisticsView"
Cohesion: 0.24
Nodes (3): StatisticsView, _compute_statistics(), TestStatisticsView

### Community 139 - "Pricing"
Cohesion: 0.23
Nodes (4): buy_vwap_for_usdc(), _level_price(), _level_size(), TestBuyVwapForUsdc

### Community 140 - "Start"
Cohesion: 0.19
Nodes (3): cmd_help(), cmd_start(), TestStartHandler

### Community 141 - ".get_midpoint_price"
Cohesion: 0.17
Nodes (5): test_get_midpoint_price_raises_on_http_error(), test_get_midpoint_price_raises_on_timeout(), test_get_midpoint_price_returns_expected_value(), test_rate_limit_enforced(), test_rate_limit_window_rolls_off()

### Community 143 - "Default"
Cohesion: 0.17
Nodes (12): crypto, culture, economics, finance, geopolitics, mentions, other, politics (+4 more)

### Community 144 - "Default"
Cohesion: 0.17
Nodes (12): apply_to_realized_pnl, conservative_taker, default, trading, fees, kelly_fraction, max_open_positions, min_edge (+4 more)

### Community 146 - "OrderValidationError"
Cohesion: 0.18
Nodes (3): OrderValidationError, WalletNotConfiguredError, test_place_limit_order_validation_errors()

### Community 147 - "fetcher/settlement.py"
Cohesion: 0.07
Nodes (11): city_key_from_name(), extract_settlement(), _fallback_settlement(), fold_ascii(), parse_city_from_title(), parse_station_name(), SettlementInfo, TestCityKeyFromName (+3 more)

### Community 149 - "_render_listeners"
Cohesion: 0.20
Nodes (4): on_listeners_view(), _render_listeners(), _render_services(), _safe_edit()

### Community 152 - "_CommitTrackingConn"
Cohesion: 0.11
Nodes (3): _CommitTrackingConn, _FakeCursor, TestWritePathsCommit

### Community 154 - "config.py"
Cohesion: 0.06
Nodes (12): CityDiscoveryConfig, _load_yaml(), OperatorConfig, _YamlConfigSource, TradingServiceConfig, service(), _clear_caches(), temp_yaml() (+4 more)

### Community 157 - "Bootstrap Discovery"
Cohesion: 0.29
Nodes (3): test_bootstrap_runs_when_bias_empty_but_cities_exist(), test_bootstrap_runs_when_cities_empty(), test_bootstrap_skips_when_cities_and_bias_present()

### Community 159 - "Default"
Cohesion: 0.25
Nodes (9): city_discovery, gamma_fetch_limit, historical_days, max_cities, min_event_liquidity, schedule, delay_minutes, frequency_hours (+1 more)

### Community 160 - "Cli"
Cohesion: 0.31
Nodes (3): _reload(), test_cli_module_exposes_main(), test_dunder_main_module_is_importable()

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
Cohesion: 0.15
Nodes (3): LegCreate, default_count_open_positions(), TestCountOpen

### Community 179 - "TempMetric"
Cohesion: 0.09
Nodes (8): BucketKind, _infer_bucket_kind(), _infer_temp_metric(), is_fahrenheit_range_market(), ParsedQuestion, TempMetric, _residual_std_for_ensemble(), TestIsFahrenheitRangeMarket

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

## Knowledge Gaps
- **218 isolated node(s):** `weather-forecast`, `OpenAPI contract update`, `Pydantic v2 DTO validation`, `Router and service tests`, `Router registration` (+213 more)
  These have ≤1 connection - possible missing edges or undocumented components. (Counts symbols only; 2398 node(s) total have ≤1 connection when file, concept and rationale nodes are included.)
- **87 thin communities (<3 nodes) omitted from report** — run `graphify query` to explore isolated nodes.

## Suggested Questions
_Questions this graph is uniquely positioned to answer:_

- **Why does `GammaClient` connect `Gamma` to `typing`, `test_gamma.py`, `._build_scored_opportunity`, `WeatherStrategyConfig`, `open_meteo.py`, `EnsembleForecast`, `Gamma`, `Gamma`, `ResolverConfig`, `Resolution`, `City Discovery`, `lookup_icao`, `Gamma`, `noaa.py`, `Service`, `Queries`, `_patched_db`?**
  _High betweenness centrality (0.080) - this node is a cross-community bridge._
- **Are the 33 inferred relationships involving `OpenMeteoClient` (e.g. with `ForecastCache` and `EnsembleForecast`) actually correct?**
  _`OpenMeteoClient` has 33 INFERRED edges - model-reasoned connections that need verification._
- **What connects `weather-forecast`, `OpenAPI contract update`, `Pydantic v2 DTO validation` to the rest of the system?**
  _218 weakly-connected nodes found - possible documentation gaps or missing edges._
- **Should `typing` be split into smaller, more focused modules?**
  _Cohesion score 0.04471355379599441 - nodes in this community are weakly interconnected._
- **Why does `Service` connect `Service` to `typing`, `Telegram Notifier`, `test_registry.py`, `LoopOwnerService`, `PositionMonitorService`, `Price Monitor Service`, `Scheduler`, `Service Abc`, `ServiceRegistry`, `EventBusService`, `Redis Service`, `Trading Service`, `WorkerService`, `_patched_db`?**
  _High betweenness centrality (0.036) - this node is a cross-community bridge._
- **Are the 28 inferred relationships involving `GammaClient` (e.g. with `main()` and `Market`) actually correct?**
  _`GammaClient` has 28 INFERRED edges - model-reasoned connections that need verification._
- **Should `backtest.py` be split into smaller, more focused modules?**
  _Cohesion score 0.09274193548387097 - nodes in this community are weakly interconnected._