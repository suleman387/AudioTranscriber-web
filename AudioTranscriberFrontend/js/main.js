// main.js

// DOM references
const form = document.getElementById('upload-form');
const fileInput = document.getElementById('audio-file');
const progressBar = document.getElementById('progress-bar');
const notifications = document.getElementById('notifications');
const selectorWrap = document.getElementById('transcript-selector');
const fileSelect = document.getElementById('file-select');
const container = document.getElementById('transcript-container');
const searchInput = document.getElementById('search-input');
const downloadLinks = document.getElementById('download-links');

const resultsPanel = document.getElementById('search-results');
const resultsContent = document.getElementById('results-content');

const personaInput = document.getElementById('persona-file');
const matchBtn = document.getElementById('match-persona-btn');
const resultsPane = document.getElementById('persona-results');
const scoresList = document.getElementById('persona-scores');
const bestTranscript = document.getElementById('best-transcript');

let resultsMap = {}; // filename -> {segments, txt_url, pdf_url, docx_url}

// small helper: show toast
function notify(msg, type = 'info') {
  const d = document.createElement('div');
  d.className = `toast ${type}`;
  d.textContent = msg;
  notifications.appendChild(d);
  requestAnimationFrame(() => d.classList.add('show'));
  setTimeout(() => {
    d.classList.remove('show');
    d.addEventListener('transitionend', () => d.remove(), { once: true });
  }, 3000);
}

// show/hide progress
function showProgress(show=true) {
  if (show) {
    progressBar.style.display = 'block';
  } else {
    setTimeout(()=>progressBar.style.display='none', 250);
  }
}

// Populate dropdown
function populateDropdown() {
  fileSelect.innerHTML = '<option value="">Select a file...</option>';
  Object.keys(resultsMap).forEach(name => {
    const opt = document.createElement('option');
    opt.value = name;
    opt.textContent = name;
    fileSelect.appendChild(opt);
  });
  selectorWrap.style.display = 'block';
}

// Render transcript for a file into main container
function renderTranscript(name, highlightPhrases = []) {
  container.innerHTML = '';
  const data = resultsMap[name];
  if (!data) {
    container.innerHTML = '<p>No transcript.</p>';
    return;
  }
  const sec = document.createElement('section');
  sec.className = 'transcript-section';
  const h = document.createElement('h2');
  h.textContent = name;
  sec.appendChild(h);

  (data.segments || []).forEach(seg => {
    const p = document.createElement('p');
    const ts = typeof seg.start === 'number' ? seg.start.toFixed(2) : '0.00';
    let text = seg.text || '';
    if (highlightPhrases && highlightPhrases.length) {
      highlightPhrases.forEach(ph => {
        if (!ph) return;
        const esc = ph.replace(/[-/\\^$*+?.()|[\]{}]/g, '\\$&');
        const re = new RegExp('\\b' + esc + '\\b', 'gi');
        text = text.replace(re, (m) => `<span class="highlight">${m}</span>`);
      });
    }
    p.innerHTML = `<span class="timestamp">[${ts}s]</span> ${text}`;
    sec.appendChild(p);
  });

  container.appendChild(sec);
}

// Render downloads
function renderDownloads(name) {
  const d = resultsMap[name];
  if (!d) {
    downloadLinks.innerHTML = '';
    return;
  }
  downloadLinks.innerHTML = `
    <a href="${d.txt_url}" download>Download TXT</a>
    <a href="${d.pdf_url}" download>Download PDF</a>
    <a href="${d.docx_url}" download>Download DOCX</a>
  `;
}

// Global search across all files (populates resultsPanel)
function globalSearch(term) {
  resultsContent.innerHTML = '';
  if (!term) {
    resultsPanel.style.display = 'none';
    const sel = fileSelect.value;
    if (sel) renderTranscript(sel);
    return;
  }

  let foundAny = false;
  const escTerm = term.replace(/[-/\\^$*+?.()|[\]{}]/g,'\\$&');
  const re = new RegExp('\\b'+escTerm+'\\b', 'i');

  Object.entries(resultsMap).forEach(([fname, data]) => {
    const hits = (data.segments || []).filter(s => s.text && re.test(s.text));
    if (hits.length) {
      foundAny = true;
      const h = document.createElement('h4');
      h.textContent = fname;
      resultsContent.appendChild(h);
      const ul = document.createElement('ul');
      hits.forEach(seg => {
        const li = document.createElement('li');
        const ts = typeof seg.start === 'number' ? seg.start.toFixed(2) : '0.00';
        const highlighted = (seg.text || '').replace(re, (m)=>`<span class="highlight">${m}</span>`);
        li.innerHTML = `<strong>[${ts}s]</strong> ${highlighted}`;
        ul.appendChild(li);
      });
      resultsContent.appendChild(ul);
    }
  });

  if (!foundAny) resultsContent.innerHTML = '<p>No matches found across files.</p>';
  resultsPanel.style.display = 'block';
}

// events
fileSelect.addEventListener('change', () => {
  resultsPanel.style.display = 'none';
  searchInput.value = '';
  const name = fileSelect.value;
  if (name) {
    renderTranscript(name);
    renderDownloads(name);
  } else {
    container.innerHTML = '';
    downloadLinks.innerHTML = '';
  }
});

