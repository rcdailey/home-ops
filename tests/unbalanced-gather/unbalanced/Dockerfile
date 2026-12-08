# Unbalanced (an Unraid plugin) running against a fake Unraid array; see mock.py.
FROM docker.io/library/python:3.15.2-slim

# Keep in step with EXPECTED_UNBALANCED_VERSION in the gather job.
ARG UNBALANCED_VERSION=2026.11.07
ARG RELEASES=https://github.com/jbrodriguez/unbalance/releases/download

RUN apt-get update \
    && apt-get install --yes --no-install-recommends ca-certificates curl rsync \
    && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir PyYAML==6.0.4 \
    && mkdir -p /usr/local/emhttp/plugins \
    && curl -fsSL "$RELEASES/$UNBALANCED_VERSION/unbalanced-$UNBALANCED_VERSION.tgz" \
    | tar -xz -C /usr/local/emhttp/plugins

COPY mock.py /usr/local/bin/mock

ENTRYPOINT ["python", "/usr/local/bin/mock"]
CMD ["start"]
