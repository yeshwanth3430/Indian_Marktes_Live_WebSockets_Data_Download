-- Dataset: option_bar  —  1-minute option OHLC bars (SubscribeSnapshot).
--
-- The table name is substituted from clickhouse.tables.option_bar in the profile
-- YAML. Apply it from a deployment folder: ./run.sh init-schema
--
-- As with spot bars, the developing minute is re-sent, so ReplacingMergeTree
-- collapses each (strike, right, expiry_date, time_date) to its last version.
--
-- expiry_date is String rather than Date to stay byte-compatible with the
-- existing tables this feed writes into; new deployments may safely change it
-- to Date, and the sink will keep inserting values ClickHouse can parse.

CREATE TABLE IF NOT EXISTS `$table`
(
    `time_date`   DateTime CODEC(DoubleDelta, ZSTD(1)),
    `strike`      Float64 CODEC(Gorilla, ZSTD(1)),
    `right`       LowCardinality(String),
    `expiry_date` LowCardinality(String),
    `open`        Float64 CODEC(Gorilla, ZSTD(1)),
    `high`        Float64 CODEC(Gorilla, ZSTD(1)),
    `low`         Float64 CODEC(Gorilla, ZSTD(1)),
    `close`       Float64 CODEC(Gorilla, ZSTD(1)),
    `ingested_at` DateTime DEFAULT now() CODEC(DoubleDelta, ZSTD(1))
)
ENGINE = ReplacingMergeTree(`ingested_at`)
PARTITION BY toYYYYMM(`time_date`)
ORDER BY (`expiry_date`, `strike`, `right`, `time_date`)
SETTINGS index_granularity = 8192;
