from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any

import chromadb
from chromadb.api.types import Documents, EmbeddingFunction, Embeddings
from sklearn.feature_extraction.text import HashingVectorizer
from sklearn.preprocessing import normalize

ROOT_DIR = Path(__file__).resolve().parent.parent
SKILLS_DIR = ROOT_DIR / "doc" / ".agents" / "skills"
RAG_PERSIST_DIR = ROOT_DIR / "database" / "skills_rag"
HASH_STAMP_FILE = RAG_PERSIST_DIR / ".skills_sha256"
COLLECTION_NAME = "email_agent_skills"


class OfflineSkillEmbeddingFunction(EmbeddingFunction[Documents]):
    """Deterministic, zero-download 512-dim L2-normalized n-gram embedding for ChromaDB."""

    def __init__(self) -> None:
        self._vec = HashingVectorizer(
            n_features=512,
            alternate_sign=False,
            analyzer="char_wb",
            ngram_range=(2, 4),
            lowercase=True,
        )

    def __call__(self, input: Documents) -> Embeddings:
        if not input:
            return []
        mat = self._vec.transform(list(input))
        normed = normalize(mat, norm="l2").toarray()
        return normed.tolist()


def _collect_skill_files() -> list[tuple[str, Path]]:
    """Return (skill_name, file_path) pairs for markdown skill & reference files."""
    if not SKILLS_DIR.is_dir():
        return []

    files: list[tuple[str, Path]] = []
    for skill_dir in sorted(SKILLS_DIR.iterdir()):
        if not skill_dir.is_dir():
            continue
        skill_name = skill_dir.name
        for md_path in sorted(skill_dir.rglob("*.md")):
            # Skip test fixture markdown files
            if "tests" in md_path.parts or "evals" in md_path.parts:
                continue
            files.append((skill_name, md_path))
    return files


def _compute_corpus_hash(files: list[tuple[str, Path]]) -> str:
    h = hashlib.sha256()
    for skill_name, path in files:
        h.update(skill_name.encode("utf-8"))
        h.update(str(path.relative_to(SKILLS_DIR)).encode("utf-8"))
        h.update(path.read_bytes())
    return h.hexdigest()


def _chunk_markdown(text: str, max_chars: int = 1100) -> list[str]:
    """Split markdown by H2/H3 headings while respecting max_chars."""
    sections = re.split(r"(?m)(?=^#{1,3}\s+)", text.strip())
    chunks: list[str] = []

    for sec in sections:
        sec = sec.strip()
        if not sec:
            continue
        if len(sec) <= max_chars:
            chunks.append(sec)
            continue

        # Sub-split long sections by paragraphs
        buf = ""
        for para in sec.split("\n\n"):
            para = para.strip()
            if not para:
                continue
            if len(buf) + len(para) + 2 > max_chars and buf:
                chunks.append(buf.strip())
                buf = para
            else:
                buf = f"{buf}\n\n{para}".strip() if buf else para
        if buf:
            chunks.append(buf.strip())

    return chunks


_CLIENT: chromadb.PersistentClient | None = None
_EMBED_FN: OfflineSkillEmbeddingFunction | None = None


def _get_client() -> chromadb.PersistentClient:
    global _CLIENT
    if _CLIENT is None:
        RAG_PERSIST_DIR.mkdir(parents=True, exist_ok=True)
        _CLIENT = chromadb.PersistentClient(path=str(RAG_PERSIST_DIR))
    return _CLIENT


def _get_embed_fn() -> OfflineSkillEmbeddingFunction:
    global _EMBED_FN
    if _EMBED_FN is None:
        _EMBED_FN = OfflineSkillEmbeddingFunction()
    return _EMBED_FN


def ensure_skills_indexed(force: bool = False) -> dict[str, Any]:
    """Index all skills in doc/.agents/skills into ChromaDB when files change."""
    files = _collect_skill_files()
    if not files:
        return {"indexed": False, "skills": [], "chunks": 0, "reason": "No skill files found in doc/"}

    corpus_hash = _compute_corpus_hash(files)
    client = _get_client()
    embed_fn = _get_embed_fn()

    if not force and HASH_STAMP_FILE.exists():
        saved_hash = HASH_STAMP_FILE.read_text(encoding="utf-8").strip()
        if saved_hash == corpus_hash:
            try:
                col = client.get_collection(name=COLLECTION_NAME, embedding_function=embed_fn)
                cnt = col.count()
                if cnt > 0:
                    skills = sorted({s for s, _ in files})
                    return {"indexed": True, "cached": True, "skills": skills, "chunks": cnt}
            except Exception:
                pass

    # Rebuild collection cleanly
    try:
        client.delete_collection(name=COLLECTION_NAME)
    except Exception:
        pass

    col = client.create_collection(name=COLLECTION_NAME, embedding_function=embed_fn)

    ids: list[str] = []
    docs: list[str] = []
    metas: list[dict[str, str]] = []

    for skill_name, path in files:
        rel_path = str(path.relative_to(SKILLS_DIR)).replace("\\", "/")
        raw_text = path.read_text(encoding="utf-8", errors="replace")
        for idx, chunk in enumerate(_chunk_markdown(raw_text)):
            ids.append(f"{skill_name}::{rel_path}::{idx}")
            docs.append(f"[Skill: {skill_name} | Source: {rel_path}]\n{chunk}")
            metas.append({"skill_name": skill_name, "source_file": rel_path})

    if ids:
        col.add(ids=ids, documents=docs, metadatas=metas)

    HASH_STAMP_FILE.write_text(corpus_hash, encoding="utf-8")
    skills = sorted({s for s, _ in files})
    return {"indexed": True, "cached": False, "skills": skills, "chunks": len(ids)}


def search_skills_rag(
    query: str,
    skill_name: str | None = None,
    top_k: int = 4,
) -> list[dict[str, Any]]:
    """Retrieve the most relevant skill chunks from ChromaDB."""
    info = ensure_skills_indexed()
    if info.get("chunks", 0) == 0:
        return []

    client = _get_client()
    embed_fn = _get_embed_fn()
    col = client.get_collection(name=COLLECTION_NAME, embedding_function=embed_fn)

    where_filter = {"skill_name": skill_name} if skill_name else None
    res = col.query(
        query_texts=[query.strip() or "email"],
        n_results=max(1, min(top_k, 10)),
        where=where_filter,
    )

    docs = (res.get("documents") or [[]])[0]
    metas = (res.get("metadatas") or [[]])[0]
    dists = (res.get("distances") or [[]])[0]

    hits: list[dict[str, Any]] = []
    for doc, meta, dist in zip(docs, metas, dists):
        hits.append(
            {
                "skill_name": meta.get("skill_name"),
                "source_file": meta.get("source_file"),
                "distance": round(float(dist), 4),
                "content": doc,
            }
        )
    return hits
