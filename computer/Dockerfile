# The assistant's computer. What a person would have at hand, and one harness, free.
FROM node:22-trixie-slim
RUN apt-get update -qq && apt-get install -y -qq --no-install-recommends \
      ca-certificates chromium curl ffmpeg file fonts-dejavu fonts-liberation fonts-noto-color-emoji git \
      imagemagick jq less libreoffice-calc-nogui libreoffice-impress-nogui libreoffice-writer-nogui \
      pandoc poppler-utils python3 python3-pip python3-venv qpdf ripgrep sqlite3 tesseract-ocr \
      tesseract-ocr-por tzdata unzip xz-utils zip \
    && rm -rf /var/lib/apt/lists/*
# Office files, PDFs and charts, and the program that hears. Its model comes from outside, in /models.
RUN pip install --no-cache-dir --break-system-packages --root-user-action=ignore \
      faster-whisper==1.2.1 matplotlib openpyxl pandas pillow pypdf python-docx python-pptx reportlab
RUN npm install -g --no-fund --no-audit @anthropic-ai/claude-code@2.1.356 playwright-core@1.65.2
# Whoever opens the browser, it goes out by the door and trusts it: `start.sh` writes that down.
RUN mkdir -p /etc/chromium/policies/managed \
    && ln -s /home/sol/.chromium.json /etc/chromium/policies/managed/genius.json
RUN useradd --create-home --uid 1001 --shell /bin/bash sol
COPY computer /opt/computer
USER sol
WORKDIR /home/sol
ENV DISABLE_AUTOUPDATER=1 CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1
CMD ["/opt/computer/start.sh"]
