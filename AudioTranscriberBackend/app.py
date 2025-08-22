# app.py
import io
import json
import re
import uuid
import shutil
from pathlib import Path
from typing import List, Dict, Any

import aiofiles
from fastapi import FastAPI, UploadFile, File, Form, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

# ML / text tools
try:
    from sklearn.feature_extraction.text import TfidfVectorizer
    from sklearn.metrics.pairwise import cosine_similarity
except Exception:
    TfidfVectorizer = None
    cosine_similarity = None

try:
    import numpy as np
except Exception:
    np = None

# sentence-transformers for semantic embeddings
try:
    from sentence_transformers import SentenceTransformer
except Exception:
    SentenceTransformer = None

# optional faster-whisper (if present) for transcription
try:
    from faster_whisper import WhisperModel
except Exception:
    WhisperModel = None

from fpdf import FPDF
from docx import Document as DocxDocument

# ------------------------------------------------------------------
app = FastAPI()

# CORS (Allow all during development)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

BASE_DIR = Path(__file__).resolve().parent
FRONTEND_DIR = BASE_DIR.parent / "AudioTranscriberFrontend"
TRANSCRIPTS_DIR = BASE_DIR / "transcripts"
TRANSCRIPTS_DIR.mkdir(parents=True, exist_ok=True)

# Serve static files if frontend exists
if FRONTEND_DIR.exists():
    static_dir = FRONTEND_DIR / "static"
    mount_dir = str(static_dir) if static_dir.exists() else str(FRONTEND_DIR)
    app.mount("/static", StaticFiles(directory=mount_dir), name="static")
else:
    print(f"Warning: Frontend folder not found at {FRONTEND_DIR}. Static disabled.")

@app.get("/", response_class=FileResponse)
def serve_index():
    index_path = FRONTEND_DIR / "index.html"
    if not index_path.exists():
        raise HTTPException(404, "index.html not found in frontend folder")
    return FileResponse(str(index_path))

# ffmpeg check (optional)
if shutil.which("ffmpeg") is None:
    print("Warning: ffmpeg not found in PATH. Audio formats may fail to transcode/transcribe.")

# Load faster-whisper if available
model = None
if WhisperModel is not None:
    try:
        model = WhisperModel("base", device="cpu", compute_type="int8")
        print("Loaded faster-whisper model.")
    except Exception as e:
        print("Warning: failed to initialize faster-whisper model:", e)
        model = None
else:
    print("faster-whisper not installed; /transcribe will return 503 if attempted.")

# Load sentence-transformers model (for semantic embeddings)
embedder = None
if SentenceTransformer is not None:
    try:
        embedder = SentenceTransformer("all-MiniLM-L6-v2")
        print("Loaded SentenceTransformer model (all-MiniLM-L6-v2).")
    except Exception as e:
        print("Warning: failed to load SentenceTransformer model:", e)
        embedder = None
else:
    print("sentence-transformers not installed; clustering semantic matching disabled.")

# In-memory store for transcripts (original_filename -> {segments,...})
results_map_in_memory: Dict[str, Dict[str, Any]] = {}

# ---------------- Utility helpers ----------------

def sanitize_name(n: str) -> str:
    return re.sub(r'[<>:"/\\|?*\n\r]+', "_", n).strip() or "category"

async def save_bytes(path: Path, data: bytes):
    async with aiofiles.open(path, "wb") as f:
        await f.write(data)

async def save_text(path: Path, text: str):
    async with aiofiles.open(path, "w", encoding="utf-8") as f:
        await f.write(text)

def text_from_json_bytes(b: bytes) -> str:
    try:
        obj = json.loads(b.decode("utf-8", errors="ignore"))
        if isinstance(obj, dict):
            if "text" in obj and isinstance(obj["text"], str):
                return obj["text"]
            if "segments" in obj and isinstance(obj["segments"], list):
                return " ".join((s.get("text","") for s in obj["segments"] if isinstance(s, dict)))
        return json.dumps(obj)
    except Exception:
        return b.decode("utf-8", errors="ignore")

