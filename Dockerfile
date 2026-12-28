FROM golang:1.25-bookworm AS build
WORKDIR /src
COPY go.mod fingerprint.go ./
COPY thirdparty/ thirdparty/
RUN CGO_ENABLED=0 go build -trimpath -ldflags="-s -w" -o /fingerprint .

FROM debian:bookworm-slim
RUN apt-get update && apt-get install -y --no-install-recommends python3 python3-numpy python3-paho-mqtt python3-pychromecast ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && install -d -o 10001 -g 10001 /data && touch /data/.initialized
WORKDIR /app
COPY --from=build /fingerprint bin/fingerprint
COPY thirdparty/signature/LICENSE LICENSE.signature
COPY app.py album.py ingest.py services.py listener.py home.py stream.py stats.py index.html stats.html ./
# Extraction on the host can leave root-owned image files unreadable by UID 10001.
RUN chmod 755 /app /app/bin /app/bin/fingerprint && chmod 644 *.py *.html LICENSE.signature
ENV STATE_DIRECTORY=/data DATABASE=/data/plays.sqlite PYTHONDONTWRITEBYTECODE=1
USER 10001:10001
RUN python3 app.py --help >/dev/null && python3 -c "import home, stream, zeroconf, paho.mqtt.client, pychromecast.controllers.dashcast" && test -r index.html && test -r stats.html && test -x bin/fingerprint
EXPOSE 8080
CMD ["python3", "-u", "app.py", "serve"]
