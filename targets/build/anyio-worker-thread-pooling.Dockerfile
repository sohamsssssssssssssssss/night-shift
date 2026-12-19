FROM python:3.9-slim@sha256:2d97f6910b16bd338d3060f261f53f144965f755599aab1acda1e13cf1731b1b
WORKDIR /opt/replay
COPY LICENSE README.rst pyproject.toml setup.cfg setup.py ./
COPY src/anyio/ ./src/anyio/
RUN SETUPTOOLS_SCM_PRETEND_VERSION=3.1.0 python -m pip install --no-cache-dir '.[test,trio]' 'pytest<7' 'trio==0.19.0' 'uvloop<0.17'
ENV PYTHONPATH=/work/src
