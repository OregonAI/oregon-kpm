"""Seam: how the semantic index gets into the image (corpus-toolkit#256, oregon-kpm#105).

The index is built in a first Dockerfile stage from the content the image holds, with the pinned
static model, and the final stage takes ONLY `/embeddings` from it. Queries are encoded by the
shared encoder at run time, so the final image holds neither the model nor `model2vec`.

What these tests catch: a Dockerfile that drops the build stage, copies the model or the build
tree into the serving image, drops the document-count check, names a toolkit version of its own
(a second pin site the automated pin PR does not move), or a manifest that disagrees with
`corpus.yml`. What they do not catch: anything docker itself does; they read the Dockerfile as
text and never build it.
"""
import json
import re
import subprocess
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
MODEL = "minishlab/potion-retrieval-32M"
REVISION = "6fc8051fab2a1e0ee76689cf08c853792ac285e7"


def logical_lines(text: str) -> list[str]:
    out, cur = [], ""
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        cur += line[:-1].rstrip() + " " if line.endswith("\\") else line
        if not line.endswith("\\"):
            out.append(cur.strip())
            cur = ""
    return out


def stages() -> list[dict]:
    st: list[dict] = []
    for line in logical_lines((ROOT / "Dockerfile").read_text(encoding="utf-8")):
        if line.upper().startswith("FROM "):
            st.append({"from": line, "lines": []})
        else:
            st[-1]["lines"].append(line)
    return st


def plugins() -> dict:
    return yaml.safe_load((ROOT / "_meta" / "corpus.yml").read_text(encoding="utf-8"))["plugins"]


def test_corpus_yml_names_the_static_model_under_plugins():
    p = plugins()  # the toolkit reads these keys from `plugins:`, nowhere else
    assert p["semantic_search_module"] == "corpus_toolkit.semantic.search"
    assert p["semantic_backend"] == "model2vec"
    assert p["semantic_model"] == MODEL
    assert p["semantic_model_revision"] == REVISION


def test_manifest_agrees_with_corpus_yml():
    manifest = json.loads((ROOT / "_meta" / "semantic-model.manifest.json").read_text(encoding="utf-8"))
    p = plugins()
    assert manifest["model"] == p["semantic_model"]
    assert manifest["revision"] == p["semantic_model_revision"]
    assert sorted(manifest["files"]) == [
        "config.json", "model.safetensors", "modules.json", "tokenizer.json", "tokenizer_config.json"]
    for name, entry in manifest["files"].items():
        assert re.fullmatch(r"[0-9a-f]{64}", entry["sha256"]), name
        assert entry["size"] > 0, name


def test_the_index_is_built_in_its_own_stage_from_the_pinned_model():
    first = stages()[0]
    assert re.search(r"\bAS embeddings$", first["from"], re.I), first["from"]
    lines = first["lines"]
    assert any(re.search(r"corpus-fetch-semantic-model\b.*--dest /model", l) for l in lines)
    build = [l for l in lines if "corpus-build-semantic-index" in l]
    assert len(build) == 1, build
    assert "--config _meta/corpus.yml" in build[0]
    assert "--model-path /model" in build[0]
    assert "--out /embeddings" in build[0]
    # the model is fetched before the whole tree is copied, so a content change does not refetch it
    fetch_at = next(i for i, l in enumerate(lines) if "corpus-fetch-semantic-model" in l)
    copy_all_at = next(i for i, l in enumerate(lines) if l == "COPY . .")
    assert fetch_at < copy_all_at
    assert any("semantic-model.manifest.json" in l for l in lines[:fetch_at]), "manifest copied before the fetch"


def test_the_final_image_takes_only_the_index_from_the_build_stage():
    st = stages()
    assert len(st) == 2
    final = st[-1]["lines"]
    from_build = [l for l in final if re.match(r"COPY\s+--from=", l)]
    assert from_build == ["COPY --from=embeddings /embeddings /embeddings"], from_build
    env = " ".join(l for l in final if l.startswith("ENV "))
    assert "CORPUS_EMBEDDINGS_DIR=/embeddings" in env
    assert "CORPUS_SEMANTIC_DIR=/embeddings" in env
    # neither the model nor the build extra reaches the serving image
    body = "\n".join(final)
    assert "semantic-build" not in body and "model2vec" not in body
    assert "corpus-fetch-semantic-model" not in body
    assert not re.search(r"(^|\s)/model(\s|$)", body)


def test_the_build_fails_unless_the_index_covers_every_document():
    body = "\n".join(stages()[-1]["lines"])
    assert "/embeddings/meta.json" in body
    assert "n_documents" in body
    assert "build_index" in body
    assert re.search(r"assert\s+n\s*==\s*m", body)


def test_the_fts_step_the_floor_and_the_serving_command_remain():
    final = stages()[-1]["lines"]
    body = "\n".join(final)
    assert "ensure_index()" in body
    assert "import corpus_toolkit.mcp.server" in body
    assert "corpus-mcp-serve --help" in body
    assert "pip install --no-cache-dir -r requirements.txt" in body
    assert any(l.startswith("ENV MIN_DOCS=") for l in final)
    assert any(l.startswith("CMD ") and "/oregon-kpm/mcp" in l for l in final)


def test_the_build_stage_installs_the_toolkit_from_requirements_txt_not_a_second_pin():
    text = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    code = "\n".join(logical_lines(text))
    # a toolkit tag written in the Dockerfile would be a second pin site the pin PR does not move
    assert not re.search(r"@v\d+\.\d+", code), "the Dockerfile names a toolkit version"
    assert not re.search(r"OregonAI/corpus-toolkit@", code)
    build_stage = stages()[0]["lines"]
    assert "COPY requirements.txt ." in build_stage
    install = [l for l in build_stage if "pip install" in l and "semantic-build" in l]
    assert len(install) == 1, install
    assert "requirements.txt" in install[0]
    req = (ROOT / "requirements.txt").read_text(encoding="utf-8")
    assert len(re.findall(r"^corpus-toolkit\[[^\]]*\] @ git\+\S+@v\d+\.\d+\.\d+\s*$", req, re.M)) == 1


def test_the_build_stage_install_line_extracts_the_ref_requirements_txt_holds():
    """Run the shell fragment the Dockerfile uses against the real requirements.txt."""
    install = next(l for l in stages()[0]["lines"] if "semantic-build" in l and "pip install" in l)
    probe = install.removeprefix("RUN ").replace("pip install --no-cache-dir", "printf %s")
    assert probe != install.removeprefix("RUN ")
    out = subprocess.run(["bash", "-c", probe], cwd=ROOT, capture_output=True, text=True, check=True).stdout
    req = (ROOT / "requirements.txt").read_text(encoding="utf-8")
    ref = re.search(r"^corpus-toolkit\[[^\]]*\] @ (\S+)$", req, re.M).group(1)
    assert out == f"corpus-toolkit[semantic-build] @ {ref}", out


def test_gitignore_and_dockerignore_keep_a_local_index_out():
    """A local index at _meta/embeddings must not dirty `git status --porcelain` (half of the FTS
    cache key) and must not be copied into the image, which builds its own."""
    git = [ln.strip() for ln in (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()]
    docker = [ln.strip() for ln in (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()]
    assert "_meta/embeddings/" in git
    assert "_meta/embeddings/" in docker
