FROM python:3.12-slim

COPY requirements.txt /tmp/requirements.txt
RUN python -m pip install --no-cache-dir --require-hashes --only-binary :all: -r /tmp/requirements.txt

# The runner mounts the sample read-only and leaves the image user in effect.
USER 10001:10001
