# Graph Report - polymarket-bot  (2026-11-20)

## Corpus Check
- 211 files · ~203,205 words
- Verdict: corpus is large enough that graph structure adds value.
- Unclassified: 6 file(s) not represented in the graph (top: (none) 4, .example 1, .lock 1)

## Summary
- 5579 nodes · 13192 edges · 234 communities (149 shown, 85 thin omitted)
- Extraction: 85% EXTRACTED · 15% INFERRED · 0% AMBIGUOUS · INFERRED: 2020 edges (avg confidence: 0.89)
- Token cost: semantic token counts unavailable

## Community Hubs (Navigation)
- Sqlite Async Backend
- Backtest
- Service
- Statistics
- Noaa
- Open Meteo
- Pnl Cache
- Weather Strategy
- Open Meteo
- Bias
- Events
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
- Settlement
- Event Bus Service
- Config
- Gamma
- Position Monitor Ws
- Queries
- Async Backends
- Price Monitor Service
- Paper Trade
- Position Resolver
- Position Resolver
- Weather Strategy
- Clob
- Position
- Position Lock
- Tracker
- Callbacks
- Tracker
- Docker Compose
- Events
- Adr 014 Global Opportunity Discovery
- Gamma
- Noaa
- Position Monitor
- Price Monitor Service
- Position Resolver
- Service Abc
- Design
- Weather Strategy
- City Discovery
- Bot
- Queries
- Probabilities
- Gamma
- Redis Service
- Todo
- Trading Service
- Keyboards
- Trading Service
- Bias
- Adr 009 Position Resolution
- Async Translation
- Position Resolver
- Services Handlers
- Plan
- Telegram Notifier
- City Registry
- Auth
- Trading Service
- Bot
- Open Meteo
- Scope
- Events
- Gamma
- Edge
- Gamma
- Gamma
- Price Monitor Service
- Registry
- Service
- Registry
- Trading Service
- Scheduler
- Station Registry
- Sizing
- Health
- Tracker
- Opportunity Ranker
- Probabilities
- Resolution
- Redeemer
- Telegram Notifier
- Clob
- Price Monitor Service
- Default
- Sqlite Backend
- Fees
- Fees
- Gamma
- Formatting
- Sqlite Async Backend
- Service
- Redis Events
- Position Lock
- Config
- Probabilities
- Clob
- Main
- Edge
- Redeemer
- Resolution
- Service
- Price Monitor Service
- Position Crud
- Position Crud
- Events
- Formatting
- Position
- Callbacks
- Queries Async
- Noaa
- Keyboards
- Events
- Close
- Redis
- Redis Events
- Queries Async
- Noaa
- Redeemer
- Weather Strategy
- Telegram Notifier
- Keyboards
- Registry
- Default
- Position Crud
- Schema
- Edge
- Pricing
- Start
- Redeemer
- Registry
- Default
- Default
- Redeemer
- Bias
- City Discovery
- Registry
- Clob
- Async Backends
- Events
- Health
- Keyboards
- Queries Async
- Probabilities
- Service
- Bootstrap Discovery
- Position Crud
- Default
- Cli
- Redeemer
- Trading Service
- Open Meteo
- City Registry
- Clob
- Resolution
- Service
- Registry
- Main
- Add Endpoint
- Add Integration Client
- Write Test
- Skill
- Position Crud
- Pricing
- Pricing
- Redeemer
- Async Backends
- Bot
- Bot
- Docker Build
- Review Changes
- Review
- Pricing
- Pricing
- Pricing
- Clob
- Bot
- Cities Crud
- Events
- Add Test
- Commit
- Docker Debug
- Explain Stage
- Handoff
- Skill
- Position Crud
- Position Crud
- Bias
- Market
- City Discovery
- Service
- Bump Version
- Check Openapi Sync
- Coverage
- Test
- Test File
- Default
- Default
- Position Resolver
- City Discovery
- Clob
- Deploy
- Position Monitor
- Position Resolver
- Open Meteo
- Telegram Notifier
- Pyproject

## God Nodes (most connected - your core abstractions)
1. `OpenMeteoClient` - 120 edges
2. `GammaClient` - 112 edges
3. `PositionCrud` - 100 edges
4. `tracker.md` - 86 edges
5. `PositionResolverService` - 84 edges
6. `EventBus` - 79 edges
7. `TradingService` - 79 edges
8. `WeatherStrategy` - 79 edges
9. `ServiceRegistry` - 73 edges
10. `ClobClientWrapper` - 73 edges

