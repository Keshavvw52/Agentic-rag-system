"""
Lightweight ONNX Runtime model wrappers.

The backend runs on small instances (e.g. Render's 512 MB plan). PyTorch +
sentence-transformers alone use ~400 MB of RAM, which crashed the service on
the first document upload. Both models used by the app are therefore run
through ONNX Runtime + `tokenizers` instead, which produce the same outputs
with a fraction of the memory:

- Embeddings: the official ONNX export of
  `sentence-transformers/all-MiniLM-L6-v2` (mean pooling + L2
  normalisation, identical to sentence-transformers).
- Re-ranking: the official ONNX export of
  `cross-encoder/ms-marco-MiniLM-L-6-v2` from the Hugging Face Hub.
"""

import threading
from typing import Any

import numpy as np

from app.config.settings import settings

_embedder: "OnnxSentenceEmbedder | None" = None
_reranker: "OnnxCrossEncoder | None" = None
_lock = threading.Lock()


def _session_options():
    import onnxruntime as ort

    opts = ort.SessionOptions()
    # Keep the thread pools (and their memory arenas) small on tiny instances.
    opts.intra_op_num_threads = settings.ONNX_NUM_THREADS
    opts.inter_op_num_threads = 1
    opts.enable_cpu_mem_arena = False
    return opts


class OnnxSentenceEmbedder:
    """ONNX equivalent of SentenceTransformer('all-MiniLM-L6-v2').encode(normalize_embeddings=True)."""

    def __init__(self, repo_id: str, max_length: int = 256, batch_size: int = 8):
        import onnxruntime as ort
        from huggingface_hub import hf_hub_download
        from tokenizers import Tokenizer

        model_path = hf_hub_download(repo_id, "onnx/model.onnx")
        tokenizer_path = hf_hub_download(repo_id, "tokenizer.json")

        self.tokenizer = Tokenizer.from_file(tokenizer_path)
        self.tokenizer.enable_truncation(max_length=max_length)
        self.tokenizer.enable_padding()
        self.batch_size = batch_size
        self.session = ort.InferenceSession(
            model_path,
            sess_options=_session_options(),
            providers=["CPUExecutionProvider"],
        )
        self.input_names = {i.name for i in self.session.get_inputs()}

    def __call__(self, texts: list[str]) -> np.ndarray:
        out: list[np.ndarray] = []
        for start in range(0, len(texts), self.batch_size):
            encodings = self.tokenizer.encode_batch(texts[start:start + self.batch_size])
            mask = np.array([e.attention_mask for e in encodings], dtype=np.int64)
            feeds = {
                "input_ids": np.array([e.ids for e in encodings], dtype=np.int64),
                "attention_mask": mask,
                "token_type_ids": np.array([e.type_ids for e in encodings], dtype=np.int64),
            }
            feeds = {k: v for k, v in feeds.items() if k in self.input_names}
            token_embeddings = self.session.run(None, feeds)[0]
            # Mean pooling over real tokens, then L2 normalisation.
            m = mask[..., None].astype(np.float32)
            pooled = (token_embeddings * m).sum(axis=1) / np.clip(m.sum(axis=1), 1e-9, None)
            norms = np.linalg.norm(pooled, axis=1, keepdims=True)
            out.append(pooled / np.clip(norms, 1e-12, None))
        return np.vstack(out) if out else np.zeros((0, 384), dtype=np.float32)


def get_embedder() -> OnnxSentenceEmbedder:
    """Return the ONNX embedding model (lazy, thread-safe)."""
    global _embedder
    if _embedder is None:
        with _lock:
            if _embedder is None:
                repo = settings.EMBEDDING_MODEL
                if "/" not in repo:
                    repo = f"sentence-transformers/{repo}"
                _embedder = OnnxSentenceEmbedder(repo)
                print(f"Embedding model ready: {repo} (ONNX)")
    return _embedder


def embed(texts: list[str]) -> list[list[float]]:
    return get_embedder()(texts).astype(np.float32).tolist()


class OnnxCrossEncoder:
    """Minimal ONNX equivalent of sentence_transformers.CrossEncoder.predict."""

    def __init__(self, repo_id: str, max_length: int = 512, batch_size: int = 4):
        import onnxruntime as ort
        from huggingface_hub import hf_hub_download
        from tokenizers import Tokenizer

        model_path = hf_hub_download(repo_id, "onnx/model.onnx")
        tokenizer_path = hf_hub_download(repo_id, "tokenizer.json")

        self.tokenizer = Tokenizer.from_file(tokenizer_path)
        self.tokenizer.enable_truncation(max_length=max_length)
        self.tokenizer.enable_padding()
        self.batch_size = batch_size
        self.session = ort.InferenceSession(
            model_path,
            sess_options=_session_options(),
            providers=["CPUExecutionProvider"],
        )
        self.input_names = {i.name for i in self.session.get_inputs()}

    def predict(self, pairs: list[tuple[str, str]]) -> list[float]:
        scores: list[float] = []
        for start in range(0, len(pairs), self.batch_size):
            batch = pairs[start:start + self.batch_size]
            encodings = self.tokenizer.encode_batch(batch)
            feeds = {
                "input_ids": np.array([e.ids for e in encodings], dtype=np.int64),
                "attention_mask": np.array([e.attention_mask for e in encodings], dtype=np.int64),
                "token_type_ids": np.array([e.type_ids for e in encodings], dtype=np.int64),
            }
            feeds = {k: v for k, v in feeds.items() if k in self.input_names}
            logits = self.session.run(None, feeds)[0]
            scores.extend(float(x) for x in np.asarray(logits).reshape(len(batch), -1)[:, 0])
        return scores


def get_reranker() -> OnnxCrossEncoder:
    global _reranker
    if _reranker is None:
        with _lock:
            if _reranker is None:
                _reranker = OnnxCrossEncoder(settings.RERANKER_MODEL)
                print(f"Reranker model ready: {settings.RERANKER_MODEL} (ONNX)")
    return _reranker
