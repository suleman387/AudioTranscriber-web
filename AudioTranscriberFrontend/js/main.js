// main.js - Transcribe / Persona / Clustering UI

// Tabs
const tabButtons = document.querySelectorAll('.tab-btn');
const tabs = document.querySelectorAll('.tab');
tabButtons.forEach(btn=>{
  btn.addEventListener('click', ()=>{
    tabButtons.forEach(b=>b.classList.remove('active'));
    btn.classList.add('active');
    const tabId = btn.dataset.tab;
    tabs.forEach(t => t.classList.remove('active'));
    document.getElementById(tabId).classList.add('active');
  });
});

// If you inject window.BACKEND_URL in index.html (recommended), use it.
// Example (index.html): <script>window.BACKEND_URL = "https://your-backend.onrender.com";</script>
const BACKEND_URL = (typeof window !== 'undefined' && window.BACKEND_URL) ? window.BACKEND_URL.replace(/\/+$/, '') : '';

// Helper to build full URL for backend endpoints (if BACKEND_URL is set)
function apiUrl(path) {
  if (!path) return '';
  if (/^https?:\/\//i.test(path)) return path;
  if (BACKEND_URL) return BACKEND_URL + path;
  return path;
}

// DOM refs
const form = document.getElementById('upload-form');
const fileInput = document.getElementById('audio-file');
const progressBar = document.getElementById('progress-bar');
const progressFill = progressBar ? progressBar.querySelector('.progress-fill') : null;
const notifications = document.getElementById('notifications');

const selectorWrap = document.getElementById('transcript-selector');
const fileSelect = document.getElementById('file-select');
const container = document.getElementById('transcript-container');
const searchInput = document.getElementById('search-input');
const downloadLinks = document.getElementById('download-links');

const personaInput = document.getElementById('persona-file');
const matchBtn = document.getElementById('match-persona-btn');
const personaResults = document.getElementById('persona-results');
const scoresList = document.getElementById('persona-scores');
const bestTranscript = document.getElementById('best-transcript');
const bestDownloadLinks = document.getElementById('best-download-links');

const clusterFilesInput = document.getElementById('cluster-files');
const categoriesInput = document.getElementById('cluster-categories');
const clusterBtn = document.getElementById('cluster-btn');
const clusterThresholdInput = document.getElementById('cluster-threshold');
const clusterMinSizeSelect = document.getElementById('cluster-min-size');
const clusterRequireTwo = document.getElementById('cluster-require-two');
const clusterResults = document.getElementById('cluster-results');
const clusterSummary = document.getElementById('cluster-summary');
const clusterMapping = document.getElementById('cluster-mapping');

let resultsMap = {}; // filename -> response metadata

// small helper: toast
function notify(msg, type='info') {
  const d = document.createElement('div');
  d.className = `toast ${type}`;
  d.textContent = msg;
  document.body.appendChild(d);
  requestAnimationFrame(()=>d.classList.add('show'));
  setTimeout(()=> {
    d.classList.remove('show');
    d.addEventListener('transitionend', ()=>d.remove(), { once: true });
  }, 3500);
}

function showProgress(percent=0) {
  if (!progressBar || !progressFill) return;
  progressBar.style.display = 'block';
  progressFill.style.width = `${Math.max(0, Math.min(100, percent))}%`;
}
function hideProgress() {
  if (!progressBar || !progressFill) return;
  progressFill.style.width = '0%';
  setTimeout(()=>progressBar.style.display='none', 200);
}

// Populate dropdown after transcribe
function populateDropdown() {
  fileSelect.innerHTML = '';
  const keys = Object.keys(resultsMap);
  if (!keys.length) { selectorWrap.style.display='none'; return; }
  selectorWrap.style.display='block';
  const opt0 = document.createElement('option');
  opt0.value='';
  opt0.textContent='-- select --';
  fileSelect.appendChild(opt0);
  keys.forEach(k=>{
    const o = document.createElement('option'); o.value = k; o.textContent = k; fileSelect.appendChild(o);
  });
}

// render transcript
function renderTranscript(name, highlight=[]) {
  container.innerHTML = '';
  const data = resultsMap[name];
  if (!data) { container.innerHTML = '<p>No transcript</p>'; return; }
  const sec = document.createElement('section'); sec.className='transcript-section';
  const h = document.createElement('h2'); h.textContent = name; sec.appendChild(h);
  (data.segments || []).forEach(seg=>{
    const p = document.createElement('p');
    const ts = (typeof seg.start === 'number') ? seg.start.toFixed(2) : '0.00';
    let text = seg.text || '';
    (highlight || []).forEach(ph=>{
      if (!ph) return;
      const esc = ph.replace(/[-/\\^$*+?.()|[\]{}]/g,'\\$&');
      const re = new RegExp('\\b' + esc + '\\b', 'gi');
      text = text.replace(re, m => `<span class="highlight">${m}</span>`);
    });
    p.innerHTML = `<span class="timestamp">[${ts}s]</span> ${text}`;
    sec.appendChild(p);
  });
  container.appendChild(sec);
}

function fullDownloadUrl(url) {
  if (!url) return '#';
  if (/^https?:\/\//i.test(url)) return url;
  if (BACKEND_URL && url.startsWith('/')) return BACKEND_URL + url;
  return url;
}

function renderDownloads(name) {
  const d = resultsMap[name];
  if (!d) { downloadLinks.innerHTML=''; return; }
  const txt = fullDownloadUrl(d.txt_url || '#');
  const pdf = fullDownloadUrl(d.pdf_url || '#');
  const docx = fullDownloadUrl(d.docx_url || '#');
  const audio = d.audio_url ? fullDownloadUrl(d.audio_url) : null;
  downloadLinks.innerHTML = `
    <a href="${txt}" download ${!d.txt_url ? 'style="opacity:0.5;pointer-events:none;"' : ''}>Download TXT</a>
    <a href="${pdf}" download ${!d.pdf_url ? 'style="opacity:0.5;pointer-events:none;"' : ''}>Download PDF</a>
    <a href="${docx}" download ${!d.docx_url ? 'style="opacity:0.5;pointer-events:none;"' : ''}>Download DOCX</a>
    ${audio ? `<a href="${audio}" download>Download Audio</a>` : ''}
  `;
}

// basic search across resultsMap segments
searchInput.addEventListener('input', (e)=>{
  const term = e.target.value.trim();
  const resultsPanel = document.getElementById('search-results');
  const resultsContent = document.getElementById('results-content');
  resultsContent.innerHTML = '';
  if (!term) { resultsPanel.style.display = 'none'; const sel = fileSelect.value; if (sel) renderTranscript(sel); return; }
  const esc = term.replace(/[-/\\^$*+?.()|[\]{}]/g,'\\$&');
  const re = new RegExp('\\b' + esc + '\\b', 'i');
  let foundAny = false;
  for (const [fname, data] of Object.entries(resultsMap)) {
    const hits = (data.segments || []).filter(s => s.text && re.test(s.text));
    if (!hits.length) continue;
    foundAny = true;
    const h = document.createElement('h4'); h.textContent = fname; resultsContent.appendChild(h);
    const ul = document.createElement('ul');
    hits.forEach(seg => {
      const li = document.createElement('li');
      const ts = (typeof seg.start === 'number') ? seg.start.toFixed(2) : '0.00';
      const highlighted = seg.text.replace(re, m => `<span class="highlight">${m}</span>`);
      li.innerHTML = `<strong>[${ts}s]</strong> ${highlighted}`;
      ul.appendChild(li);
    });
    resultsContent.appendChild(ul);
  }
  if (!foundAny) resultsContent.innerHTML = '<p>No matches found.</p>';
  resultsPanel.style.display = 'block';
});

// Transcribe upload handling
form.addEventListener('submit', (ev)=>{
  ev.preventDefault();
  const files = Array.from(fileInput.files || []);
  if (!files.length) { notify('Select at least one audio file','warning'); return; }

  const fd = new FormData();
  files.forEach(f => fd.append('files', f, f.name));

  selectorWrap.style.display = 'none';
  container.innerHTML = '';
  downloadLinks.innerHTML = '';
  resultsMap = {};

  const url = apiUrl('/transcribe');
  const xhr = new XMLHttpRequest();
  xhr.open('POST', url, true);

  xhr.upload.onprogress = (event) => {
    if (event.lengthComputable) {
      const pct = Math.round((event.loaded/event.total) * 50);
      showProgress(pct);
    }
  };

  xhr.onload = async () => {
    if (xhr.status !== 200) {
      let text = xhr.responseText;
      try { text = JSON.parse(xhr.responseText); } catch(e){/*not json*/ }
      notify(`Server error: ${xhr.status}`, 'error');
      hideProgress();
      return;
    }
    showProgress(60);
    try {
      const data = JSON.parse(xhr.responseText);
      data.forEach(r => {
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
        notify('No transcripts were returned from the server', 'warning');
      }
    } catch (e) {
      console.error(e);
      notify('Invalid server response', 'error');
    } finally {
      hideProgress();
    }
  };

  xhr.onerror = () => {
    notify('Network error during upload', 'error');
    hideProgress();
  };

  notify('Uploading and transcribing...', 'info');
  showProgress(2);
  xhr.send(fd);
});

// Persona matching
matchBtn.addEventListener('click', async ()=>{
  if (!personaInput.files.length) { notify('Select a persona file (.txt or .docx)','warning'); return; }
  if (!Object.keys(resultsMap).length) { notify('Transcribe audio first','warning'); return; }

  const fd = new FormData();
  fd.append('persona_file', personaInput.files[0]);

  notify('Matching persona...', 'info');
  showProgress(5);

  try {
    const resp = await fetch(apiUrl('/match_persona'), { method: 'POST', body: fd });
    if (!resp.ok) {
      const txt = await resp.text();
      notify(`Server error: ${resp.status} - ${txt}`, 'error');
      hideProgress();
      return;
    }
    const data = await resp.json();
    scoresList.innerHTML = '';
    const matches = data.matches || {};
    for (const [fname, info] of Object.entries(matches)) {
      const li = document.createElement('li');
      const found = info.found && info.found.length ? info.found.join(', ') : 'none';
      li.innerHTML = `<strong>${fname}</strong>: ${info.score}% — Found: ${found}`;
      scoresList.appendChild(li);
    }

    if (data.best_match && data.best_match.filename) {
      const b = data.best_match;
      const bestName = b.filename;
      const matched = matches[bestName] ? matches[bestName].found || [] : [];

      if (!resultsMap[bestName]) {
        resultsMap[bestName] = {
          segments: b.segments || [],
          txt_url: b.txt_url || null,
          pdf_url: b.pdf_url || null,
          docx_url: b.docx_url || null,
          audio_url: b.audio_url || null
        };
      }

      renderTranscript(bestName, matched);
      renderDownloads(bestName);

      bestTranscript.innerHTML = '';
      const segs = b.segments || resultsMap[bestName].segments || [];
      segs.forEach(seg=>{
        const p = document.createElement('p');
        const ts = (typeof seg.start === 'number') ? seg.start.toFixed(2) : '0.00';
        let text = seg.text || '';
        (matched || []).forEach(ph=>{
          if (!ph) return;
          const esc = ph.replace(/[-/\\^$*+?.()|[\]{}]/g,'\\$&');
          const re = new RegExp('\\b' + esc + '\\b', 'gi');
          text = text.replace(re, m => `<span class="highlight">${m}</span>`);
        });
        p.innerHTML = `<span class="timestamp">[${ts}s]</span> ${text}`;
        bestTranscript.appendChild(p);
      });

      const audioUrl = b.audio_url || (resultsMap[bestName] && resultsMap[bestName].audio_url);
      if (audioUrl) {
        const audio = document.createElement('audio');
        audio.controls = true;
        audio.src = fullDownloadUrl(audioUrl);
        audio.style.display='block';
        audio.style.marginTop='8px';
        bestTranscript.appendChild(audio);
      }

      bestDownloadLinks.innerHTML = '';
      const links = [];
      if (b.txt_url || (resultsMap[bestName] && resultsMap[bestName].txt_url)) links.push(`<a href="${fullDownloadUrl(b.txt_url || resultsMap[bestName].txt_url)}" download>Download TXT</a>`);
      if (b.pdf_url || (resultsMap[bestName] && resultsMap[bestName].pdf_url)) links.push(`<a href="${fullDownloadUrl(b.pdf_url || resultsMap[bestName].pdf_url)}" download>Download PDF</a>`);
      if (b.docx_url || (resultsMap[bestName] && resultsMap[bestName].docx_url)) links.push(`<a href="${fullDownloadUrl(b.docx_url || resultsMap[bestName].docx_url)}" download>Download DOCX</a>`);
      if (audioUrl) links.push(`<a href="${fullDownloadUrl(audioUrl)}" download>Download Audio</a>`);
      bestDownloadLinks.innerHTML = links.join(' ');

      personaResults.style.display = 'block';
      notify(`Best match: ${bestName} (${b.score}%)`, 'success');
    } else {
      bestTranscript.innerHTML = '<p>No best match found.</p>';
      personaResults.style.display = 'block';
      notify('No best match found', 'warning');
    }
  } catch (err) {
    console.error(err);
    notify('Error matching persona', 'error');
  } finally {
    hideProgress();
  }
});

// Clustering (TF-IDF + semantic)
clusterBtn.addEventListener('click', async ()=>{
  const files = Array.from(clusterFilesInput.files || []);
  const categories = (categoriesInput.value || '').trim();
  const threshold = parseFloat(clusterThresholdInput.value);
  const minSizeKB = parseFloat(clusterMinSizeSelect.value || "0");
  const requireTwo = !!clusterRequireTwo.checked;

  if (!files.length) { notify('Select files/folder for clustering','warning'); return; }
  if (!categories) { notify('Provide categories','warning'); return; }
  if (isNaN(threshold) || threshold < 0 || threshold > 1) { notify('Threshold must be between 0 and 1','warning'); return; }

  const fd = new FormData();
  fd.append('categories', categories);
  fd.append('similarity_threshold', String(threshold));
  fd.append('min_size_kb', String(minSizeKB));
  fd.append('require_two_participants', requireTwo ? 'true' : 'false');

  files.forEach(f => fd.append('files', f, f.webkitRelativePath || f.name));

  notify('Uploading files for clustering...', 'info');
  showProgress(5);

  try {
    const resp = await fetch(apiUrl('/cluster'), { method: 'POST', body: fd });
    if (!resp.ok) {
      const txt = await resp.text();
      notify(`Server error: ${resp.status} ${txt}`, 'error');
      hideProgress();
      return;
    }
    const json = await resp.json();
    clusterSummary.innerHTML = `<p>Threshold: ${json.similarity_threshold} — Categories: ${json.categories.join(', ')} — Min size (KB): ${json.min_size_kb} — Req >=2 participants: ${json.require_two_participants}</p>`;
    clusterMapping.innerHTML = '';
    const table = document.createElement('table');
    table.style.width='100%';
    table.innerHTML = `<thead><tr><th>File</th><th>Category</th><th>Score</th><th>Saved/Reason</th></tr></thead>`;
    const tbody = document.createElement('tbody');
    Object.entries(json.mappings || {}).forEach(([fname, info])=>{
      const tr = document.createElement('tr');
      const saved = info.copied ? (info.download_url ? `<a href="${(BACKEND_URL? BACKEND_URL + info.download_url : info.download_url)}">Download</a>` : 'saved') : (info.reason || 'not_copied');
      tr.innerHTML = `<td style="padding:6px;border-bottom:1px solid #eee">${fname}</td>
                      <td style="padding:6px;border-bottom:1px solid #eee">${info.best_category || '-'}</td>
                      <td style="padding:6px;border-bottom:1px solid #eee">${info.best_score}</td>
                      <td style="padding:6px;border-bottom:1px solid #eee">${saved}</td>`;
      tbody.appendChild(tr);
    });
    table.appendChild(tbody);
    clusterMapping.appendChild(table);
    clusterResults.style.display = 'block';
    notify('Clustering finished', 'success');
  } catch (err) {
    console.error(err);
    notify('Error during clustering', 'error');
  } finally {
    hideProgress();
  }
});

fileSelect.addEventListener('change', ()=>{
  const selected = fileSelect.value;
  if (selected && resultsMap[selected]) {
    renderTranscript(selected);
    renderDownloads(selected);
  }
});

document.addEventListener('DOMContentLoaded', ()=>{
  selectorWrap.style.display = 'none';
  personaResults.style.display = 'none';
  document.getElementById('search-results').style.display = 'none';
  clusterResults.style.display = 'none';
});