async def extract_text_from_upload_like(filename: str, content: bytes, content_type: str) -> str:
    lower = (filename or "").lower()
    if lower.endswith(".txt"):
        return content.decode("utf-8", errors="ignore")
    if lower.endswith(".json"):
        return text_from_json_bytes(content)
    # for audio: attempt transcription if model available
    if content_type and content_type.startswith("audio/") and model is not None:
        tmp_name = f"audio_{uuid.uuid4().hex}_{Path(filename).name}"
        tmp_path = TRANSCRIPTS_DIR / tmp_name
        await save_bytes(tmp_path, content)
        try:
            res = model.transcribe(str(tmp_path), language="en")
            segments = res[0] if isinstance(res, tuple) else res
            texts = []
            for s in segments:
                if isinstance(s, dict):
                    texts.append(s.get("text",""))
                else:
                    texts.append(getattr(s,"text",""))
            try:
                tmp_path.unlink(missing_ok=True)
            except Exception:
                pass
            return " ".join(texts)
        except Exception:
            try:
                tmp_path.unlink(missing_ok=True)
            except Exception:
                pass
            return ""
    # fallback decode
    try:
        return content.decode("utf-8", errors="ignore")
    except Exception:
        return ""

def detect_two_participants_from_text(txt: str) -> bool:
    if not txt:
        return False
    lines = [ln.strip() for ln in txt.splitlines() if ln.strip()]
    prefixes = set()
    prefix_re = re.compile(r'^\[?([A-Za-z0-9 _\-]{1,40})\]?\s*[:\-]\s*')
    for ln in lines[:400]:
        m = prefix_re.match(ln)
        if m:
            p = m.group(1).strip()
            if p:
                prefixes.add(p.lower())
        else:
            m2 = re.match(r'^(speaker|spk|s)\s*[_\-]?\s*(\d+)\b', ln, flags=re.I)
            if m2:
                prefixes.add(m2.group(0).lower())
    return len(prefixes) >= 2

def detect_two_participants_from_json_bytes(b: bytes) -> bool:
    try:
        obj = json.loads(b.decode("utf-8", errors="ignore"))
    except Exception:
        return False
    if isinstance(obj, dict) and "segments" in obj and isinstance(obj["segments"], list):
        speakers = set()
        for seg in obj["segments"]:
            if isinstance(seg, dict):
                if "speaker" in seg and seg["speaker"] is not None:
                    speakers.add(str(seg["speaker"]).lower())
                elif "speaker_label" in seg and seg["speaker_label"] is not None:
                    speakers.add(str(seg["speaker_label"]).lower())
                elif "speaker_id" in seg and seg["speaker_id"] is not None:
                    speakers.add(str(seg["speaker_id"]).lower())
        return len(speakers) >= 2
    return False

# ---------------- Transcribe endpoint ----------------

@app.post("/transcribe")
async def transcribe(files: List[UploadFile] = File(...)):
    if model is None:
        raise HTTPException(503, "Transcription model not loaded on server.")

    results = []
    for file in files:
        if not (file.content_type and file.content_type.startswith("audio/")):
            raise HTTPException(400, f"{file.filename}: unsupported file type {file.content_type}")

        content = await file.read()
        if len(content) > 200 * 1024 * 1024:
            raise HTTPException(413, f"{file.filename}: too large")

        safe_name = Path(file.filename).name
        tmp_audio_name = f"audio_{uuid.uuid4().hex}_{safe_name}"
        tmp_audio_path = TRANSCRIPTS_DIR / tmp_audio_name
        await save_bytes(tmp_audio_path, content)

        try:
            res = model.transcribe(str(tmp_audio_path), language="en")
            segments = res[0] if isinstance(res, tuple) else res
            segs = []
            for s in segments:
                if isinstance(s, dict):
                    segs.append({"start": s.get("start", 0.0), "end": s.get("end", 0.0), "text": s.get("text", "").strip()})
                else:
                    segs.append({"start": getattr(s, "start", 0.0), "end": getattr(s, "end", 0.0), "text": getattr(s, "text", "").strip()})
        except Exception as e:
            try:
                tmp_audio_path.unlink(missing_ok=True)
            except Exception:
                pass
            raise HTTPException(500, f"Transcription failed for {file.filename}: {e}")

        # write transcript files
        base = uuid.uuid4().hex
        txt_path = TRANSCRIPTS_DIR / f"{base}.txt"
        pdf_path = TRANSCRIPTS_DIR / f"{base}.pdf"
        docx_path = TRANSCRIPTS_DIR / f"{base}.docx"

        with open(txt_path, "w", encoding="utf-8") as t:
            for s in segs:
                t.write(f"[{s['start']:.2f} - {s['end']:.2f}] {s['text']}\n")

        pdf = FPDF(); pdf.add_page(); pdf.set_font("Arial", size=12)
        for s in segs:
            pdf.multi_cell(0, 8, f"[{s['start']:.2f}] {s['text']}")
        pdf.output(str(pdf_path))

        doc = DocxDocument()
        for s in segs:
            doc.add_paragraph(f"[{s['start']:.2f}] {s['text']}")
        doc.save(str(docx_path))

        # store metadata in memory
        results_map_in_memory[file.filename] = {
            "segments": segs,
            "audio_name": tmp_audio_path.name,
            "txt_name": txt_path.name,
            "pdf_name": pdf_path.name,
            "docx_name": docx_path.name
        }

        results.append({
            "original_filename": file.filename,
            "segments": segs,
            "audio_url": f"/download/{tmp_audio_path.name}",
            "txt_url": f"/download/{txt_path.name}",
            "pdf_url": f"/download/{pdf_path.name}",
            "docx_url": f"/download/{docx_path.name}"
        })

    return JSONResponse(results)

