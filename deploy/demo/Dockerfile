FROM ghcr.io/derrobin99/smart-drink-fridge:v1.13.1
RUN pip install --no-cache-dir gunicorn==27.0.1 reportlab \
    && apt-get update && apt-get install -y fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*
COPY *.py /app/
COPY routes /app/routes
COPY utils /app/utils
COPY templates /app/templates
COPY translations /app/translations
COPY static /app/static
COPY deploy/demo/app.py /demo/demo_app.py
USER 65532:65532
WORKDIR /demo
CMD ["gunicorn","--bind","unix:/socket/app.sock","--umask","0","--workers","1","--threads","4","--timeout","30","--worker-tmp-dir","/tmp","demo_app:app"]
