-- Dataset: option_tick  —  ~1-second option quotes (SubscribeRealtime).
--
-- The table name is substituted from clickhouse.tables.option_tick in the
-- profile YAML. Apply it from a deployment folder: ./run.sh init-schema
--
-- The sort key leads with (expiry, strike, option_type) rather than symbol so
-- the common analytical scan — one expiry's chain over a time range — reads a
-- contiguous run of granules instead of touching every contract.

CREATE TABLE IF NOT EXISTS `$table`
(
    `time_date`   DateTime CODEC(DoubleDelta, ZSTD(1)),
    `symbol`      LowCardinality(String),
    `expiry`      Date,
    `strike`      Float64 CODEC(Gorilla, ZSTD(1)),
    `option_type` LowCardinality(String),
    `ltp`         Float64 CODEC(Gorilla, ZSTD(1)),
    `bid`         Float64 CODEC(Gorilla, ZSTD(1)),
    `bid_qty`     Int64 CODEC(DoubleDelta, ZSTD(1)),
    `ask`         Float64 CODEC(Gorilla, ZSTD(1)),
    `ask_qty`     Int64 CODEC(DoubleDelta, ZSTD(1)),
    `open`        Float64 CODEC(Gorilla, ZSTD(1)),
    `high`        Float64 CODEC(Gorilla, ZSTD(1)),
    `low`         Float64 CODEC(Gorilla, ZSTD(1)),
    `prev_close`  Float64 CODEC(Gorilla, ZSTD(1)),
    `volume`      Int64 CODEC(DoubleDelta, ZSTD(1)),
    `tick_volume` Int64 CODEC(DoubleDelta, ZSTD(1)),
    `oi`          Int64 CODEC(DoubleDelta, ZSTD(1)),
    `oi_change`   Int64 CODEC(DoubleDelta, ZSTD(1)),
    `vwap`        Float64 CODEC(Gorilla, ZSTD(1)),
    `ingested_at` DateTime DEFAULT now() CODEC(DoubleDelta, ZSTD(1))
)
ENGINE = MergeTree
PARTITION BY toYYYYMM(`time_date`)
ORDER BY (`expiry`, `strike`, `option_type`, `time_date`)
-- Uncomment to expire raw ticks automatically:
-- TTL `time_date` + INTERVAL 2 YEAR
SETTINGS index_granularity = 8192;
