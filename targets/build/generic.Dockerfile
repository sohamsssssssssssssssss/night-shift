# syntax=docker/dockerfile:1
FROM python:3.12-slim
RUN mkdir -p /tmp/nightshift-build && chown 65532:65532 /tmp/nightshift-build
ENV HOME=/tmp/nightshift-build SETUPTOOLS_SCM_PRETEND_VERSION=0.0.0
# Packaging backends may write into the snapshot; mount changes are discarded.
RUN --mount=type=bind,source=.,target=/src,rw \
    --mount=type=bind,from=nightshift,source=generic-install.sh,target=/opt/generic-install.sh \
    chown -hR 65532:65532 /src && cd /src \
    && setpriv --reuid=65532 --regid=65532 --clear-groups --no-new-privs \
       sh -c 'python -m venv /tmp/nightshift-venv && sh /opt/generic-install.sh'
USER 65532:65532
ENV PATH=/tmp/nightshift-venv/bin:$PATH PYTHONPATH=/work/src:/work HOME=/scratch
WORKDIR /work
