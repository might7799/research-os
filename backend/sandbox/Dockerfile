FROM python:3.12-slim

RUN mkdir -p /input /work /tmp /opt/research-os-sandbox \
    && chmod 0555 /input \
    && chmod 1777 /work /tmp

COPY backend/sandbox/supervisor.py /opt/research-os-sandbox/supervisor.py
RUN chmod 0555 /opt/research-os-sandbox/supervisor.py

WORKDIR /work
USER 65534:65534
