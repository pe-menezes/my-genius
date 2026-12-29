# The assistant's computer. What a person would have at hand, and one harness, free.
FROM node:22-trixie-slim
RUN apt-get update -qq && apt-get install -y -qq --no-install-recommends \
      ca-certificates curl ffmpeg fonts-liberation git jq poppler-utils python3 python3-pip python3-venv \
      ripgrep sqlite3 tzdata unzip xz-utils zip chromium \
    && rm -rf /var/lib/apt/lists/*
RUN npm install -g --no-fund --no-audit @anthropic-ai/claude-code
RUN useradd --create-home --uid 1001 --shell /bin/bash sol
COPY computer /opt/computer
COPY computer/mcp.json /etc/genius/mcp.json
USER sol
WORKDIR /home/sol
ENV DISABLE_AUTOUPDATER=1 CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1
CMD ["/opt/computer/start.sh"]
