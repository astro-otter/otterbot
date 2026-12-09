# otterbot: run as a Kubernetes CronJob (see otter-docker's Helm chart)
FROM python:3.12-slim

RUN apt-get update && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/*

# The provenance schema field is on otter dev; not yet on main or in a PyPI release.
ARG OTTER_REF=dev
RUN pip install --no-cache-dir "astro-otter @ git+https://github.com/astro-otter/otter@${OTTER_REF}"

WORKDIR /opt/otterbot
COPY pyproject.toml README.md ./
COPY otterbot ./otterbot
RUN pip install --no-cache-dir .

# unprivileged user; downloads and caches go to the work dir (an emptyDir)
RUN useradd --uid 1001 --create-home otterbot
USER 1001
ENV OTTERBOT_WORK_DIR=/work HOME=/work
WORKDIR /work

ENTRYPOINT ["python", "-m", "otterbot"]
CMD ["run"]
