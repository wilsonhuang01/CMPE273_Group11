FROM python:3.11-slim-bookworm@sha256:ef56ae98435cc40d8a27020b0b32a9941515acd5840f0fba34858bb34dd362d1 AS builder
# Optional extras baked into the image: "bedrock" lets agent services call Amazon Bedrock,
# "postgres" lets the coordinator use Amazon RDS and "web" runs the browser frontend.
ARG PACKAGE_EXTRAS=bedrock,postgres,web
WORKDIR /build
COPY pyproject.toml README.md constraints.txt ./
COPY src/ src/
ENV PIP_CONSTRAINT=/build/constraints.txt
RUN python -m pip wheel --no-cache-dir --wheel-dir /wheels -c constraints.txt ".[${PACKAGE_EXTRAS}]"
# RDS CA bundle for sslmode=verify-full (action R/T). A changed bundle fails the build
# until RDS_CA_SHA256 is updated deliberately.
ARG RDS_CA_URL=https://truststore.pki.rds.amazonaws.com/global/global-bundle.pem
ARG RDS_CA_SHA256=90a6f1a7978a1b1b096dca6c57511ca48d3b8cf052f8e704baf358f34ea2f21b
RUN python -c "import hashlib, sys, urllib.request; \
data = urllib.request.urlopen(sys.argv[1], timeout=60).read(); \
assert hashlib.sha256(data).hexdigest() == sys.argv[2], 'RDS CA bundle checksum changed'; \
open('/build/rds-global-bundle.pem', 'wb').write(data)" "$RDS_CA_URL" "$RDS_CA_SHA256"

FROM python:3.11-slim-bookworm@sha256:ef56ae98435cc40d8a27020b0b32a9941515acd5840f0fba34858bb34dd362d1
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
RUN apt-get update && apt-get install --yes --no-install-recommends openssl \
    && rm -rf /var/lib/apt/lists/*
RUN groupadd --gid 10001 optimizer \
    && useradd --uid 10001 --gid optimizer --no-create-home optimizer \
    && groupadd --gid 10002 agent \
    && useradd --uid 10002 --gid agent --no-create-home agent \
    && mkdir -p /var/lib/compiler-optimizer /var/lib/compiler-agent /agent-ca \
    && chown optimizer:optimizer /var/lib/compiler-optimizer \
    && chown agent:agent /var/lib/compiler-agent /agent-ca
# The wheels stay in the image: EC2 worker hosts (action U) install the same release
# natively from /opt/wheels, so they run exactly this build without a separate artifact.
COPY --from=builder /wheels /opt/wheels
COPY --from=builder /build/rds-global-bundle.pem /etc/ssl/certs/rds-global-bundle.pem
# Bundled example programs for the web frontend (python -m compiler_optimizer.web).
COPY examples/ /opt/compiler-optimizer/examples/
ENV WEB_EXAMPLES_DIRECTORY=/opt/compiler-optimizer/examples
RUN python -m pip install --no-cache-dir --no-index /opt/wheels/*.whl
USER 10001:10001
WORKDIR /app
EXPOSE 8080 50051
ENTRYPOINT ["python", "-m", "compiler_optimizer.runtime"]
# Release provenance (action S), last so local builds keep their layer cache.
ARG RELEASE_VERSION=dev
ARG SOURCE_REVISION=unknown
ARG BUILD_MODE=local
LABEL org.opencontainers.image.version="${RELEASE_VERSION}" \
      org.opencontainers.image.revision="${SOURCE_REVISION}" \
      org.opencontainers.image.source="https://github.com/wilsonhuang01/CMPE273_Group11" \
      compiler-optimizer.build-mode="${BUILD_MODE}"
