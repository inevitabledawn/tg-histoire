FROM python:3.13.18-slim-trixie@sha256:e48f59cdba69a3cbd9ed2cf0f348d90d45a8d350d98134cf1070bc106ee9ed90 AS build
WORKDIR /app
RUN pip install --no-cache-dir uv==0.13.4
COPY pyproject.toml uv.lock README.md ./
COPY src ./src
RUN uv sync --locked --no-dev --no-editable

FROM python:3.13.18-slim-trixie@sha256:e48f59cdba69a3cbd9ed2cf0f348d90d45a8d350d98134cf1070bc106ee9ed90 AS sqlite
# Fetch only this fixed package through Debian's signed indexes; never enable sid at runtime.
RUN mkdir /sqlite \
    && printf 'deb http://deb.debian.org/debian sid main\n' > /etc/apt/sources.list.d/sqlite.list \
    && apt-get update \
    && cd /sqlite && apt-get download libsqlite3-0=3.54.1-2

FROM python:3.13.18-slim-trixie@sha256:e48f59cdba69a3cbd9ed2cf0f348d90d45a8d350d98134cf1070bc106ee9ed90
ENV PATH="/app/.venv/bin:$PATH" PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY --from=sqlite /sqlite/*.deb /tmp/sqlite.deb
# Runtime dependencies are already installed; omit pip and its unused vendored libraries.
RUN /usr/local/bin/python -m pip uninstall --yes pip \
    && apt-get update \
    && apt-get upgrade --yes --no-install-recommends \
    && apt-get install --yes --no-install-recommends /tmp/sqlite.deb \
    && rm /tmp/sqlite.deb \
    && rm -rf /var/lib/apt/lists/*
RUN groupadd --gid 10001 histoire && useradd --uid 10001 --gid 10001 --no-create-home histoire \
    && mkdir /data && chown 10001:10001 /data && chmod 700 /data
# These host-administration entry points are unused by the polling bot and backups.
RUN rm -f /usr/bin/mount /usr/bin/umount /usr/bin/nsenter /usr/bin/infocmp \
    && find /usr -xdev -type f -perm /6000 -exec chmod a-s {} +
COPY --from=build /app/.venv /app/.venv
USER 10001:10001
WORKDIR /data
ENTRYPOINT ["histoire"]
CMD ["run", "--config", "/config/config.toml"]
