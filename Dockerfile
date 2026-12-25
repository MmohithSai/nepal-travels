FROM python:3.13-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
RUN apt-get update && apt-get install -y --no-install-recommends gettext && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
RUN export SECRET_KEY=build RAZORPAY_KEY_ID=build CLIENT_IP_HEADER=HTTP_X_FORWARDED_FOR \
 && python manage.py collectstatic --noinput \
 && python manage.py compilemessages -v0
RUN useradd -m app && chown -R app /app
USER app
EXPOSE 8000
CMD ["gunicorn", "config.wsgi", "-b", "0.0.0.0:8000", "-w", "5", "--access-logfile", "-"]
