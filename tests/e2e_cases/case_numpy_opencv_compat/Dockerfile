FROM python:3.11-slim-bookworm AS packages
WORKDIR /wheels
COPY wheels.lock *.whl ./
RUN set -eu; while read -r pin digest; do \
        echo "$pin $digest" > /tmp/package.txt; \
        python -m pip install --no-index --no-cache-dir --no-deps --no-compile \
            --require-hashes --only-binary=:all: --find-links=. \
            --target "/opt/packages/$pin" -r /tmp/package.txt; \
    done < wheels.lock

FROM python:3.11-slim-bookworm
COPY --from=packages /opt/packages /opt/packages
LABEL io.reproagent.image="true" \
      io.reproagent.capabilities='{"isolated_pins":["numpy==2.0.0","numpy==1.26.4","opencv-python-headless==4.9.0.80","opencv-python-headless==4.10.0.84"]}'
