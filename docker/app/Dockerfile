# syntax=docker/dockerfile:1
# Corpus-KB application server image (compose `app` profile; linux/amd64 NAS).
#
# Base is pinned to python:3.11-slim-bookworm (Debian 12) for the same reason
# the Postgres image pins postgres:17-bookworm: reproducible apt resolution on
# Synology Container Manager and any linux/amd64 Docker host.
#
# Build context is the repo ROOT (compose.yaml sets `context: .`); the
# per-Dockerfile ignore file (Dockerfile.dockerignore) keeps the context to
# the packaging minimum.
#
# PREREQUISITE: the built SPA must exist at src/corpus_kb/ui_dist/ BEFORE
# this build (ui_dist/ is gitignored, so a fresh checkout cannot ship it).
# CI runs `poe ui-build` ahead of the docker smoke; on a NAS run
#   pnpm -C ui_src install && pnpm -C ui_src build
# once first (Node is a build-time tool only). The wheel self-check below
# fails the build when the dist is missing — a UI-less image is never
# produced silently.
#
# FEATURE EXTRAS (issue #632): the install below adds the `ml`,
# `topics`, `classify`, and `otel` extras on top of the base wheel.
# GLiNER extraction, the BERTopic toolkit, the sklearn classification
# head, and real OpenTelemetry tracing then all work in the container.
# The extras grow the image by roughly 3-4 GB (torch and the BERTopic
# stack resolve from PyPI). First model use downloads the GLiNER
# weights (~4 GB) from Hugging Face at runtime. They land in the
# appuser cache (/home/appuser/.cache/huggingface); plan disk for both.
#
# LATE CHUNKING (issue #677 note): the topics extra pulls bertopic, which
# ships sentence-transformers, so the latechunk import probe passes here
# even though the latechunk extra is not installed. With the shipped
# default model (qwen3-embedding:4b) the first document ingest therefore
# downloads the HF twin (Qwen/Qwen3-Embedding-4B, ~8 GB) at runtime into
# the same appuser cache; without outbound network the run degrades to
# pooled embeddings with zero vectors (honest `degraded: true`).
#
# Runtime shape:
#   - installs the built wheel (UI dist + packaged config + migrations ship
#     as package data; the wheel self-check below fails the build otherwise)
#   - resolves the `ml`, `topics`, `classify`, and `otel` feature extras
#     beside it (issue #632; the extras self-check below fails the build
#     when any of them cannot import)
#   - runs as a non-root user; the JSON-RPC socket lands in /tmp
#   - entrypoint waits for Postgres, runs migrations, then serves HTTP
#     on 0.0.0.0:${CORPUS_KB_PORT:-8010}

FROM python:3.11-slim-bookworm@sha256:239247b4474bd06f64928957080b8b3f0e6b889288c1d1c9cbe77ad489628254 AS builder

WORKDIR /build

COPY pyproject.toml README.md LICENSE ./
COPY src/ ./src/

# --no-deps: only this package's wheel is built here; the runtime stage
# resolves the dependencies from PyPI when it installs the wheel.
# The pip download cache rides a BuildKit cache mount, so it survives
# rebuilds and never lands in an image layer.
RUN --mount=type=cache,target=/root/.cache/pip \
    pip wheel --no-deps --wheel-dir /wheels .

# Wheel self-check (zero-drift: the built UI dist, the packaged config,
# the base schema, and the migrations must all ride along; a bare wheel
# means a broken NAS deploy with no UI, no schema, and a silent no-op
# `corpus-kb migrate`). 004/005 are pinned because they create the AGE
# graph and the PostgresML bindings; the glob count catches a package-data
# regression that drops every migration. Plain python -c keeps this
# working on any BuildKit frontend.
RUN python -c "import glob, sys, zipfile; \
names = zipfile.ZipFile(glob.glob('/wheels/corpus_kb-*.whl')[0]).namelist(); \
required = ('corpus_kb/ui_dist/index.html', 'corpus_kb/config.yaml', 'corpus_kb/config/ontology.yaml', 'corpus_kb/storage/schema.sql', 'corpus_kb/migrations/004_enable_age.sql', 'corpus_kb/migrations/005_enable_pgml.sql'); \
migrations = [n for n in names if n.startswith('corpus_kb/migrations/') and n.endswith('.sql')]; \
templates = [n for n in names if n.startswith('corpus_kb/config/claim_templates/') and n.endswith('.yaml')]; \
missing = [p for p in required if p not in names] + ([] if migrations else ['corpus_kb/migrations/*.sql']) + ([] if templates else ['corpus_kb/config/claim_templates/*.yaml']); \
sys.exit('wheel is missing: ' + ', '.join(missing)) if missing else print('wheel self-check ok: ui_dist + config + ontology + %d claim templates + schema.sql + %d migration files' % (len(templates), len(migrations)))"

FROM python:3.11-slim-bookworm@sha256:239247b4474bd06f64928957080b8b3f0e6b889288c1d1c9cbe77ad489628254

# No PIP_NO_CACHE_DIR here: the install below uses a BuildKit cache mount.
# The mount keeps downloaded wheels between rebuilds and keeps them OUT of
# the image layers, so the shipped image stays as slim as before.
ENV PYTHONUNBUFFERED=1

# libmagic1: the `magic` module behind unstructured partitioning loads it on
# Debian (the CI Windows equivalent is python-magic-bin). No git, no curl:
# the healthcheck and entrypoint use python only.
# libgomp1 (issue #632): the feature extras ship OpenMP-linked wheels
# (sklearn, hdbscan, torch). Slim images lack the OpenMP runtime, and
# imports fail without it.
RUN apt-get update \
 && apt-get install -y --no-install-recommends libmagic1 libgomp1 \
 && rm -rf /var/lib/apt/lists/*

COPY --from=builder /wheels /wheels

# One pass installs the wheel AND the feature extras (issue #632): the
# local wheel satisfies the corpus-kb requirement, so pip never fetches
# corpus-kb from PyPI. Only the extras' dependencies resolve from PyPI.
# The glob keeps the build working across version bumps (the wheel
# filename embeds the version).
# torch<2.16 caps the floating resolution: torch 2.16 removed
# torch.jit.script, and transformers' deberta_v2 module imports it at
# module load through gliner. Without the cap the self-check below fails
# with "module 'torch.jit' has no attribute 'script'" (run 51024323448).
RUN --mount=type=cache,target=/root/.cache/pip \
    pip install /wheels/corpus_kb-*.whl "corpus-kb[ml,parse,topics,classify,otel,postgres,pptx,slides,refi-qda]" "torch<2.16" \
 && rm -rf /wheels

# Extras self-check: every feature extra must import, or the build
# fails. gliner and gliner2 cover `ml`; bertopic covers `topics`;
# sklearn covers `classify`; the OpenTelemetry SDK, the OTLP HTTP
# exporter, and the OpenInference conventions cover `otel`. gliner pulls
# torch, so this check also proves the whole torch runtime stack imports.
RUN python -c "import gliner, gliner2, bertopic, sklearn, \
opentelemetry.sdk, opentelemetry.exporter.otlp.proto.http, \
openinference.semconv; \
print('extras self-check ok: ml + topics + classify + otel')"

# Non-root by default (Synology security hygiene). UID is fixed so a bind
# mount stays predictable; the home dir holds nothing durable (state lives
# in Postgres).
RUN useradd --create-home --uid 10001 --shell /usr/sbin/nologin appuser

COPY --chmod=755 docker/app/entrypoint.sh /usr/local/bin/entrypoint.sh

USER appuser
WORKDIR /home/appuser

EXPOSE 8010

ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
