FROM python:3.8-slim@sha256:1d52838af602b4b5a831beb13a0e4d073280665ea7be7f69ce2382f29c5a613f
WORKDIR /opt/replay
COPY LICENSE LICENSE.APACHE2 LICENSE.MIT MANIFEST.in README.rst pyproject.toml setup.cfg setup.py ./
COPY trio/ ./trio/
RUN python -m pip install --no-cache-dir --only-binary :all: --no-deps \
    setuptools==75.3.2 wheel==0.45.1 \
    async-generator==1.10 attrs==21.4.0 cffi==1.17.1 cryptography==47.0.0 \
    exceptiongroup==1.3.2 hypothesis==6.91.0 idna==3.15 iniconfig==2.1.0 \
    jedi==0.18.2 outcome==1.3.0.post0 packaging==26.2 parso==0.8.7 \
    pluggy==1.5.0 py==1.11.0 pycparser==2.23 pyopenssl==26.2.0 \
    pytest==6.2.5 sniffio==1.3.1 sortedcontainers==2.4.0 toml==0.10.2 \
    trustme==1.1.0 typing-extensions==4.13.2
RUN --network=none python -m pip install \
    --no-cache-dir --only-binary :all: --no-deps --no-index --no-build-isolation . \
    && python -m pip check
ENV PYTHONPATH=/work HOME=/scratch
USER 65532:65532
