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
