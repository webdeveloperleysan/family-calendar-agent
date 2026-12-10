FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY agent_bot.py bot.py ./
ENV PYTHONUNBUFFERED=1
ENV TZ=Europe/Berlin
CMD ["python", "agent_bot.py"]