## Surprising Connections (you probably didn't know these)
- `_list_open_positions()` --calls--> `PositionLeg`  [INFERRED]
  tests/unit/operator_bot/test_bot.py → src/weather_forecast/models/position.py
- `_fetch_historical_station_actuals()` --uses--> `NoaaClient`  [INFERRED]
  scripts/backtest.py → src/weather_forecast/fetcher/noaa.py
- `_simulate_trade()` --uses--> `BucketKind`  [INFERRED]
  scripts/backtest.py → src/weather_forecast/models/market.py
- `_query_scalar()` --calls--> `_execute()`  [INFERRED]
  scripts/metrics.py → src/weather_forecast/db/queries.py
- `_load_paper_trades()` --calls--> `_execute()`  [INFERRED]
  scripts/paper_trade.py → src/weather_forecast/db/queries.py

## Import Cycles
- None detected.

## Communities (234 total, 85 thin omitted)

### Community 0 - "Sqlite Async Backend"
Cohesion: 0.04
Nodes (18): reset_bus(), main(), _connect_by_url(), db_connection(), get_async_connection(), AsyncSqliteConnection, connect(), _ensure_schema() (+10 more)

### Community 1 - "Backtest"
Cohesion: 0.03
Nodes (24): BacktestResult, BacktestTrade, _build_historical_ensemble(), _export_json_report(), _fetch_historical_station_actuals(), main(), _parameter_sweep(), _print_results() (+16 more)

### Community 2 - "Service"
Cohesion: 0.03
Nodes (10): build_pool(), services_keyboard(), Service, ServiceSnapshot, ServiceStatus, OperatorBotService, _make_service_snapshot(), TestServicesKeyboard (+2 more)

### Community 3 - "Statistics"
Cohesion: 0.04
Nodes (20): build_auth_middleware(), build_dispatcher(), ConfirmFSM, build_positions_router(), cmd_positions(), on_list_positions(), _render_positions(), build_scheduler_router() (+12 more)

### Community 4 - "Noaa"
Cohesion: 0.05
Nodes (20): _build_station_data(), _cache_key(), _extract_records(), _fetch_noaa_async(), _fetch_noaa_sync(), NoaaClient, NOAAError, NOAAParseError (+12 more)

### Community 5 - "Open Meteo"
Cohesion: 0.05
Nodes (18): _archive_cache_key(), _cache_key(), _daily_temp_field(), _http_get_with_retry(), OpenMeteoError, OpenMeteoHTTPError, OpenMeteoParseError, OpenMeteoRetryExhaustedError (+10 more)

### Community 6 - "Pnl Cache"
Cohesion: 0.05
Nodes (14): _key(), PnlCache, PositionEnricher, TestWritePathsCommit, fake_redis(), TestClear, TestFailureModes, TestReadMany (+6 more)

### Community 7 - "Weather Strategy"
Cohesion: 0.05
Nodes (8): Market, MarketList, ScoredOpportunity, _market_blocked_by_config(), TestMarketList, _london_only_registry(), TestGlobalRanking, TestMarketFirstPipeline

### Community 8 - "Open Meteo"
Cohesion: 0.07
Nodes (9): OpenMeteoClient, TestErrorHandling, TestFetchEnsemble, TestFetchHistoricalEnsemble, TestFetchSingleModelBestMatch, TestFetchSingleModelECMWF, TestFetchSingleModelGFS, TestModelParsing (+1 more)

### Community 9 - "Bias"
Cohesion: 0.05
Nodes (17): apply_bias(), BiasFactor, compute_bias(), compute_bias_for_ensemble(), load_bias_factor(), recalculate_bias_for_city(), store_bias_factor(), db_conn() (+9 more)

### Community 10 - "Events"
Cohesion: 0.06
Nodes (11): EventBus, _noop(), TestClear, TestConstruction, TestContains, TestEmit, collect(), TestExceptionIsolation (+3 more)

### Community 11 - "Bias Recalculation"
Cohesion: 0.06
Nodes (24): CityRegistry, _get_cached_registry(), load_city_registry(), load_city_registry_from_db(), BiasRecalculationJob, BiasRecalculationJobConfig, _london_record(), _make_job() (+16 more)

### Community 12 - "Health"
Cohesion: 0.06
Nodes (17): main(), get_settings(), check_clob_api(), check_database(), check_open_meteo(), check_wallet_key(), CheckResult, _compute_overall_status() (+9 more)

### Community 13 - "Position"
Cohesion: 0.05
Nodes (5): Position, PositionLeg, format_positions(), TestFormatPositions, TestIsLegProfitable