# ---------------- Download endpoint ----------------

@app.get("/download/{filepath:path}")
def download_file(filepath: str):
    p = TRANSCRIPTS_DIR / filepath
    if p.exists():
        return FileResponse(str(p), media_type="application/octet-stream", filename=p.name)
    raise HTTPException(404, "File not found.")

# ---------------- Persona matching endpoint (keyword-based) ----------------
def parse_persona_lines(lines: List[str]) -> Dict[str, Any]:
    data = {
        "persona_name": None,
        "strong_keywords": [],
        "moderate_keywords": [],
        "negative_keywords": [],
        "preferred_tone": None,
        "weights": None,
        "generic_keywords": []
    }
    for ln in lines:
        ln = ln.strip()
        if not ln:
            continue
        if ln and ln[0] in "-•*":
            ln = ln.lstrip("-•* ").strip()
        if ":" in ln:
            k, v = [p.strip() for p in ln.split(":", 1)]
            k_low = k.lower().replace(" ", "_")
            if k_low in ("persona_name", "name"):
                data["persona_name"] = v
            elif k_low in ("primary_topic_tags", "strong_keywords", "keywords", "keywords_strong"):
                parts = [p.strip() for p in re.split(r',|\|', v) if p.strip()]
                data["strong_keywords"].extend(parts)
            elif k_low in ("moderate_keywords", "secondary_topic_tags"):
                parts = [p.strip() for p in re.split(r',|\|', v) if p.strip()]
                data["moderate_keywords"].extend(parts)
            elif "negative" in k_low:
                parts = [p.strip() for p in re.split(r',|\|', v) if p.strip()]
                data["negative_keywords"].extend(parts)
            elif "tone" in k_low:
                data["preferred_tone"] = v
            elif "weight" in k_low:
                try:
                    parts = re.split(r',|\|', v)
                    w = {}
                    for p in parts:
                        if ":" in p:
                            a, b = [x.strip() for x in p.split(":", 1)]
                            w[a] = float(b)
                    if w:
                        data["weights"] = w
                except Exception:
                    pass
            else:
                data["generic_keywords"].append(v)
        else:
            data["generic_keywords"].append(ln)
    if not data["strong_keywords"] and data["generic_keywords"]:
        for g in data["generic_keywords"]:
            if len(g.split()) <= 6:
                data["strong_keywords"].append(g)
            else:
                data["moderate_keywords"].append(" ".join(g.split()[:6]))
    for k in ("strong_keywords", "moderate_keywords", "negative_keywords"):
        vals = data.get(k, [])
        normalized = []
        for v in vals:
            v_clean = v.strip().strip('`"\'')
            if v_clean and v_clean.lower() not in (x.lower() for x in normalized):
                normalized.append(v_clean)
        data[k] = normalized
    return data

def phrase_present(text: str, phrase: str) -> bool:
    if not phrase:
        return False
    esc = re.escape(phrase.strip())
    pattern = r'(?<!\w)' + esc + r'(?!\w)'
    return bool(re.search(pattern, text, flags=re.IGNORECASE))

def count_phrase_occurrences(text: str, phrase_list: List[str]) -> int:
    cnt = 0
    for ph in phrase_list:
        if ph and phrase_present(text, ph):
            cnt += 1
    return cnt

