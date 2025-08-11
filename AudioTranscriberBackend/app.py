from fastapi import FastAPI, UploadFile, File, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pathlib import Path
from typing import List, Dict, Any
import os, uuid, shutil, aiofiles
import io
import re

from faster_whisper import WhisperModel
from fpdf import FPDF
from docx import Document
from docx import Document as DocxDocument

app = FastAPI()

# CORS (Allow all for dev; lock down in production)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# Paths
BASE_DIR = Path(__file__).resolve().parent
FRONTEND_DIR = BASE_DIR.parent / "AudioTranscriberFrontend"
if not FRONTEND_DIR.exists():
    raise RuntimeError(f"Frontend not found: {FRONTEND_DIR}")

# Serve static files
app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR), html=False), name="static")

@app.get("/", response_class=FileResponse)
def serve_index():
    return FileResponse(str(FRONTEND_DIR / "index.html"))

# Output folder
os.makedirs("transcripts", exist_ok=True)

# ffmpeg check
if shutil.which("ffmpeg") is None:
    raise RuntimeError("ffmpeg not found in PATH. Please install it.")

# Load whisper model (faster-whisper)
model = WhisperModel("base", device="cpu", compute_type="int8")

# In-memory store for transcripts (filename -> {"segments": [...]})
results_map_in_memory: Dict[str, Dict[str, Any]] = {}

# ---------------- Persona parsing & heuristics ----------------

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
        # drop leading bullet chars
        if ln[0] in "-•*":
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
            elif "tone" in k_low or "preferred_tone" in k_low:
                data["preferred_tone"] = v
            elif "weight" in k_low:
                try:
                    parts = re.split(r',|\|', v)
                    w = {}
                    for p in parts:
                        if ":" in p:
                            a,b = [x.strip() for x in p.split(":",1)]
                            w[a] = float(b)
                    if w:
                        data["weights"] = w
                except Exception:
                    pass
            else:
                data["generic_keywords"].append(v)
        else:
            data["generic_keywords"].append(ln)

    # If persona lines explicitly mention "why" or starting questions — ensure 'why' is included
    joined = " ".join(lines).lower()
    if " why " in f" {joined} " or joined.startswith("why") or "why" in joined.split():
        if "why" not in [x.lower() for x in data["strong_keywords"]]:
            data["strong_keywords"].append("why")

    # Add some contextual connectors commonly important for the "Why" persona
    contextual = ["because", "therefore", "due to", "causes", "leads to", "so", "as a result", "example", "explain", "how come", "what's the reason"]
    # If persona mentions these, promote them to moderate keywords, otherwise keep as suggestions:
    for ctx in contextual:
        if any(ctx in ln.lower() for ln in lines):
            if ctx not in [x.lower() for x in data["moderate_keywords"]]:
                data["moderate_keywords"].append(ctx)

    # Promote short generic keywords into strong keywords if none provided
    if not data["strong_keywords"] and data["generic_keywords"]:
        for g in data["generic_keywords"]:
            if len(g.split()) <= 6:
                data["strong_keywords"].append(g)

    # Normalize uniqueness & strip
    for k in ("strong_keywords", "moderate_keywords", "negative_keywords"):
        vals = data.get(k, [])
        normalized = []
        for v in vals:
            v_clean = v.strip().strip('`"\'')
            if v_clean and v_clean.lower() not in (x.lower() for x in normalized):
                normalized.append(v_clean)
        data[k] = normalized

    return data

# simple helpers for phrase matching
def normalize_text(text: str) -> str:
    return text.lower()

def phrase_present(text: str, phrase: str) -> bool:
    p = phrase.strip().lower()
    if not p:
        return False
    # exact token match (word boundary) or small phrase present
    esc = re.escape(p)
    pattern = r'\b' + esc + r'\b'
    return bool(re.search(pattern, text, flags=re.IGNORECASE))

def count_phrase_occurrences(text: str, phrase_list: List[str]) -> int:
    cnt = 0
    for ph in phrase_list:
        if phrase_present(text, ph):
            cnt += 1
    return cnt

