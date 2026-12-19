FROM python:3.8-slim@sha256:1d52838af602b4b5a831beb13a0e4d073280665ea7be7f69ce2382f29c5a613f
WORKDIR /opt/replay
COPY LICENSE LICENSE.APACHE2 LICENSE.MIT MANIFEST.in README.rst pyproject.toml setup.cfg setup.py ./
COPY trio/ ./trio/
RUN python -m pip install --no-cache-dir . 'pytest==6.2.5' 'attrs<22' 'jedi<0.19' trustme pyopenssl 'hypothesis<7'
ENV PYTHONPATH=/work