@app.post("/match_persona")
async def match_persona(persona_file: UploadFile = File(...)):
    content = await persona_file.read()
    lines: List[str] = []
    if persona_file.filename.lower().endswith(".txt"):
        persona_text = content.decode("utf-8", errors="ignore")
        lines = [ln.strip() for ln in persona_text.splitlines() if ln.strip()]
    elif persona_file.filename.lower().endswith(".docx"):
        doc = DocxDocument(io.BytesIO(content))
        lines = [p.text.strip() for p in doc.paragraphs if p.text and p.text.strip()]
    else:
        raise HTTPException(400, "Persona file must be .txt or .docx")

    persona = parse_persona_lines(lines)
    default_weights = {"keywords":35,"structure":20,"tone":15,"timing":10,"first_person_boost":8,"negative_penalty":12}
    weights = persona.get("weights") or default_weights

    if not results_map_in_memory:
        raise HTTPException(400, "No transcripts available in memory. Run /transcribe first.")

    matches = {}
    best_match_filename = None
    best_score = -1.0

    strong_phrases = persona.get("strong_keywords", [])
    moderate_phrases = persona.get("moderate_keywords", [])
    negative_phrases = persona.get("negative_keywords", [])

    for filename, meta in results_map_in_memory.items():
        segs = meta.get("segments", [])
        full_text = " ".join(s.get("text","") for s in segs)
        norm_text = full_text.lower()

        strong_count = count_phrase_occurrences(norm_text, strong_phrases)
        moderate_count = count_phrase_occurrences(norm_text, moderate_phrases)
        negative_count = count_phrase_occurrences(norm_text, negative_phrases)

        found_phrases = []
        for ph in (strong_phrases + moderate_phrases):
            if ph and phrase_present(norm_text, ph):
                found_phrases.append(ph)

        denom = max(1.0, len(strong_phrases) + 0.5 * len(moderate_phrases))
        keyword_score = min(1.0, (strong_count * 1.0 + moderate_count * 0.5) / denom)

        # small heuristics
        sentences = [s.strip() for s in re.split(r'(?<=[.!?])\s+', full_text) if s.strip()]
        struct = 0.0
        if sentences:
            first = sentences[0]
            intro = 1 if len(first.split()) <= 25 else 0
            num_matches = len(re.findall(r'\b(?:step|first|second|third|1\.|2\.)\b', full_text, flags=re.I))
            steps = min(3, num_matches)
            rationale = 1 if any(w in full_text.lower() for w in ["because","therefore","so","due to"]) else 0
            struct = (min(1.0, steps / 2.0) * 0.5) + (0.25 * intro) + (0.25 * rationale)

        timing = 1 if re.search(r'\b\d+\s*(?:min|mins|minute|minutes|sec|second|seconds)\b', full_text, flags=re.I) else 0.0

        tone = 0.0
        if sentences:
            avg_len = sum(len(s.split()) for s in sentences) / len(sentences)
            concise = 1.0 if avg_len <= 20 else max(0.0, (40 - avg_len) / 20)
            imperatives = sum(1 for s in sentences if re.match(r'^\s*(do|take|set|write|breathe|start|silence)\b', s.strip(), flags=re.I))
            imp_score = min(1.0, imperatives / 3.0)
            tone = 0.6 * concise + 0.4 * imp_score

        fp_count = len(re.findall(r'\b(i|me|my|we|our|us)\b', norm_text))
        fp_boost = min(1.0, fp_count / 4.0)
        negative_penalty = min(1.0, negative_count / 2.0)

        raw = (
            keyword_score * weights.get("keywords", default_weights["keywords"]) +
            struct * weights.get("structure", default_weights["structure"]) +
            tone * weights.get("tone", default_weights["tone"]) +
            timing * weights.get("timing", default_weights["timing"]) +
            fp_boost * weights.get("first_person_boost", default_weights["first_person_boost"])
        ) - negative_penalty * weights.get("negative_penalty", default_weights["negative_penalty"])

        sum_weights = sum(weights.values()) if isinstance(weights, dict) and sum(weights.values()) > 0 else sum(default_weights.values())
        final_score = max(0.0, min(100.0, (raw / sum_weights) * 100.0))

        matches[filename] = {
            "score": round(final_score, 2),
            "found": found_phrases,
            "txt_url": f"/download/{meta.get('txt_name')}" if meta.get('txt_name') else None,
            "pdf_url": f"/download/{meta.get('pdf_name')}" if meta.get('pdf_name') else None,
            "docx_url": f"/download/{meta.get('docx_name')}" if meta.get('docx_name') else None,
            "audio_url": f"/download/{meta.get('audio_name')}" if meta.get('audio_name') else None
        }

        if final_score > best_score:
            best_score = final_score
            best_match_filename = filename

    best_segments = results_map_in_memory.get(best_match_filename, {}).get("segments", []) if best_match_filename else []
    best_meta = results_map_in_memory.get(best_match_filename, {})

    return JSONResponse({
        "matches": matches,
        "best_match": {
            "filename": best_match_filename,
            "score": round(best_score, 2),
            "segments": best_segments,
            "txt_url": f"/download/{best_meta.get('txt_name')}" if best_meta.get('txt_name') else None,
            "pdf_url": f"/download/{best_meta.get('pdf_name')}" if best_meta.get('pdf_name') else None,
            "docx_url": f"/download/{best_meta.get('docx_name')}" if best_meta.get('docx_name') else None,
            "audio_url": f"/download/{best_meta.get('audio_name')}" if best_meta.get('audio_name') else None
        }
    })

