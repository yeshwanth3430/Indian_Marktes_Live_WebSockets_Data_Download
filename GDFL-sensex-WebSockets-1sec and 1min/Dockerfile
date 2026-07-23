# Build the wheel in one stage so the runtime image carries no toolchain.
FROM python:3.12-slim AS builder

WORKDIR /build
RUN pip install --no-cache-dir build

COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN python -m build --wheel --outdir /dist


FROM python:3.12-slim

# IST throughout: timestamps are stored as naive IST wall-clock time, and the
# CSV daily rotation must roll over at the Indian market's midnight.
ENV TZ=Asia/Kolkata \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    LOG_FORMAT=json \
    DATA_DIR=/data

RUN apt-get update \
    && apt-get install -y --no-install-recommends tzdata \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 10001 feed

COPY --from=builder /dist/*.whl /tmp/
RUN pip install --no-cache-dir /tmp/*.whl && rm /tmp/*.whl

# Config and DDL are read at runtime, so they stay outside the wheel.
WORKDIR /app
COPY config.yaml ./config.yaml
COPY schema ./schema

RUN mkdir -p /data && chown -R feed:feed /data /app
USER feed
VOLUME ["/data"]

# Fails the container if the config or DDL templates stop being valid.
HEALTHCHECK --interval=60s --timeout=15s --start-period=20s --retries=3 \
    CMD gdfl-feed check --config config.yaml || exit 1

ENTRYPOINT ["gdfl-feed"]
CMD ["run", "--config", "config.yaml"]
