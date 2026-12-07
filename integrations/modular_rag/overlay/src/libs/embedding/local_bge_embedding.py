"""Deployment adapter for existing BGE-M3 weights; CPU-only, offline."""
from functools import lru_cache
from threading import RLock
from src.libs.embedding.base_embedding import BaseEmbedding

_lock = RLock()

@lru_cache(maxsize=1)
def _load_model(path):
    import torch
    from sentence_transformers import SentenceTransformer
    torch.set_num_threads(4)
    model = SentenceTransformer(path, device="cpu", local_files_only=True)
    model.max_seq_length = 2048
    return model

class LocalBGEEmbedding(BaseEmbedding):
    def __init__(self, settings, **kwargs):
        self.path = settings.embedding.model
        self.dimension = settings.embedding.dimensions
    def get_dimension(self):
        return self.dimension
    def embed(self, texts, trace=None, **kwargs):
        self.validate_texts(texts)
        with _lock:
            vectors = _load_model(self.path).encode(
                texts, batch_size=4, normalize_embeddings=True,
                show_progress_bar=False, convert_to_numpy=True)
        if vectors.shape != (len(texts), self.dimension):
            raise ValueError("Local embedding dimension mismatch")
        return vectors.tolist()