# ---------------- CLUSTERING endpoint (semantic + TF-IDF) ----------------

@app.post("/cluster")
async def cluster_endpoint(
    categories: str = Form(...),
    similarity_threshold: float = Form(...),
    min_size_kb: float = Form(0.0),
    require_two_participants: bool = Form(False),
    semantic_weight: float = Form(0.6),
    files: List[UploadFile] = File(...)
):
    # verify dependencies
    if TfidfVectorizer is None or cosine_similarity is None or np is None:
        raise HTTPException(500, "Clustering requires scikit-learn and numpy. Install them on the server.")

    if SentenceTransformer is None or embedder is None:
        raise HTTPException(500, "Clustering (semantic) requires sentence-transformers. Install and ensure models can be downloaded.")

    # parse categories
    cats_raw = [c.strip() for c in re.split(r'[,\n\r]+', categories) if c.strip()]
    if not cats_raw:
        raise HTTPException(400, "Provide at least one category")
    cats_safe = [sanitize_name(c) for c in cats_raw]

    # threshold: accept 0..1 or percentage >1 (like 50 meaning 50%)
    try:
        thresh = float(similarity_threshold)
        if thresh > 1.0:
            thresh = thresh / 100.0
    except Exception:
        raise HTTPException(400, "Invalid similarity_threshold")
    if not (0.0 <= thresh <= 1.0):
        raise HTTPException(400, "similarity_threshold must be between 0.0 and 1.0 (or percentage >1)")

    semantic_weight = float(semantic_weight)
    semantic_weight = max(0.0, min(1.0, semantic_weight))
    tfidf_weight = 1.0 - semantic_weight

    min_size_bytes = int(float(min_size_kb) * 1024.0)

    # Read and prefilter files: we will extract text for candidates
    file_entries = []  # list of dicts: {upload, name, raw, size, content_type}
    for up in files:
        fname = Path(up.filename).name
        try:
            raw = await up.read()
        except Exception:
            raw = b""
        size = len(raw)
        entry = {
            "upload_filename": fname,
            "raw": raw,
            "size": size,
            "content_type": up.content_type or "",
            "orig_upload": up
        }
        file_entries.append(entry)

    mappings: Dict[str, Any] = {}
    counts: Dict[str, int] = {c: 0 for c in cats_safe}

    # first filter by size and participant requirement, and extract text for remaining
    texts_for_vectorization = []
    text_entries = []  # parallel to texts_for_vectorization: dicts with metadata

    for ent in file_entries:
        fname = ent["upload_filename"]
        size = ent["size"]

        if size < min_size_bytes:
            mappings[fname] = {"best_category": None, "best_score": 0.0, "copied": False, "reason": f"size_below_{min_size_kb}KB"}
            continue

        if require_two_participants:
            lower = fname.lower()
            two_part = False
            if lower.endswith(".json"):
                two_part = detect_two_participants_from_json_bytes(ent["raw"])
            elif lower.endswith(".txt"):
                txt_try = ent["raw"].decode("utf-8", errors="ignore")
                two_part = detect_two_participants_from_text(txt_try)
            else:
                # try extraction (audio -> transcribe if model) *may* be expensive
                txt_try = await extract_text_from_upload_like(fname, ent["raw"], ent["content_type"])
                two_part = detect_two_participants_from_text(txt_try)
            if not two_part:
                mappings[fname] = {"best_category": None, "best_score": 0.0, "copied": False, "reason": "participant_filter_failed"}
                continue

        # extract textual content
        txt = await extract_text_from_upload_like(fname, ent["raw"], ent["content_type"])
        if not txt or not txt.strip():
            mappings[fname] = {"best_category": None, "best_score": 0.0, "copied": False, "reason": "no_text"}
            continue

        # keep for vectorization
        texts_for_vectorization.append(txt)
        text_entries.append({"upload_filename": fname, "text": txt})

    if not text_entries:
        # nothing to cluster
        return JSONResponse({"categories": cats_safe, "similarity_threshold": thresh, "min_size_kb": float(min_size_kb), "require_two_participants": bool(require_two_participants), "counts": counts, "mappings": mappings})

    # Build TF-IDF matrix on [all_texts + categories]
    try:
        corpus = [e["text"] for e in text_entries] + cats_raw
        vec = TfidfVectorizer().fit_transform(corpus)
        num_files = len(text_entries)
        tfidf_file_vectors = vec[:num_files]
        tfidf_cat_vectors = vec[num_files:]
    except Exception as e:
        raise HTTPException(500, f"TF-IDF vectorization error: {e}")

    # Compute semantic embeddings using sentence-transformers
    try:
        texts = [e["text"] for e in text_entries]
        file_embeddings = embedder.encode(texts, show_progress_bar=False, convert_to_numpy=True)
        cat_embeddings = embedder.encode(cats_raw, show_progress_bar=False, convert_to_numpy=True)
    except Exception as e:
        raise HTTPException(500, f"Semantic embedding error: {e}")

    # Compute similarities
    try:
        tfidf_sims = cosine_similarity(tfidf_file_vectors, tfidf_cat_vectors)
    except Exception as e:
        raise HTTPException(500, f"TF-IDF similarity error: {e}")

    try:
        sem_sims = cosine_similarity(file_embeddings, cat_embeddings)
    except Exception as e:
        raise HTTPException(500, f"Semantic similarity error: {e}")

    # Combine sims
    final_sims = semantic_weight * sem_sims + tfidf_weight * tfidf_sims

    # For each file, pick best category and save only if >= thresh
    for i, ent in enumerate(text_entries):
        fname = ent["upload_filename"]
        sims_row = final_sims[i]
        if np is not None:
            best_idx = int(np.argmax(sims_row))
            best_score = float(sims_row[best_idx])
        else:
            best_idx = int(max(range(len(sims_row)), key=lambda j: sims_row[j]))
            best_score = float(sims_row[best_idx])

        best_cat_raw = cats_raw[best_idx]
        best_cat_safe = cats_safe[best_idx]

        if not (best_score >= thresh):
            mappings[fname] = {"best_category": None, "best_score": round(best_score, 6), "copied": False, "reason": "below_threshold"}
            continue

        # Save text file into cluster folder
        target_dir = TRANSCRIPTS_DIR / "clusters" / best_cat_safe
        target_dir.mkdir(parents=True, exist_ok=True)
        saved_name = f"{uuid.uuid4().hex}_{Path(fname).stem}.txt"
        saved_path = target_dir / saved_name
        try:
            await save_text(saved_path, ent["text"])
            counts[best_cat_safe] = counts.get(best_cat_safe, 0) + 1
            mappings[fname] = {
                "best_category": best_cat_safe,
                "best_score": round(best_score, 6),
                "copied": True,
                "saved_path": str(saved_path),
                "download_url": f"/download/clusters/{best_cat_safe}/{saved_name}"
            }
        except Exception as e:
            mappings[fname] = {"best_category": best_cat_safe, "best_score": round(best_score, 6), "copied": False, "reason": f"save_error:{e}"}

    return JSONResponse({
        "categories": cats_safe,
        "similarity_threshold": thresh,
        "semantic_weight": semantic_weight,
        "min_size_kb": float(min_size_kb),
        "require_two_participants": bool(require_two_participants),
        "counts": counts,
        "mappings": mappings
    })


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("app:app", host="0.0.0.0", port=8000, reload=True)