def detect_steps_and_intro(transcript: str):
    sentences = [s.strip() for s in re.split(r'(?<=[.!?])\s+', transcript) if s.strip()]
    intro = 0
    rationale = 0
    steps = 0
    if sentences:
        first = sentences[0]
        if len(first.split()) <= 25 and any(x in first.lower() for x in ["ritual","habit","focus","tiny","two-minute","2-minute","micro","why"]):
            intro = 1
    num_matches = len(re.findall(r'(^|\n)\s*(?:\d+[\.\)]|-)\s+\w+', transcript))
    steps = min(3, num_matches)
    for s in sentences[:4]:
        if any(w in s.lower() for w in ["helps","primes","improves","attention","focus","prepare","boost","because","therefore","so","why"]):
            rationale = 1
            break
    structure_score = (min(1.0, steps / 2.0) * 0.5) + (0.25 * intro) + (0.25 * rationale)
    return {"structure_score": structure_score, "intro": bool(intro), "rationale": bool(rationale), "num_steps_detected": num_matches}

def detect_timing(transcript: str) -> int:
    return 1 if re.search(r'\b\d+\s*(?:min|mins|minute|minutes|sec|second|seconds)\b|\btwo[-\s]?minute\b|\b2[-\s]?minute\b', transcript, flags=re.I) else 0

def tone_heuristic(transcript: str) -> float:
    sentences = [s for s in re.split(r'(?<=[.!?])\s+', transcript) if s.strip()]
    if not sentences:
        return 0.0
    avg_len = sum(len(s.split()) for s in sentences) / len(sentences)
    concise = 1.0 if avg_len <= 20 else max(0.0, (40 - avg_len) / 20)
    imperatives = sum(1 for s in sentences if re.match(r'^\s*(do|take|set|write|breathe|start|silence)\b', s.strip(), flags=re.I))
    imp_score = min(1.0, imperatives / 3.0)
    return 0.6 * concise + 0.4 * imp_score

# ---------------- Transcribe endpoint (unchanged) ----------------

@app.post("/transcribe")
async def transcribe(files: List[UploadFile] = File(...)):
    results = []
    for file in files:
        if not file.content_type.startswith("audio/"):
            raise HTTPException(400, f"{file.filename}: unsupported file")
        size = file.headers.get("content-length")
        if size and int(size) > 100 * 1024 * 1024:
            raise HTTPException(413, f"{file.filename}: too large")

        tmp_name = f"tmp_{uuid.uuid4().hex}_{file.filename}"
        tmp_path = Path("transcripts") / tmp_name
        async with aiofiles.open(tmp_path, "wb") as out:
            await out.write(await file.read())

        try:
            segments, _ = model.transcribe(str(tmp_path), language="en")
        except Exception as e:
            raise HTTPException(500, f"{file.filename}: transcription failed: {e}")

        seg_dicts = [{"start": s.start, "end": s.end, "text": s.text} for s in segments]

        base = uuid.uuid4().hex
        txt_path = Path("transcripts") / f"{base}.txt"
        pdf_path = Path("transcripts") / f"{base}.pdf"
        docx_path = Path("transcripts") / f"{base}.docx"

        with open(txt_path, "w", encoding="utf-8") as t:
            for s in seg_dicts:
                t.write(f"[{s['start']:.2f} - {s['end']:.2f}] {s['text']}\n")

        pdf = FPDF(); pdf.add_page(); pdf.set_font("Arial", size=12)
        for s in seg_dicts:
            pdf.multi_cell(0, 8, f"[{s['start']:.2f}] {s['text']}")
        pdf.output(str(pdf_path))

        doc = Document()
        for s in seg_dicts:
            doc.add_paragraph(f"[{s['start']:.2f}] {s['text']}")
        doc.save(str(docx_path))

        # Save to memory for persona matching
        results_map_in_memory[file.filename] = {"segments": seg_dicts}

        results.append({
            "original_filename": file.filename,
            "segments": seg_dicts,
            "txt_url": f"/download/{txt_path.name}",
            "pdf_url": f"/download/{pdf_path.name}",
            "docx_url": f"/download/{docx_path.name}"
        })

    return JSONResponse(results)

