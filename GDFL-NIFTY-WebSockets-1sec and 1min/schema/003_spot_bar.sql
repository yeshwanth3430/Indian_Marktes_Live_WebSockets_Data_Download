-- Dataset: spot_bar  —  1-minute index OHLCV bars (SubscribeSnapshot).
--
-- The table name is substituted from clickhouse.tables.spot_bar in the profile
-- YAML. Apply it from a deployment folder: ./run.sh init-schema
--
-- The feed re-sends the current minute as it develops, so the same
-- (stock_code, time_date) arrives several times with a maturing close.
-- ReplacingMergeTree keeps the last version written, giving each minute one
-- final bar. Append FINAL to a query, or wait for the background merge, when
-- you need the deduplicated view.

CREATE TABLE IF NOT EXISTS `$table`
(
    `time_date`   DateTime CODEC(DoubleDelta, ZSTD(1)),
    `stock_code`  LowCardinality(String),
    `open`        Float64 CODEC(Gorilla, ZSTD(1)),
    `high`        Float64 CODEC(Gorilla, ZSTD(1)),
    `low`         Float64 CODEC(Gorilla, ZSTD(1)),
    `close`       Float64 CODEC(Gorilla, ZSTD(1)),
    `volume`      Int64 CODEC(DoubleDelta, ZSTD(1)),
    `ingested_at` DateTime DEFAULT now() CODEC(DoubleDelta, ZSTD(1))
)
ENGINE = ReplacingMergeTree(`ingested_at`)
PARTITION BY toYYYYMM(`time_date`)
ORDER BY (`stock_code`, `time_date`)
SETTINGS index_granularity = 8192;