### Community 14 - "Scheduler"
Cohesion: 0.09
Nodes (8): GlobalScheduler, SchedulerConfig, DummyJob, TestGlobalSchedulerBasics, TestGlobalSchedulerNextRun, TestGlobalSchedulerPauseResume, TestGlobalSchedulerRunNow, TestGlobalSchedulerStatus

### Community 15 - "Scheduler Handlers"
Cohesion: 0.07
Nodes (17): SchedulerJobCallback, on_pause_job(), on_resume_job(), on_run_job_now(), on_scheduler_view(), on_status_menu(), _render_scheduler(), _safe_edit() (+9 more)

### Community 16 - "Redis Events"
Cohesion: 0.07
Nodes (6): RedisEventBus, _settle(), TestExceptionIsolation, TestInterfaceParity, TestRemoveListener, TestRoundTrip

### Community 17 - "Formatting"
Cohesion: 0.06
Nodes (20): escape_md2(), _fmt_dt(), _fmt_money(), _fmt_pnl(), format_close_result(), format_close_results(), format_listeners(), CloseResult (+12 more)

### Community 18 - "Job"
Cohesion: 0.06
Nodes (10): Job, JobContext, JobResult, JobStatus, Schedule, runner(), ConcreteJob, TestJobRun (+2 more)

### Community 19 - "Formatting"
Cohesion: 0.06
Nodes (12): _fmt_money_abs(), format_statistics(), StatisticsView, _stats(), TestFormatStatistics, _make_callback(), _make_message(), _make_service() (+4 more)

### Community 20 - "Cache"
Cohesion: 0.06
Nodes (8): ForecastCache, OpenMeteoClientConfig, TestClear, TestGetSet, TestLen, TestThreadSafety, TestTTL, TestOpenMeteoClientConstruction

### Community 21 - "Settlement"
Cohesion: 0.06
Nodes (14): city_key_from_name(), extract_settlement(), _fallback_settlement(), fold_ascii(), parse_city_from_title(), parse_resolution_source(), parse_station_name(), _infer_bucket_kind() (+6 more)

### Community 22 - "Event Bus Service"
Cohesion: 0.05
Nodes (7): get_bus(), OperatorBot, EventBusService, OperatorBotConfig, TradingServiceConfig, TestConstruction, TestStartStop

### Community 23 - "Config"
Cohesion: 0.05
Nodes (9): _load_yaml(), Settings, _YamlConfigSource, _clear_caches(), temp_yaml(), TestDefaultYamlIntegration, TestLoadYaml, TestSettings (+1 more)

### Community 25 - "Position Monitor Ws"
Cohesion: 0.08
Nodes (18): db_file(), _insert_position(), MockWSServer, patch_clob_url(), _reset_bus(), test_book_event_updates_leg_to_midpoint(), test_event_for_unknown_token_is_ignored(), test_initial_subscribe_batches_multiple_tokens() (+10 more)

### Community 26 - "Queries"
Cohesion: 0.08
Nodes (21): CityRow, count_cities(), list_active_cities(), replace_active_set(), _row_to_city_record(), upsert_city(), get_connection(), close_position_leg() (+13 more)

### Community 27 - "Async Backends"
Cohesion: 0.05
Nodes (7): connect(), connect(), _ensure_schema(), ensure_schema_sql(), _maybe_rebuild_bias_factors(), _translate_sqlite_to_postgres(), TestPostgresAsyncBackend

### Community 28 - "Price Monitor Service"
Cohesion: 0.09
Nodes (12): _leg_gross_pnl(), _position_estimated_net_pnl(), _should_stop_loss(), _should_take_profit(), _leg(), _position(), TestLegGrossPnlDirectionAgnostic, TestLoadAndRebuild (+4 more)

### Community 29 - "Paper Trade"
Cohesion: 0.07
Nodes (19): _export_csv(), _export_json(), _get_metrics(), main(), MetricsSummary, _print_table(), _query_scalar(), _build_daily_summary() (+11 more)

### Community 30 - "Position Resolver"
Cohesion: 0.09
Nodes (7): PositionResolverService, PositionResolverState, ResolverConfig, _fake_gamma(), TestConstruction, TestRefresh, TestStartStop

### Community 31 - "Position Resolver"
Cohesion: 0.09
Nodes (7): _FakeGamma, _patched_db(), __enter__(), fake_get_async_connection(), _resolution(), TestCheckPosition, TestRedeemFlow

### Community 32 - "Weather Strategy"
Cohesion: 0.14
Nodes (3): EnsembleResult, WeatherStrategy, TestEvaluateMarket

