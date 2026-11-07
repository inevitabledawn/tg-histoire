FROM python:3.13.18-slim-bookworm@sha256:413041be39649714885528a06586416279db85744b6dcdf290af0ae557d782f6 AS build
WORKDIR /app
RUN pip install --no-cache-dir uv==0.13.4
COPY pyproject.toml uv.lock README.md ./
COPY src ./src
RUN uv sync --locked --no-dev --no-editable

FROM python:3.13.18-slim-bookworm@sha256:413041be39649714885528a06586416279db85744b6dcdf290af0ae557d782f6
ENV PATH="/app/.venv/bin:$PATH" PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN groupadd --gid 10001 histoire && useradd --uid 10001 --gid 10001 --no-create-home histoire \
    && mkdir /data && chown 10001:10001 /data && chmod 700 /data
COPY --from=build /app/.venv /app/.venv
USER 10001:10001
WORKDIR /data
ENTRYPOINT ["histoire"]
CMD ["run", "--config", "/config/config.toml"]
