FROM python:3.12-slim
WORKDIR /srv
COPY .tools/stack-deps.txt /tmp/requirements.txt
RUN pip install --no-cache-dir --require-hashes -r /tmp/requirements.txt
ENV PYTHONPATH=/srv/agent PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY agent/app agent/app
COPY samples samples
COPY .tools/models/bge-small-zh-v1.5/ .tools/models/bge-small-zh-v1.5/
