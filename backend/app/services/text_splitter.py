"""
Recursive character text splitter.

A dependency-free port of LangChain's ``RecursiveCharacterTextSplitter``
(default settings: separators kept at the start of the next chunk, no
whitespace-only chunks). We avoid importing ``langchain_text_splitters``
because its package ``__init__`` eagerly imports optional heavy libraries
(transformers, sentence-transformers -> PyTorch, nltk, ...) whenever they are
installed, which adds ~400 MB of RAM and crashed small instances.
"""

import re
from typing import Iterable

from langchain_core.documents import Document


class RecursiveCharacterTextSplitter:
    def __init__(
        self,
        chunk_size: int = 1000,
        chunk_overlap: int = 200,
        separators: list[str] | None = None,
    ):
        if chunk_overlap > chunk_size:
            raise ValueError("chunk_overlap must be smaller than chunk_size")
        self.chunk_size = chunk_size
        self.chunk_overlap = chunk_overlap
        self.separators = separators or ["\n\n", "\n", " ", ""]

    # ── public API ──────────────────────────────────────────────────────────
    def split_text(self, text: str) -> list[str]:
        return self._split_text(text, self.separators)

    def split_documents(self, documents: Iterable[Document]) -> list[Document]:
        chunks: list[Document] = []
        for doc in documents:
            for piece in self.split_text(doc.page_content):
                chunks.append(Document(page_content=piece, metadata=dict(doc.metadata)))
        return chunks

    # ── internals (mirrors LangChain's algorithm) ───────────────────────────
    @staticmethod
    def _split_with_separator(text: str, separator: str) -> list[str]:
        if not separator:
            return [c for c in text if c]
        # Keep the separator, attached to the start of the following piece.
        parts = re.split(f"({re.escape(separator)})", text)
        splits = [parts[0]] + [parts[i] + parts[i + 1] for i in range(1, len(parts) - 1, 2)]
        return [s for s in splits if s]

    def _merge_splits(self, splits: list[str]) -> list[str]:
        docs: list[str] = []
        current: list[str] = []
        total = 0
        for piece in splits:
            length = len(piece)
            if total + length > self.chunk_size and current:
                doc = "".join(current).strip()
                if doc:
                    docs.append(doc)
                # Drop pieces from the front until we are within the overlap.
                while total > self.chunk_overlap or (total + length > self.chunk_size and total > 0):
                    total -= len(current[0])
                    current.pop(0)
            current.append(piece)
            total += length
        doc = "".join(current).strip()
        if doc:
            docs.append(doc)
        return docs

    def _split_text(self, text: str, separators: list[str]) -> list[str]:
        final_chunks: list[str] = []

        # Pick the first separator that occurs in the text.
        separator = separators[-1]
        remaining: list[str] = []
        for i, sep in enumerate(separators):
            if sep == "":
                separator = sep
                break
            if sep in text:
                separator = sep
                remaining = separators[i + 1:]
                break

        splits = self._split_with_separator(text, separator)

        good: list[str] = []
        for piece in splits:
            if len(piece) < self.chunk_size:
                good.append(piece)
            else:
                if good:
                    final_chunks.extend(self._merge_splits(good))
                    good = []
                if not remaining:
                    final_chunks.append(piece)
                else:
                    final_chunks.extend(self._split_text(piece, remaining))
        if good:
            final_chunks.extend(self._merge_splits(good))
        return final_chunks
