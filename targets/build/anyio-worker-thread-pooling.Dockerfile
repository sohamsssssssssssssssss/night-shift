FROM python:3.9-slim@sha256:2d97f6910b16bd338d3060f261f53f144965f755599aab1acda1e13cf1731b1b
WORKDIR /opt/replay
COPY LICENSE README.rst pyproject.toml setup.cfg setup.py ./
COPY src/anyio/ ./src/anyio/
RUN python -m pip install --no-cache-dir --only-binary :all: --no-deps \
    setuptools==75.3.2 setuptools-scm==8.3.1 wheel==0.45.1 \
    importlib-metadata==8.7.0 zipp==3.23.0 \
    async-generator==1.10 attrs==26.1.0 cffi==2.0.0 coverage==7.10.7 \
    cryptography==51.0.1 exceptiongroup==1.3.2 hypothesis==6.141.1 \
    idna==3.20 iniconfig==2.1.0 outcome==1.3.0.post0 packaging==26.3 \
    pluggy==1.6.0 py==1.11.0 pycparser==2.23 pytest==6.2.5 \
    sniffio==1.3.1 sortedcontainers==2.4.0 toml==0.10.2 tomli==2.5.0 \
    trio==0.19.0 trustme==1.2.1 typing-extensions==4.16.0 uvloop==0.16.0
RUN --network=none SETUPTOOLS_SCM_PRETEND_VERSION=3.1.0 python -m pip install \
    --no-cache-dir --only-binary :all: --no-deps --no-index --no-build-isolation . \
    && python -m pip check
ENV PYTHONPATH=/work/src HOME=/scratch
USER 65532:65532