### Community 33 - "Clob"
Cohesion: 0.08
Nodes (19): ClobClientConfig, dry_run_no_key_config(), live_config(), live_no_key_config(), mock_config(), test_dry_run_does_not_instantiate_sdk(), test_init_creates_clob_client_in_live_mode(), test_init_skips_sdk_in_dry_run() (+11 more)

### Community 34 - "Position"
Cohesion: 0.08
Nodes (10): _leg(), _pos(), TestCloseReason, TestPositionLegGrossPnl, TestPositionResolutionOutcomeInvalid, TestPositionResolutionOutcomeLost, TestPositionResolutionOutcomeMixed, TestPositionResolutionOutcomeNone (+2 more)

### Community 35 - "Position Lock"
Cohesion: 0.08
Nodes (12): acquire(), _key(), LockError, _new_token(), try_acquire(), _try_set_lock(), fake_redis(), TestAcquireHappyPath (+4 more)

### Community 36 - "Tracker"
Cohesion: 0.11
Nodes (43): Addendum 2026-07-02 — realized image size (T-031), Addendum 2026-07-06 — migrations/ directory retired (T-060a), ADR-005: PostgreSQL via Docker Compose for Production Deployment, SQLite Retained for Tests, ADR-005 Alternatives Considered, ADR-005 Consequences, ADR-005 Context, ADR-005 Decision, Database URL backend dispatch (+35 more)

### Community 37 - "Callbacks"
Cohesion: 0.08
Nodes (8): PositionsCallback, StatisticsCallback, StatusCallback, statistics_keyboard(), TestPositionsCallback, TestStatisticsCallback, TestStatusCallback, TestStatisticsKeyboard

### Community 38 - "Tracker"
Cohesion: 0.09
Nodes (42): Acceptance criteria — results, Active Tasks, Backlog (Not Started), Blocked Tasks, Completed Tasks, Documentation & Polish, Monitoring & Operations, Phase 2: Data Stack (+34 more)

### Community 39 - "Docker Compose"
Cohesion: 0.05
Nodes (40): build, depends_on, env_file, environment, image, restart, context, dockerfile (+32 more)

### Community 41 - "Adr 014 Global Opportunity Discovery"
Cohesion: 0.11
Nodes (40): ADR-014: Global opportunity discovery with settlement-gated city registry, ADR-014 Alternatives considered, ADR-014 Consequences, ADR-014 Context, ADR-014 Decision, Forces and constraints, Forecast cache within a run, Global opportunity ranker (+32 more)

### Community 42 - "Gamma"
Cohesion: 0.07
Nodes (5): GammaClient, TestGammaWeatherEvents, TestGammaClientAsync, TestGammaClientConfig, TestMarketsInheritEventCity

### Community 43 - "Noaa"
Cohesion: 0.07
Nodes (7): _hourly_to_daily_extreme(), _parse_isd_temperature(), _parse_observation_datetime(), _parse_temperature(), TestHourlyToDailyMax, TestParseObservationDatetime, TestParseTemperature

### Community 44 - "Position Monitor"
Cohesion: 0.07
Nodes (6): _build_subscribe_msg(), PositionMonitorService, _raw_ticks_by_asset(), test_load_and_rebuild_triggers_reconnect(), TestPersistLegPriceWritesRedis, TestWsLoopSendsCorrectProtocol

### Community 45 - "Price Monitor Service"
Cohesion: 0.16
Nodes (5): PriceMonitorConfig, _patched_db(), TestMessageHandling, TestServiceLifecycle, _ws_cm()

### Community 46 - "Position Resolver"
Cohesion: 0.10
Nodes (5): _leg(), _position(), TestCheckCondition, TestCheckConditionNotFound, TestPollBehaviour

### Community 47 - "Service Abc"
Cohesion: 0.07
Nodes (7): FailingService, NoOpService, ReturnsEarlyService, TestServiceConstructor, TestServicePauseResume, TestServiceSnapshot, TestServiceStartStop

### Community 48 - "Design"
Cohesion: 0.05
Nodes (39): Alerting, Architecture Overview, Authentication & Authorization, Caching Strategy, Changelog, Coding Standards, Comments & Documentation, Core Principles (+31 more)

### Community 49 - "Weather Strategy"
Cohesion: 0.09
Nodes (13): WeatherStrategyConfig, _default_strategy_config(), _london_record(), mock_ensemble(), mock_market(), open_meteo_client(), _paris_record(), strategy() (+5 more)

### Community 50 - "City Discovery"
Cohesion: 0.08
Nodes (12): main(), _CityCandidate, _DiscoveryState, SkipReason, WeatherEvent, WeatherEventList, test_london_event_settlement_is_eglc(), _london_event() (+4 more)

