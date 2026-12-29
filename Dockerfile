FROM python:3.11-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
COPY pyproject.toml .
RUN python -c 'import tomllib,subprocess; subprocess.check_call(["pip","install","--no-cache-dir",*tomllib.load(open("pyproject.toml","rb"))["project"]["dependencies"]])'
COPY src src
COPY config config
COPY examples/requests.json examples/requests.json
RUN pip install --no-deps . && mkdir /state /lab && chown 10001 /state /lab
USER 10001