searchInput.addEventListener('input', (e) => {
  const term = e.target.value.trim();
  if (!term) {
    resultsPanel.style.display = 'none';
    const sel = fileSelect.value;
    if (sel) renderTranscript(sel);
    return;
  }
  container.innerHTML = '';
  downloadLinks.innerHTML = '';
  globalSearch(term);
});

// upload/transcribe
form.addEventListener('submit', async (ev) => {
  ev.preventDefault();
  const files = Array.from(fileInput.files || []);
  if (!files.length) {
    notify('Please select at least one audio file', 'error');
    return;
  }

  const fd = new FormData();
  files.forEach(f => fd.append('files', f));

  showProgress(true);
  resultsMap = {};
  container.innerHTML = '';
  downloadLinks.innerHTML = '';
  selectorWrap.style.display = 'none';
  resultsPanel.style.display = 'none';
  resultsPane.style.display = 'none';

  notify('Uploading and transcribing (this may take a while)...', 'info');

  try {
    const resp = await fetch('/transcribe', { method: 'POST', body: fd });
    if (!resp.ok) throw new Error(`Server returned ${resp.status}: ${resp.statusText}`);
    const results = await resp.json();
    if (!Array.isArray(results)) throw new Error('Invalid response from server');

    results.forEach(r => {
      if (r.original_filename) resultsMap[r.original_filename] = r;
    });

    if (Object.keys(resultsMap).length) {
      populateDropdown();
      const first = Object.keys(resultsMap)[0];
      fileSelect.value = first;
      renderTranscript(first);
      renderDownloads(first);
      notify('Transcription completed', 'success');
    } else {
      notify('No transcriptions returned', 'warning');
    }
  } catch (err) {
    console.error(err);
    notify(`Error: ${err.message}`, 'error');
  } finally {
    showProgress(false);
  }
});

// persona matching
matchBtn.addEventListener('click', async () => {
  if (!personaInput.files.length) {
    notify('Please choose a persona file (.txt or .docx)', 'error'); return;
  }
  if (Object.keys(resultsMap).length === 0) {
    notify('Please transcribe audio files first', 'error'); return;
  }

  const fd = new FormData();
  fd.append('persona_file', personaInput.files[0]);

  notify('Matching persona...', 'info');
  try {
    const resp = await fetch('/match_persona', { method: 'POST', body: fd });
    if (!resp.ok) throw new Error(`Server returned ${resp.status}: ${resp.statusText}`);
    const data = await resp.json();

    const matches = data.matches || {};
    scoresList.innerHTML = '';
    let bestFile = null;
    let bestScore = -1;

    for (const [fname, info] of Object.entries(matches)) {
      const li = document.createElement('li');
      const found = info.found && info.found.length ? info.found.join(', ') : 'none';
      li.innerHTML = `<strong>${fname}</strong>: ${info.score}% — Found: ${found}`;
      scoresList.appendChild(li);

      if (info.score > bestScore) {
        bestScore = info.score;
        bestFile = fname;
      }
    }

    // show best match transcript (and highlight matched phrases)
    if (data.best_match && data.best_match.filename) {
      const b = data.best_match;
      const bestName = b.filename;
      const matched = matches[bestName] ? matches[bestName].found || [] : [];
      // ensure resultsMap contains the segments (should - transcribe filled it)
      if (resultsMap[bestName]) {
        renderTranscript(bestName, matched);
        renderDownloads(bestName);
      } else {
        // fallback: use segments from best_match payload
        resultsMap[bestName] = resultsMap[bestName] || { segments: b.segments || [], txt_url: '#', pdf_url: '#', docx_url: '#' };
        renderTranscript(bestName, matched);
        renderDownloads(bestName);
      }

      // also populate persona results pane bestTranscript with highlighted segments
      bestTranscript.innerHTML = '';
      const segs = b.segments || (resultsMap[bestName] && resultsMap[bestName].segments) || [];
      segs.forEach(seg => {
        const p = document.createElement('p');
        const ts = typeof seg.start === 'number' ? seg.start.toFixed(2) : '0.00';
        let text = seg.text || '';
        matched.forEach(ph => {
          if (!ph) return;
          const esc = ph.replace(/[-/\\^$*+?.()|[\]{}]/g,'\\$&');
          const re = new RegExp('\\b'+esc+'\\b','gi');
          text = text.replace(re, (m)=>`<span class="highlight">${m}</span>`);
        });
        p.innerHTML = `<span class="timestamp">[${ts}s]</span> ${text}`;
        bestTranscript.appendChild(p);
      });

      notify(`Best match: ${bestName} (${b.score}%)`, 'success');
    } else {
      bestTranscript.innerHTML = '<p>No best match found.</p>';
      notify('No best match found', 'warning');
    }

    resultsPane.style.display = 'block';
  } catch (err) {
    console.error(err);
    notify(`Error: ${err.message}`, 'error');
  }
});

// init UI
document.addEventListener('DOMContentLoaded', () => {
  showProgress(false);
  selectorWrap.style.display = 'none';
  resultsPanel.style.display = 'none';
  resultsPane.style.display = 'none';
});
