FROM python:3.12-slim
RUN pip install --no-cache-dir 'Radicale==3.9.1'
COPY config /etc/radicale/config
CMD ["python", "-m", "radicale", "--config", "/etc/radicale/config"]
