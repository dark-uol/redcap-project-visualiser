FROM php:8.5-cli
RUN docker-php-ext-install mysqli \
 && apt-get update && apt-get install -y --no-install-recommends faketime && rm -rf /var/lib/apt/lists/*
ENV TZ=UTC