### Community 51 - "Bot"
Cohesion: 0.12
Nodes (7): on_close_profitable_request(), on_confirm_yes(), _make_callback(), _make_message(), _make_state(), TestCloseAllFlow, TestCloseProfitableFlow

### Community 52 - "Queries"
Cohesion: 0.09
Nodes (16): conn(), _insert_position_with_leg(), patch_get_connection(), sample_run_id(), test_close_position_leg(), test_execute_helper_uses_qmark_for_sqlite(), test_get_open_position_for_market(), test_get_open_position_for_market_empty() (+8 more)

### Community 53 - "Probabilities"
Cohesion: 0.09
Nodes (8): fit_normal(), map_to_buckets(), test_edge_detection_with_multiple_buckets(), test_full_pipeline_buy_no_edge(), test_full_pipeline_buy_yes_edge(), test_full_pipeline_no_edge_when_agreement(), test_pipeline_with_high_disagreement_skipped(), TestFitNormal

### Community 55 - "Redis Service"
Cohesion: 0.10
Nodes (6): build_redis(), close_redis(), _redact(), RedisService, TestConstruction, TestStartStop

### Community 56 - "Todo"
Cohesion: 0.07
Nodes (30): Conventions, Docs, Jira, Stack and commands, Appendix A: Useful References, Active Task(s), Artifacts Touched, Decisions Made (+22 more)

### Community 57 - "Trading Service"
Cohesion: 0.10
Nodes (3): TradingService, TestHandlers, TestSpawn

### Community 58 - "Keyboards"
Cohesion: 0.11
Nodes (3): positions_keyboard(), _make_view(), TestPositionsKeyboard

### Community 59 - "Trading Service"
Cohesion: 0.14
Nodes (5): CloseRequest, _seed_position(), TestCloseDiagnosticsLogging, TestCloseRequest, TestPositionClosedEmission

### Community 60 - "Bias"
Cohesion: 0.08
Nodes (8): conn(), patch_get_connection(), sample_forecast(), sample_station_data(), short_forecast(), short_station_data(), TestComputeBias, TestComputeBiasForEnsemble

### Community 61 - "Adr 009 Position Resolution"
Cohesion: 0.09
Nodes (30): ADR-009: Position resolution architecture, ADR-009 Alternatives considered, ADR-009 Context, ADR-009 Decision, Direct on-chain redemption, Gamma resolution polling, Idempotent position resolution, Implementation (+22 more)

### Community 62 - "Async Translation"
Cohesion: 0.09
Nodes (4): _execute_async(), translate_sql(), test_translate_sql_table(), TestTranslateSql

### Community 63 - "Position Resolver"
Cohesion: 0.09
Nodes (7): _FakeConn, _FakeCursor, _patched_db_raising(), __enter__(), raising(), _reset_bus_each_test(), TestRedisLockOnResolve

### Community 64 - "Services Handlers"
Cohesion: 0.12
Nodes (8): on_services_view(), _render_services(), _safe_edit(), _make_callback(), _make_message(), _make_registry(), _snapshot(), TestServicesView

### Community 65 - "Plan"
Cohesion: 0.07
Nodes (28): API Architecture, Background: Who Are the Traders?, Backtesting (Week 3–4), Calibration — NOAA Station vs Model Grid, Estimated Timeline, Finding Weather Markets (Gamma API), Gopfan2-Style Micro-Bet Rules (Simplified), How Polymarket Weather Markets Work (+20 more)

### Community 66 - "Telegram Notifier"
Cohesion: 0.19
Nodes (7): TelegramNotifier, _make_bot(), _start_and_wait(), TestOnRedeemFailed, TestOnResolutionUnknown, TestOnResolved, TestSubscriptionCount

### Community 67 - "City Registry"
Cohesion: 0.10
Nodes (4): CityRecord, StationRecord, TestCityRecord, TestStationRecord

### Community 68 - "Auth"
Cohesion: 0.12
Nodes (4): AuthMiddleware, _make_event(), _noop_handler(), TestAuthMiddleware

### Community 69 - "Trading Service"
Cohesion: 0.15
Nodes (7): OpenLeg, OpenRequest, PositionOpenedEvent, TestOpenLeg, TestOpenRequest, TestPositionOpenedEmission, TestRedeliveryIdempotency

### Community 70 - "Bot"
Cohesion: 0.11
Nodes (6): dispatcher(), mock_registry(), mock_scheduler(), _reset_settings_cache(), settings(), TestBuildDispatcher

### Community 71 - "Open Meteo"
Cohesion: 0.12
Nodes (6): pytest_configure(), skip_if_unreachable(), test_fetch_station_data_heathrow(), test_fetch_ensemble_returns_multiple_models(), test_fetch_single_model_returns_valid_forecast(), test_temperatures_are_within_sane_bounds()

