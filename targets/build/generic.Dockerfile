FROM python:3.12-slim
WORKDIR /opt/discovery
COPY --chown=65532:65532 . .
COPY --from=discovery_tools generic-install.sh /usr/local/bin/generic-install.sh
RUN chown 65532:65532 /opt/discovery && mkdir -p /tmp/nightshift-build \
    && chown 65532:65532 /tmp/nightshift-build
USER 65532:65532
ENV HOME=/tmp/nightshift-build SETUPTOOLS_SCM_PRETEND_VERSION=0.0.0
RUN python -m venv /tmp/nightshift-venv && sh /usr/local/bin/generic-install.sh
ENV PATH=/tmp/nightshift-venv/bin:$PATH PYTHONPATH=/work/src:/work HOME=/scratch
WORKDIR /work
