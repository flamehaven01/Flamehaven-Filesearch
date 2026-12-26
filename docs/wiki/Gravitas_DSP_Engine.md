# Gravitas DSP Engine (v3.0)

The **Gravitas Deterministic Semantic Projection (DSP)** engine makes the built-in vectors: hashes of words and parts of words. They find similar spelling, not similar meaning. For meaning, use Ollama embeddings (`EMBEDDING_PROVIDER=ollama`).

---

## 1. Core Philosophy

Traditional semantic search relies on transformer models (BERT, RoBERTa) which require GBs of memory and dedicated GPU/CPU resources. Gravitas DSP adopts a **Deterministic Projection** approach:

- **Mathematical Grounding**: Uses signed feature hashing to project text into a fixed-dimensional unit sphere.
- **No ML dependency**: The vectorizer needs no `torch`, `scipy`, or model download. NumPy is optional: without it the same projection runs in pure Python and returns the same values as a `List[float]` (equal within float32 rounding).
- **NumPy and in-memory search**: Chronos-Grid (the default `memory` backend) also works without NumPy and returns the same scores, but more slowly. With 1,000 stored vectors a search took a median of 8 ms in pure Python and 0.2 ms with NumPy; with 10,000 it took 78 ms and 6 ms (Python 3.12, one Windows PC; in pure Python the first search also measures each vector once). `pip install flamehaven-filesearch[api]` brings NumPy, the core package alone does not: add it with `pip install numpy`.
- **Instant Scaling**: Scales linearly with text length and constant initialization time.

---

## 2. Algorithm Details

### Normalization of Input Text
Text is lowercased, whitespace is collapsed, and it is cut to the first **4,000 characters** (a chunk has about 800, and of a whole document 2,000 are used). Every character other than letters, digits, `_`, whitespace, `.`, `-` and `/` is removed. Texts that differ only in removed symbols therefore get the same vector: `C++ guide` and `C# guide`, or `p <= 0.05` and `p > 0.05`.

### Features of a Word
1. **Terms**: the same ones as in the keyword index. "change" and "changing" share a term, and Korean words are taken in pairs of syllables, so that spacing does not matter.
2. **Parts**: runs of 3 to 5 characters of the word with its edges marked (2 to 3 in Korean, whose words are short). They find typing errors and compounds.
3. **Signed Hashing**: each term and part goes to one of 1,000 dimensions. A sign from the same hash decides whether it adds or subtracts, so that collisions cancel out on average.

### Weight of a Word
- Half of a word's weight is in its terms and half in its parts. A long word counts as much as a short one, although it has more parts.
- A word that is repeated n times counts √n.
- Common words ("the", "how", also in other languages) count 0.3.
- **In a question, each word also counts by how rare it is in the store that is searched**: 1 if no document has it, less the more passages do. This is the part of BM25 that vectors lack. It is only applied to the question: the vector of a document stays the same when others are added.

### Vector Normalization
- Vectors are L2-normalized to ensure all embeddings lie on the unit hypersphere, making Cosine Similarity equivalent to Dot Product.

---

## 3. Vector Quantization

Chronos-Grid stores vectors as **int8** by default (`enable_vector_quantization`):

- **Mapping**: Each vector is scaled so that its largest absolute value becomes 127, then rounded to integers in `[-127, 127]`.
- **Scale**: The scale is not stored. Cosine similarity depends only on a vector's direction, so scores do not depend on the other vectors in the grid or on the order they were added.
- **Memory**: 1,000 bytes per vector instead of 4,000 (float32).
- **Similarity**: Only the dimensions that the question uses are compared, a few hundred of the 1,000.

---

## 4. Chronos-Grid Integration

Chronos-Grid is the in-memory index for DSP vectors:

- **Storage**: Searches use the vectors in memory. With `PERSIST_PATH` set, documents are saved in one SQLite file per store and their vectors in one file, `vectors-<version>.bin` (needs NumPy), with the same int8 values as in memory. A vector that is missing there is generated again on startup, so the file can be deleted at any time. After an upgrade that changes the vectors, all of them are generated again at the first start.
- **PostgreSQL**: With `VECTOR_BACKEND=postgres`, vectors are also written to the database and semantic search uses them there. The vectors in memory are generated again on startup. If the table holds vectors of another version or model, it is made anew at the start, in one transaction. Several servers on one database should therefore be upgraded together.

---

## 5. Usage Example (Core API)

```python
from flamehaven_filesearch.engine.embedding_generator import EmbeddingGenerator

# Initialize (Instant)
gen = EmbeddingGenerator()

# Project text to vector
vector = gen.generate("SR9 resonance and DI2 capsule integrity check")

# Result: 1,000 values, float32 ndarray with NumPy, List[float] without it
```

## 6. Comparison with Transformers

| Feature | BERT/Transformer | **Gravitas DSP v3.0** |
|---------|------------------|----------------------|
| Memory | 500MB - 2GB | **< 10MB** |
| GPU Required | Recommended | **No** |
| Latency | ~50ms / doc | under 1 ms per passage of 800 characters (one Windows PC) |
| Typing errors | Depends on the model | Found through shared parts of words |
| Finds other words for the same thing | Yes | **No** ([measured](Benchmarks.md#accuracy)) |
