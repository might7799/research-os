FROM python:3.12-slim
COPY backend/tests/fixtures/agent_sandbox_worker.py /opt/research-os/worker.py
RUN chmod 0555 /opt/research-os/worker.py
