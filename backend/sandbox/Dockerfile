FROM python:3.12-slim

RUN mkdir -p /input /work /tmp \
    && chmod 0555 /input \
    && chmod 1777 /work /tmp

WORKDIR /work
USER 65534:65534
