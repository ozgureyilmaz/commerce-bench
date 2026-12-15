FROM public.ecr.aws/docker/library/python:3.11-bookworm

ENV EIGENT_REV=c4257d5b6a8f537b5b324f9aa9f1e2a3109ee7fe
WORKDIR /opt/eigent/backend
RUN apt-get update && apt-get install -y --no-install-recommends chromium \
    && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir uv==0.9.26
RUN curl --fail --location --retry 3 "https://codeload.github.com/eigent-ai/eigent/tar.gz/${EIGENT_REV}" -o /tmp/source.tar.gz \
    && tar -xzf /tmp/source.tar.gz -C /opt/eigent --strip-components=1 \
        "eigent-${EIGENT_REV}/backend" "eigent-${EIGENT_REV}/resources" "eigent-${EIGENT_REV}/LICENSE" \
    && rm /tmp/source.tar.gz \
    && uv sync --frozen --no-dev --no-cache --python /usr/local/bin/python
ENV PATH="/opt/eigent/backend/.venv/bin:${PATH}" \
    EIGENT_WORKSPACE=/workspace file_save_path=/workspace \
    EIGENT_HANDS_BROWSER=true EIGENT_CDP_URL=http://127.0.0.1:9222
# CAMEL checks this marker before downloading extra browsers on the first tool call.
# The toolkit uses the Chromium CDP endpoint provided by the entrypoint.
RUN cd .venv/lib/python3.11/site-packages/camel/toolkits/hybrid_browser_toolkit/ts \
    && npm ci --no-audit --no-fund && npm run build && touch .playwright_installed \
    && npm cache clean --force
# Docker deployments consume an existing Space binding. Only Desktop may create one via Chat.
RUN mkdir -p /workspace \
    && python -c "from app.utils.workspace_resolver import WorkspaceStore; WorkspaceStore().save_binding('benchmark@bayline.example', 'bayline', '/workspace')"
COPY driver.py /usr/local/lib/bayline-eigent-driver.py
COPY entrypoint.sh /usr/local/bin/bayline-eigent
ENTRYPOINT ["sh", "/usr/local/bin/bayline-eigent"]