@app.get("/download/{filename}")
def download_file(filename: str):
    path = BASE_DIR / "transcripts" / filename
    if not path.exists():
        raise HTTPException(404, "File not found.")
    return FileResponse(str(path), media_type="application/octet-stream", filename=filename)

# ---------------- Persona matching endpoint ----------------

@app.post("/match_persona")
async def match_persona(persona_file: UploadFile = File(...)):
    # read persona file as lines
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

    default_weights = {
        "keywords": 35,
        "structure": 20,
        "tone": 15,
        "timing": 10,
        "first_person_boost": 8,
        "negative_penalty": 12
    }
    weights = persona.get("weights") or default_weights

    matches: Dict[str, Any] = {}
    best_match_filename = None
    best_score = -1.0

    # make list of phrases to check
    strong_phrases = persona.get("strong_keywords", [])
    moderate_phrases = persona.get("moderate_keywords", [])
    negative_phrases = persona.get("negative_keywords", [])

    # also ensure a small set of defaults for 'why' persona
    if "why" not in [s.lower() for s in strong_phrases]:
        # only add if persona text suggests question-first; but safe to include generally
        # adding 'why' increases chance of matching 'Why' persona
        strong_phrases = list(dict.fromkeys(["why"] + strong_phrases))

    if not results_map_in_memory:
        raise HTTPException(400, "No transcripts available in memory. Run /transcribe first.")

    for filename, data in results_map_in_memory.items():
        full_text = " ".join(seg["text"] for seg in data["segments"])
        norm_text = normalize_text(full_text)

        # count phrase presence
        strong_count = count_phrase_occurrences(norm_text, strong_phrases)
        moderate_count = count_phrase_occurrences(norm_text, moderate_phrases)
        negative_count = count_phrase_occurrences(norm_text, negative_phrases)

        # which phrases actually found (list)
        found_phrases = []
        for ph in strong_phrases + moderate_phrases:
            if phrase_present(norm_text, ph):
                found_phrases.append(ph)

        # normalized keyword score (bounded [0..1])
        denom = max(1.0, len(strong_phrases))
        keyword_score = min(1.0, (strong_count * 1.0 + moderate_count * 0.5) / denom)

        struct = detect_steps_and_intro(full_text)
        timing = detect_timing(full_text)
        tone = tone_heuristic(full_text)
        fp_count = len(re.findall(r'\b(i|me|my|we|our|us)\b', norm_text))
        fp_boost = min(1.0, fp_count / 4.0)
        negative_penalty = min(1.0, negative_count / 2.0)

        # raw weighted aggregation
        raw = (
            keyword_score * weights.get("keywords", default_weights["keywords"]) +
            struct["structure_score"] * weights.get("structure", default_weights["structure"]) +
            tone * weights.get("tone", default_weights["tone"]) +
            timing * weights.get("timing", default_weights["timing"]) +
            fp_boost * weights.get("first_person_boost", default_weights["first_person_boost"])
        ) - negative_penalty * weights.get("negative_penalty", default_weights["negative_penalty"])

        sum_weights = sum(weights.values()) if isinstance(weights, dict) else sum(default_weights.values())
        final_score = max(0.0, min(100.0, (raw / sum_weights) * 100.0))

        matches[filename] = {
            "score": round(final_score, 2),
            "found": found_phrases,
            "breakdown": {
                "strong_count": strong_count,
                "moderate_count": moderate_count,
                "negative_count": negative_count,
                "keyword_score": round(keyword_score, 3),
                "structure_score": round(struct["structure_score"], 3),
                "tone_score": round(tone, 3),
                "first_person_count": fp_count
            }
        }

        if final_score > best_score:
            best_score = final_score
            best_match_filename = filename

    best_segments = results_map_in_memory.get(best_match_filename, {}).get("segments", []) if best_match_filename else []
    return JSONResponse({
        "matches": matches,
        "best_match": {
            "filename": best_match_filename,
            "score": round(best_score, 2),
            "segments": best_segments
        }
    })
