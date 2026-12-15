FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /srv

# pg_restore must match the recovery PostgreSQL server's major version, so it
# comes from PGDG rather than from Debian's older default package.
RUN apt-get update \
    && apt-get install -y --no-install-recommends curl ca-certificates gnupg \
    && install -d /usr/share/postgresql-common/pgdg \
    && curl -fsSL https://www.postgresql.org/media/keys/ACCC4CF8.asc \
        -o /usr/share/postgresql-common/pgdg/apt.postgresql.org.asc \
    && echo "deb [signed-by=/usr/share/postgresql-common/pgdg/apt.postgresql.org.asc] \
http://apt.postgresql.org/pub/repos/apt bookworm-pgdg main" \
        > /etc/apt/sources.list.d/pgdg.list \
    && apt-get update \
    && apt-get install -y --no-install-recommends postgresql-client-16 \
    && apt-get purge -y gnupg \
    && apt-get autoremove -y \
    && rm -rf /var/lib/apt/lists/*

COPY verifier/requirements.txt verifier/requirements-dev.txt ./
RUN pip install --no-cache-dir -r requirements-dev.txt

# Shared manifest and checksum formats, identical to the control plane's.
COPY shared ./shared

# The demonstration application's own source. Level 5 launches *this* copy
# against the restored data: the application code is always the image's,
# never anything that came out of a backup. No restored file is ever
# executed.
COPY demo_app/app ./demo_app/app

COPY verifier/pytest.ini ./pytest.ini
COPY verifier/app ./app
COPY verifier/tests ./tests
COPY verifier/entrypoint.sh ./entrypoint.sh

ENV PYTHONPATH=/srv/shared \
    DEMO_APP_SOURCE_DIR=/srv/demo_app

RUN chmod +x ./entrypoint.sh \
    && mkdir -p /var/lib/recoverabilitylab/verify

EXPOSE 8002

ENTRYPOINT ["./entrypoint.sh"]
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8002"]
