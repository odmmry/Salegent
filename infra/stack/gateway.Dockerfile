FROM python:3.12-slim
WORKDIR /srv
COPY gateway/server.py gateway/
CMD ["python","gateway/server.py"]
