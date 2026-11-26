FROM python:3.12-slim-trixie
RUN pip install --no-cache-dir flagsmith==6.7.0
COPY app.py /app.py
CMD ["python", "-u", "/app.py"]
