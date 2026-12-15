FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /srv

# Built from the repository root so the image can include shared/ and the
# demonstration application's models alongside the runner itself.
COPY research/requirements.txt research/requirements-dev.txt ./
RUN pip install --no-cache-dir -r requirements-dev.txt

# The shared research configuration schema, identical to the control plane's.
COPY shared ./shared

# The demonstration application's models and PDF renderer. Research
# workloads use the real application schema, so a research backup is the
# same shape as any other and the verification worker needs no special case.
COPY demo_app/app ./demo_app/app

COPY research/pytest.ini ./pytest.ini
COPY research ./research
COPY research/entrypoint.sh ./entrypoint.sh

# demo_app is on the path so `app.models` and `app.pdf` resolve to the
# demonstration application. The runner's own code lives under `research`,
# so the two package names never collide.
ENV PYTHONPATH=/srv:/srv/shared:/srv/demo_app

RUN chmod +x ./entrypoint.sh

ENTRYPOINT ["./entrypoint.sh"]
# Idle by default. A research run is started explicitly, never by the
# container coming up.
CMD ["python", "-m", "research.cli", "status"]
