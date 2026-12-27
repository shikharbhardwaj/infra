FROM docker.io/library/python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

ENV NOVNC=1.7.0 NOVNC_SHA256=b1003a11b6e6e8d8f7f5e5586daae7f8ca651d8aee0aa155ff9ac841c48f52c6
RUN python -c "import sys, urllib.request as u; u.urlretrieve(sys.argv[1], 'novnc.tgz')" \
        "https://github.com/novnc/noVNC/archive/refs/tags/v$NOVNC.tar.gz" \
    && echo "$NOVNC_SHA256  novnc.tgz" | sha256sum -c - \
    && mkdir novnc \
    && tar xzf novnc.tgz -C novnc --strip-components=1 \
        "noVNC-$NOVNC/core" "noVNC-$NOVNC/vendor" "noVNC-$NOVNC/LICENSE.txt" \
    && rm novnc.tgz

COPY . ./

USER 65534:65534
CMD ["python", "server.py"]
