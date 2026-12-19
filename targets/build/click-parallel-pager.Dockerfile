FROM python:3.12-slim@sha256:d348349087e79cfc52b4a3eda389c62ff9cee8f71f01cafb9e0f4e3e7eb70c14
WORKDIR /opt/replay
COPY LICENSE.txt README.md pyproject.toml ./
COPY src/click/ ./src/click/
RUN python -m pip install --no-cache-dir --only-binary :all: --no-deps \
    flit-core==3.12.0 execnet==2.1.2 iniconfig==2.3.1 packaging==26.4 \
    pluggy==1.7.0 pygments==2.21.0 pytest==9.2.0 \
    pytest-randomly==3.16.0 pytest-xdist==3.8.0
RUN --network=none python -m pip install \
    --no-cache-dir --only-binary :all: --no-deps --no-index --no-build-isolation . \
    && python -m pip check
ENV PYTHONPATH=/work/src HOME=/scratch
ENV PYTEST_ADDOPTS="-n 4"
USER 65532:65532