### Community 72 - "Scope"
Cohesion: 0.13
Nodes (26): ADR-006: Telegram Operator Interface via aiogram (Separate Compose Service), ADR-006 Consequences, ADR-006 Context, ADR-006 Decision, Alternatives, ADR-007 Alternatives Considered, ADR-007 Consequences, ADR-006: Telegram Operator Interface via aiogram (Separate Compose Service) (+18 more)

### Community 74 - "Gamma"
Cohesion: 0.10
Nodes (5): gamma_client(), sample_market_json(), sample_market_list_json(), TestGammaClientCache, TestGammaClientRateLimit

### Community 76 - "Gamma"
Cohesion: 0.10
Nodes (3): test_fetch_weather_markets_returns_at_least_one_market(), test_markets_have_required_fields(), TestGammaClientFetch

### Community 80 - "Service"
Cohesion: 0.20
Nodes (3): _make_patched_get_async_connection(), _seed_closed_position(), TestComputeStatistics

### Community 81 - "Registry"
Cohesion: 0.14
Nodes (3): TestRegistryPerService, TestRegistryStartAll, WorkerService

### Community 82 - "Trading Service"
Cohesion: 0.11
Nodes (6): db_path(), mock_clob(), _patch_db(), _fake_db_connection(), service(), TestRedisLockOnClose

### Community 83 - "Scheduler"
Cohesion: 0.14
Nodes (6): get_global_scheduler(), reset_global_scheduler(), set_global_scheduler(), start_scheduler(), TestGlobalSchedulerSingleton, TestStartScheduler

### Community 84 - "Station Registry"
Cohesion: 0.13
Nodes (3): known_icaos(), lookup_icao(), TestLookupIcao

### Community 85 - "Sizing"
Cohesion: 0.11
Nodes (3): compute_kelly_fraction(), _decimal_odds(), TestComputeKellyFraction

### Community 86 - "Health"
Cohesion: 0.09
Nodes (4): _make_httpx_error_response(), _make_httpx_response(), TestCheckClobApi, TestCheckOpenMeteo

### Community 87 - "Tracker"
Cohesion: 0.27
Nodes (23): ADR-007: Operator Bot Runs In-Process with the Scheduler, ADR-007 Context, ADR-007 Decision, In-process Telegram operator bot, ADR-008: Service Abstraction for Long-Lived Processes, ADR-008 Alternatives Considered, ADR-008 Consequences, ADR-008 Context (+15 more)

### Community 88 - "Opportunity Ranker"
Cohesion: 0.13
Nodes (7): compute_emission_cap(), compute_opportunity_score(), sort_opportunities(), _opportunity(), TestComputeEmissionCap, TestComputeOpportunityScore, TestSortOpportunities

### Community 92 - "Telegram Notifier"
Cohesion: 0.12
Nodes (4): _format_redeem_failed(), _format_resolution_unknown(), _format_resolved(), TestFormatters

### Community 93 - "Clob"
Cohesion: 0.12
Nodes (5): ClobClientWrapper, test_get_mark_price_returns_none_for_degenerate_book(), test_get_mark_price_scans_book_levels(), test_get_order_book_depth_empty_book(), test_get_order_book_depth_returns_liquidity()

### Community 94 - "Price Monitor Service"
Cohesion: 0.11
Nodes (8): _CommitTrackingConn, _FakeConn, _FakeCursor, __enter__(), fake_get_async_connection(), _patched_db_raising(), __enter__(), raising()

### Community 95 - "Default"
Cohesion: 0.09
Nodes (22): weather_strategy, allowed_sides, city_denylist, ensemble_max_std, ensemble_min_std, exact_no_fade_top_k, fixed_position_ratio, forecast_days (+14 more)

### Community 96 - "Sqlite Backend"
Cohesion: 0.14
Nodes (6): _connect_by_url(), _connect_sqlite(), connect(), _ensure_schema(), _maybe_rebuild_bias_factors(), _set_permissions()

### Community 98 - "Fees"
Cohesion: 0.14
Nodes (3): FeesConfig, resolve_fee_rate(), TestResolveFeeRate

### Community 100 - "Formatting"
Cohesion: 0.19
Nodes (3): format_services(), _service(), TestFormatServices

### Community 102 - "Service"
Cohesion: 0.12
Nodes (4): OrderResult, _seed_open_position(), TestCloseWithSharedDb, _side_effect()

