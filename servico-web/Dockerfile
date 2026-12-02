FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app.py sync.py start.py ./

EXPOSE 5002
CMD ["python", "start.py"]
