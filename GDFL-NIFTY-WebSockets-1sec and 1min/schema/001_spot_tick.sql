-- Dataset: spot_tick  —  ~1-second index quotes (SubscribeRealtime).
--
-- The table name is substituted from clickhouse.tables.spot_tick in the profile
-- YAML, so this one file serves every index. Apply it from a deployment folder:
--     ./run.sh init-schema
--
-- time_date holds naive IST wall-clock time, matching the existing tables and
-- every downstream query. ingested_at is filled by the server, so the gap
-- between the two is the end-to-end ingestion lag.

CREATE TABLE IF NOT EXISTS `$table`
(
    `time_date`   DateTime CODEC(DoubleDelta, ZSTD(1)),
    `symbol`      LowCardinality(String),
    `ltp`         Float64 CODEC(Gorilla, ZSTD(1)),
    `open`        Float64 CODEC(Gorilla, ZSTD(1)),
    `high`        Float64 CODEC(Gorilla, ZSTD(1)),
    `low`         Float64 CODEC(Gorilla, ZSTD(1)),
    `prev_close`  Float64 CODEC(Gorilla, ZSTD(1)),
    `change`      Float64 CODEC(Gorilla, ZSTD(1)),
    `change_pct`  Float64 CODEC(Gorilla, ZSTD(1)),
    `ingested_at` DateTime DEFAULT now() CODEC(DoubleDelta, ZSTD(1))
)
ENGINE = MergeTree
PARTITION BY toYYYYMM(`time_date`)
ORDER BY (`symbol`, `time_date`)
-- Uncomment to expire raw ticks automatically:
-- TTL `time_date` + INTERVAL 2 YEAR
SETTINGS index_granularity = 8192;
