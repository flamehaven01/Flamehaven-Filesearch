# Gravitas DSP Engine (v2.0)

The **Gravitas Deterministic Semantic Projection (DSP)** engine makes the built-in vectors: hashes of words and parts of words. They find similar spelling, not similar meaning. For meaning, use Ollama embeddings (`EMBEDDING_PROVIDER=ollama`).

---

## 1. Core Philosophy

Traditional semantic search relies on transformer models (BERT, RoBERTa) which require GBs of memory and dedicated GPU/CPU resources. Gravitas DSP adopts a **Deterministic Projection** approach:

- **Mathematical Grounding**: Uses signed feature hashing to project text into a fixed-dimensional unit sphere.
- **No ML dependency**: The vectorizer needs no `torch`, `scipy`, or model download. NumPy is optional: without it the same projection runs in pure Python and returns the same values as a `List[float]` (equal within float32 rounding).
- **NumPy and in-memory search**: Chronos-Grid (the default `memory` backend) also works without NumPy and returns the same scores, but more slowly. With 1,000 stored vectors a search took a median of 39 ms in pure Python and 2.4 ms with NumPy; with 10,000 it took 385 ms and 27 ms (Python 3.12, one Windows PC). A plain `pip install flamehaven-filesearch` does not install NumPy; for larger stores add it with `pip install numpy`.
- **Instant Scaling**: Scales linearly with text length and constant initialization time.

---

## 2. Algorithm Details

### Normalization of Input Text
Text is lowercased, whitespace is collapsed, and it is cut to the first **512 characters**. Every character other than letters, digits, `_`, whitespace, `.`, `-` and `/` is removed. Texts that differ only in removed symbols therefore get the same vector: `C++ guide` and `C# guide`, or `p <= 0.05` and `p > 0.05`.

### Feature Extraction
1. **Word Tokens**: Words of two or more characters are weighted 2.0x.
2. **Character N-grams**: Slides a 3-5 character window across the text to capture sub-word semantics and typo tolerance.
3. **Signed Hashing**: Features are hashed into 384 dimensions. To mitigate collisions, a signed bit determines if the feature increments or decrements the dimension's value.

### Vector Normalization
- Vectors are L2-normalized to ensure all embeddings lie on the unit hypersphere, making Cosine Similarity equivalent to Dot Product.

---

## 3. Vector Quantization

Chronos-Grid stores vectors as **int8** by default (`enable_vector_quantization`):

- **Mapping**: Each vector is scaled so that its largest absolute value becomes 127, then rounded to integers in `[-127, 127]`.
- **Scale**: The scale is not stored. Cosine similarity depends only on a vector's direction, so scores do not depend on the other vectors in the grid or on the order they were added.
- **Memory**: 384 bytes per vector instead of 1536 (float32).
- **Similarity**: With NumPy, vectors are converted back to float32 before cosine similarity is computed, so quantization saves memory, not search time.

---

## 4. Chronos-Grid Integration

Chronos-Grid is the in-memory index for DSP vectors:

- **Storage**: Searches use the vectors in memory. With `PERSIST_PATH` set, documents are saved in one SQLite file per store and their vectors in one file, `vectors-<version>.bin` (needs NumPy). A vector that is missing there is generated again on startup, so the file can be deleted at any time.
- **PostgreSQL**: With `VECTOR_BACKEND=postgres`, vectors are also written to the database and semantic search uses them there. The vectors in memory are generated again on startup.

---

## 5. Usage Example (Core API)

```python
from flamehaven_filesearch.engine.embedding_generator import EmbeddingGenerator

# Initialize (Instant)
gen = EmbeddingGenerator()

# Project text to vector
vector = gen.generate("SR9 resonance and DI2 capsule integrity check")

# Result: 384 values, float32 ndarray with NumPy, List[float] without it
```

## 6. Comparison with Transformers

| Feature | BERT/Transformer | **Gravitas DSP v2.0** |
|---------|------------------|----------------------|
| Memory | 500MB - 2GB | **< 10MB** |
| GPU Required | Recommended | **No** |
| Latency | ~50ms / doc | a few ms per 512 characters (one Windows PC) |
| Typing errors | Depends on the model | Found through shared parts of words |
| Finds other words for the same thing | Yes | **No** ([measured](Benchmarks.md#accuracy)) |
