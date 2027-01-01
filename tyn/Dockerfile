# Pinned amd64 child-manifest from Docker Hub's official Python image index.
FROM python:3.12-slim@sha256:c0f2c86bffc717a7b42cb53ff6022ff5f51f25f355ef496fca4b06b316e78fcd
WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir --requirement requirements.txt
# Complete explicit runtime import closure for the production app and Supervisor adapter.
COPY app_entry.py ha_app.py native.py runtime.py host.py bridge.py forecaster.py executor.py heartbeat.py runtime_types.py services.py migration.py native_bridge.py engine.py transport.py dashboard.py notifications.py elevated.py recorder_recovery.py ./
COPY LICENSE.txt NOTICE.txt THIRD_PARTY_NOTICES.md ./
CMD ["python", "-B", "app_entry.py"]
