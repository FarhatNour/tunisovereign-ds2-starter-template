FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
EXPOSE 8000 8501 50051
# Each compose service overrides this command; default = the Django API.
WORKDIR /app/backend
CMD ["python", "manage.py", "runserver", "0.0.0.0:8000", "--noreload"]
