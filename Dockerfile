FROM python:3.11-slim

WORKDIR /app

COPY btc_realtime_agent.py /app/

RUN pip install requests

CMD ["python", "btc_realtime_agent.py"]
