FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

RUN groupadd --system crewloom \
    && useradd --system --gid crewloom --home-dir /var/lib/crewloom --create-home crewloom

COPY requirements-cloud.txt /app/requirements-cloud.txt
RUN pip install --no-cache-dir -r /app/requirements-cloud.txt

COPY crewloom /app/crewloom
COPY deploy/compose/postgres/init.sql /app/deploy/compose/postgres/init.sql

RUN mkdir -p /var/lib/crewloom /tmp \
    && chown -R crewloom:crewloom /app /var/lib/crewloom

USER crewloom

EXPOSE 8000

CMD ["python", "-m", "crewloom.cloud.api"]
