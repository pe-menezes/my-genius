# The browser that the person takes in their hand: a screen, a window manager and a plain Chromium. It has no
# network. Its way out is a door of the service, and what is typed in it never enters the assistant's computer.
FROM python:3.14-slim
ENV PLAYWRIGHT_BROWSERS_PATH=/opt/browsers
RUN apt-get update -qq && apt-get install -y -qq --no-install-recommends \
      libatomic1 matchbox-window-manager tigervnc-standalone-server x11-xkb-utils x11-utils \
    && pip install --no-cache-dir playwright==1.65.0 publicsuffixlist==1.1.2.20261224 \
    && playwright install --with-deps --no-shell chromium \
    && rm -rf /var/lib/apt/lists/*
COPY window/window.py /opt/window/window.py
RUN useradd --create-home --uid 1002 window && mkdir -p /profile && chown window /profile
USER window
CMD ["python3", "-u", "/opt/window/window.py"]