### Community 103 - "Redis Events"
Cohesion: 0.16
Nodes (6): bus(), _envelope_json(), fake_redis(), TestBacklogDiscard, TestDurability, TestFanOut

### Community 105 - "Config"
Cohesion: 0.14
Nodes (4): CityDiscoveryConfig, OperatorConfig, JobScheduleConfig, TestJobScheduleConfig

### Community 106 - "Probabilities"
Cohesion: 0.13
Nodes (3): probability_for_bucket(), BucketKind, TestProbabilityForBucket

### Community 107 - "Clob"
Cohesion: 0.11
Nodes (6): OrderValidationError, WalletNotConfiguredError, test_place_limit_order_validation_errors(), test_place_market_order_accepts_sell_in_dry_run(), test_place_market_order_rejects_unknown_side(), test_place_market_order_sell_fee_uses_share_formula()

### Community 109 - "Edge"
Cohesion: 0.14
Nodes (4): has_net_edge(), open_fee_drag(), TestHasNetEdge, TestOpenFeeDrag

### Community 110 - "Redeemer"
Cohesion: 0.20
Nodes (3): Web3Redeemer, TestWeb3RedeemerConstruction, TestWeb3RedeemerRPC

### Community 112 - "Service"
Cohesion: 0.14
Nodes (4): db_conn(), mock_clob(), settings(), TestEnricherIntegration

### Community 113 - "Price Monitor Service"
Cohesion: 0.11
Nodes (6): FakeWS, make_fake_ws_factory(), factory(), capturing_factory(), spy_connect(), __enter__()

### Community 114 - "Position Crud"
Cohesion: 0.21
Nodes (3): PositionCrud, TestGetClosedPositions, TestGetOpenPositions

### Community 116 - "Events"
Cohesion: 0.13
Nodes (6): reset_bus(), set_bus(), _reset_bus_each_test(), _reset_bus_each_test(), _reset_bus(), TestSingleton

### Community 117 - "Formatting"
Cohesion: 0.21
Nodes (4): JobSnapshot, format_scheduler(), _snapshot(), TestFormatScheduler

### Community 118 - "Position"
Cohesion: 0.14
Nodes (3): _fmt_money(), _format_closed(), TestPositionFromDbRows

### Community 119 - "Callbacks"
Cohesion: 0.18
Nodes (4): ConfirmCallback, confirm_keyboard(), TestConfirmCallback, TestConfirmKeyboard

### Community 121 - "Noaa"
Cohesion: 0.17
Nodes (7): count_valid_observation_days(), _try_window(), client(), date_range(), sample_noaa_records(), station_id(), station_name()

### Community 122 - "Keyboards"
Cohesion: 0.17
Nodes (3): cmd_status(), status_menu_keyboard(), TestStatusMenuKeyboard

### Community 123 - "Events"
Cohesion: 0.15
Nodes (4): a(), b(), TestReentrancy, a()

### Community 124 - "Close"
Cohesion: 0.17
Nodes (4): build_close_router(), on_close_all_request(), on_close_position(), on_confirm_no()

### Community 125 - "Redis"
Cohesion: 0.16
Nodes (5): redis_client(), test_acquire_and_release_against_real_redis(), test_lua_release_token_mismatch(), test_pnl_cache_mget_against_real_redis(), test_init_raises_wallet_not_configured_in_live_mode()

### Community 126 - "Redis Events"
Cohesion: 0.14
Nodes (3): EventEnvelope, _slugify(), _stream_key()

### Community 127 - "Queries Async"
Cohesion: 0.14
Nodes (5): conn(), crud(), TestCloseLeg, TestExecuteAsyncDispatch, TestUpdateLegPrice

### Community 128 - "Noaa"
Cohesion: 0.17
Nodes (4): _build_async_client(), _build_client(), NoaaClientConfig, TestBuildClient

### Community 131 - "Weather Strategy"
Cohesion: 0.18
Nodes (5): Strategy, CityResult, TestCityResult, TestExecute, fake_run_cities()

### Community 133 - "Keyboards"
Cohesion: 0.24
Nodes (3): scheduler_keyboard(), _make_snapshot(), TestSchedulerKeyboard

### Community 135 - "Default"
Cohesion: 0.15
Nodes (12): noaa, cache_ttl_hours, max_retries, request_timeout_seconds, position_monitor, hold_to_resolution, price_target_delta, stop_loss_delta (+4 more)

### Community 137 - "Schema"
Cohesion: 0.27
Nodes (12): bias_factors, cities, idx_bias_factors_city, idx_cities_active, idx_position_legs_condition_id, idx_position_legs_position_id, idx_position_legs_status, idx_position_legs_token_id (+4 more)

