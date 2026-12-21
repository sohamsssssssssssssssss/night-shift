FROM python:3.12-slim
WORKDIR /opt/discovery
COPY --chown=65532:65532 . .
USER 65532:65532
ENV HOME=/tmp/nightshift-build
RUN python -m venv /tmp/nightshift-venv \
    && /tmp/nightshift-venv/bin/python -m pip install --no-cache-dir pytest '.[test,tests,testing]' \
    && for file in requirements.txt requirements-test.txt requirements-tests.txt tests/requirements.txt; do \
        if [ -f "$file" ]; then /tmp/nightshift-venv/bin/python -m pip install --no-cache-dir -r "$file" || exit 1; fi; \
    done
ENV PATH=/tmp/nightshift-venv/bin:$PATH PYTHONPATH=/work/src:/work HOME=/scratch
WORKDIR /work
