FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /srv

# PostgreSQL client utilities (pg_dump / pg_restore) are installed from the
# PGDG repository so their major version matches the postgres:16.x server in
# compose.yaml. pg_dump refuses to dump from a server newer than itself, so
# this pinning matters.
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

COPY backend/requirements.txt backend/requirements-dev.txt ./
RUN pip install --no-cache-dir -r requirements-dev.txt

# The build context is the repository root so that shared/ can be copied in
# alongside the service. rlab_shared holds the manifest and checksum formats
# that the control plane writes and the verification worker reads; keeping
# one implementation is what guarantees a backup written in Phase 2 is still
# readable by Phase 3.
COPY shared ./shared
ENV PYTHONPATH=/srv/shared

COPY backend/alembic.ini backend/pytest.ini ./
COPY backend/alembic ./alembic
COPY backend/app ./app
COPY backend/tests ./tests
COPY backend/entrypoint.sh ./entrypoint.sh
RUN chmod +x ./entrypoint.sh \
    && mkdir -p /var/lib/recoverabilitylab /var/lib/recoverabilitylab/work \
        /var/lib/recoverabilitylab/research /var/lib/recoverabilitylab/models

EXPOSE 8000

ENTRYPOINT ["./entrypoint.sh"]
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
