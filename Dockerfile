# Use the official lightweight Python image.
# https://hub.docker.com/_/python
FROM python:3.11-slim

# Allow statements and log messages to immediately appear in the Knative logs
ENV PYTHONUNBUFFERED=True

# Copy local code to the container image.
ENV APP_HOME=/app
WORKDIR $APP_HOME
COPY . .

# Install this repository's own package (not the published one), so the image runs the code that is here.
RUN pip install --no-cache-dir ./src

EXPOSE 8080

# STRICT=1 refuses writes the device would refuse. PROFILE picks another interface (see src/package/motu_server/profiles).
ENV PROFILE=studio-1248
CMD ["python", "run", "--no-register"]