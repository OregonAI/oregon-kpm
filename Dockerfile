# MCP server for the oregon-kpm corpus (HTTP transport).
#
#   docker build -t oregon-kpm-mcp .
#   docker run -p 8000:8000 -e CORPUS_SEMANTIC_ENCODER_URL=http://<encoder>:8100 oregon-kpm-mcp
#
# The image holds the semantic index (built in stage 1 below) but no model: queries are
# encoded by the shared encoder named by CORPUS_SEMANTIC_ENCODER_URL, which must serve the
# model in _meta/corpus.yml. The serving image has no model2vec, so without that URL semantic
# queries cannot be encoded here.
#
# The corpus is baked in at build time; rebuild the image to pick up new commits. Mounting
# it instead was tried on executive-regulatory-frameworks and reverted the same day — it
# never shrank the image, and it made the FTS index shared mutable state between the
# deployer and the live container. See platform-deploy's README before repeating it.
#
# BUILD FROM A SHALLOW CLONE, not your working tree. `.git` cannot be excluded — it is a
# RUNTIME dependency, because the FTS cache key is `git rev-parse HEAD` plus a hash of
# `git status --porcelain`, and corpus_overview() shells out to `git log -1`. Without it
# repo_state() collapses to a constant and content changes are never picked up, silently.
#
#   git clone --depth 1 --branch main https://github.com/OregonAI/oregon-kpm build/
#   docker build -t oregon-kpm-mcp build/
#
# THE WORKING-TREE WARNING IS NOT BOILERPLATE FOR THIS CORPUS. `snapshot_policy: hash-only`
# keeps 789 source PDFs — 1.2 GB — out of the repository but NOT out of a developer's
# checkout after an ingest run. `COPY . .` does not consult .gitignore, so a build from a
# working tree would swallow all of it. .dockerignore excludes them regardless; measured,
# that is a 1.2 GB context reduced to 47 MB.

# STAGE 1 -- THE SEMANTIC INDEX (corpus-toolkit#256, oregon-kpm#105). The vector index is built
# HERE, from the content this image holds, so it cannot drift from it and nothing is built by
# hand, uploaded or mounted. Only /embeddings leaves this stage: the fetched model (~131 MB)
# and model2vec (the `semantic-build` extra) stay behind, because queries are encoded at run
# time by the shared encoder (set CORPUS_SEMANTIC_ENCODER_URL when you run the image).
FROM python:3.12-slim AS embeddings
RUN apt-get update && apt-get install -y --no-install-recommends git && \
    rm -rf /var/lib/apt/lists/*
WORKDIR /repo
# THE ONE TOOLKIT PIN IS requirements.txt. This step reads its `corpus-toolkit...` line and
# swaps the extras for [semantic-build], so the build stage installs the very ref the image
# serves with and a release moves ONE file. Never write a version here: the org Renovate
# preset moves requirements*.txt and workflows, not a Dockerfile, so a literal tag here would
# be left behind by the next release (tests/test_image_embeddings.py fails if one appears).
COPY requirements.txt .
RUN pip install --no-cache-dir "$(sed -n 's/^\(corpus-toolkit\)\[[^]]*\] @/\1[semantic-build] @/p' requirements.txt)"
# The fetch needs only corpus.yml and the manifest, so it stays cached until one of them
# changes (otherwise ~131 MB from huggingface.co on every content change). It checks every
# file against the manifest's sha256 at the commit corpus.yml names.
COPY _meta/corpus.yml _meta/semantic-model.manifest.json _meta/
RUN corpus-fetch-semantic-model --dest /model
COPY . .
# The index goes OUTSIDE the repo tree: one inside it that .gitignore does not list would make
# `git status` dirty, which rebuilds fts.db on every start and voids the content record.
RUN corpus-build-semantic-index --config _meta/corpus.yml --model-path /model --out /embeddings

# STAGE 2 -- THE SERVING IMAGE.
FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends git && \
    rm -rf /var/lib/apt/lists/*
WORKDIR /repo
# Deps BEFORE content, so a content-only change does not re-run pip.
#
# requirements.txt ONLY — never requirements-build.txt. That file pulls PaddleOCR and its
# Paddle runtime, hundreds of MB of wheels used solely to corroborate OCR at ingest time.
# The server never OCRs anything: six documents were OCR'd once, the text is committed, and
# `text_source: ocr` records how it got there. Same split oregon-budget makes for its
# Parquet stack.
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
# The index, and ONLY the index, from stage 1 (never /model, never /repo).
COPY --from=embeddings /embeddings /embeddings
ENV CORPUS_EMBEDDINGS_DIR=/embeddings CORPUS_SEMANTIC_DIR=/embeddings
# Pre-build the FTS index so the first request is instant.
#
# 869 documents, so this is seconds rather than the 8-minute rebuild that shaped ERF's
# deployment. The step earns its place for the OTHER reason: it fails the BUILD if content
# is missing, rather than shipping an image that starts fine, reports healthy, and answers
# nothing.
# The build also fails unless the copied index covers exactly the documents this image holds
# (corpus-template#55): an index of another content state would answer from the wrong corpus.
RUN python3 -c "\
import json; \
from corpus_toolkit import config as config_mod, index; \
n = json.load(open('/embeddings/meta.json'))['n_documents']; \
m = index.build_index(config_mod.load('_meta/corpus.yml'))['n_documents']; \
assert n == m, f'embeddings index covers {n} documents, the corpus has {m}'" \
 && python3 -c "\
from corpus_toolkit import config as config_mod; \
from corpus_toolkit.mcp.framework import CorpusFramework; \
CorpusFramework(config_mod.load('_meta/corpus.yml')).ensure_index()" \
 && python3 -c "import corpus_toolkit.mcp.server" \
 && corpus-mcp-serve --help >/dev/null
# Document floor for `GET <path>/healthz` (corpus-toolkit#228): below it the server reports
# unhealthy and a new image is not rolled out. When a change adds or removes documents on
# purpose, move the floor in the same PR.
ENV MIN_DOCS=770

EXPOSE 8000

# --path and --public-hostname both matter behind the tunnel and are easy to omit:
#   * A Cloudflare Tunnel matches on path but does NOT strip it. Routing /oregon-kpm here
#     forwards the whole path, so the server must mount at that same prefix or every
#     request 404s.
#   * Without --public-hostname the SDK's DNS-rebinding guard rejects the forwarded Host
#     header with 421 Invalid Host header.
# Override either at `docker run` for a different hostname or a dedicated-host deployment
# (in which case pass --path /mcp).
CMD ["corpus-mcp-serve", "--config", "_meta/corpus.yml", "--http", \
     "--host", "0.0.0.0", "--port", "8000", \
     "--path", "/oregon-kpm/mcp", \
     "--public-hostname", "oregonai.morficflux.com"]