### Community 138 - "Edge"
Cohesion: 0.19
Nodes (3): detect_edges_for_buckets(), SignalDirection, TestDetectEdgesForBuckets

### Community 139 - "Pricing"
Cohesion: 0.23
Nodes (4): buy_vwap_for_usdc(), _level_price(), _level_size(), TestBuyVwapForUsdc

### Community 140 - "Start"
Cohesion: 0.19
Nodes (3): cmd_help(), cmd_start(), TestStartHandler

### Community 141 - "Redeemer"
Cohesion: 0.19
Nodes (3): TestWeb3RedeemerRedeem, post(), ctx()

### Community 143 - "Default"
Cohesion: 0.17
Nodes (12): crypto, culture, economics, finance, geopolitics, mentions, other, politics (+4 more)

### Community 144 - "Default"
Cohesion: 0.17
Nodes (12): apply_to_realized_pnl, conservative_taker, default, trading, fees, kelly_fraction, max_open_positions, min_edge (+4 more)

### Community 146 - "Bias"
Cohesion: 0.21
Nodes (3): _computed_at_from_row(), _metric_from_row(), TestComputedAtFromRow

### Community 147 - "City Discovery"
Cohesion: 0.20
Nodes (4): build_city_discovery_job(), CityDiscoveryJob, CityDiscoveryJobConfig, test_city_discovery_job_end_to_end()

### Community 149 - "Clob"
Cohesion: 0.17
Nodes (5): test_get_midpoint_price_raises_on_http_error(), test_get_midpoint_price_raises_on_timeout(), test_get_midpoint_price_returns_expected_value(), test_rate_limit_enforced(), test_rate_limit_window_rolls_off()

### Community 155 - "Probabilities"
Cohesion: 0.25
Nodes (3): FrozenDistribution, _top_degrees(), TestTopDegrees

### Community 157 - "Bootstrap Discovery"
Cohesion: 0.24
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

### Community 164 - "City Registry"
Cohesion: 0.25
Nodes (3): refresh_city_registry(), reset_city_registry(), memory_db()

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
- **218 isolated node(s):** `weather-forecast`, `Thin Pydantic router`, `Stage service delegation`, `Pydantic v2 DTO validation`, `Router and service tests` (+213 more)
  These have ≤1 connection - possible missing edges or undocumented components. (Counts symbols only; 2342 node(s) total have ≤1 connection when file, concept and rationale nodes are included.)
- **85 thin communities (<3 nodes) omitted from report** — run `graphify query` to explore isolated nodes.

## Suggested Questions
_Questions this graph is uniquely positioned to answer:_

- **Why does `PositionCrud` connect `Position Crud` to `Sqlite Async Backend`, `Statistics`, `Open Meteo`, `Position Crud`, `Position`, `Position Monitor Ws`, `Queries Async`, `Position Resolver`, `Position Resolver`, `Position Crud`, `Position Monitor`, `Position Crud`, `Trading Service`, `Trading Service`, `Telegram Notifier`, `Position Crud`, `Position Crud`, `Position Crud`, `Queries Async`, `Queries Async`?**
  _High betweenness centrality (0.051) - this node is a cross-community bridge._
- **Are the 34 inferred relationships involving `OpenMeteoClient` (e.g. with `ForecastCache` and `EnsembleForecast`) actually correct?**
  _`OpenMeteoClient` has 34 INFERRED edges - model-reasoned connections that need verification._
- **What connects `weather-forecast`, `Thin Pydantic router`, `Stage service delegation` to the rest of the system?**
  _218 weakly-connected nodes found - possible documentation gaps or missing edges._
- **Should `Sqlite Async Backend` be split into smaller, more focused modules?**
  _Cohesion score 0.03617396016799892 - nodes in this community are weakly interconnected._
- **Why does `Service` connect `Service` to `Sqlite Async Backend`, `Telegram Notifier`, `Registry`, `Registry`, `Position Monitor`, `Price Monitor Service`, `Scheduler`, `Registry`, `Service Abc`, `Registry`, `Scheduler`, `Registry`, `Event Bus Service`, `Redis Service`, `Trading Service`, `Position Resolver`?**
  _High betweenness centrality (0.050) - this node is a cross-community bridge._
- **Are the 29 inferred relationships involving `GammaClient` (e.g. with `main()` and `Market`) actually correct?**
  _`GammaClient` has 29 INFERRED edges - model-reasoned connections that need verification._
- **Should `Backtest` be split into smaller, more focused modules?**
  _Cohesion score 0.03104970801880074 - nodes in this community are weakly interconnected._
Semantic extraction token usage was unavailable from the agent runtime.
