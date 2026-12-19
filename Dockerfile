FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends curl ca-certificates && rm -rf /var/lib/apt/lists/*
COPY --from=ghcr.io/astral-sh/uv:0.5 /uv /usr/local/bin/uv

# The CLI runs as `oc`, which cannot read /data (database, session key). Pinned: change OPENCODE_VERSION to upgrade.
ARG OPENCODE_VERSION=2.6.5
RUN useradd -m -u 10001 oc
USER oc
RUN curl -fsSL https://opencode.ai/install | bash -s -- --version ${OPENCODE_VERSION}
USER root
ENV PATH="/home/oc/.opencode/bin:${PATH}"

WORKDIR /app
COPY pyproject.toml opencode.json ./
RUN uv pip install --system --no-cache -r pyproject.toml
COPY opencode_admin opencode_admin
COPY web web

ENV DATA_DIR=/data OC_HOME=/home/oc OC_USER=oc PORT=8080
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=6s CMD python -c "import urllib.request as u;u.urlopen('http://127.0.0.1:8080/health',timeout=5)"
CMD ["python", "-m", "opencode_admin"]
