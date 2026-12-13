/* All platform names come from a JSON data block in the template (not executable, so CSP-safe). */
window.ALL_PLATFORMS = JSON.parse(document.getElementById('allPlatformsData')?.textContent || '[]');

// Server rejects POSTs to /api/admin/* without this header (CSRF guard).
(function () {
  const nativeFetch = window.fetch.bind(window);
  window.fetch = function (input, init) {
    const url = typeof input === 'string' ? input : (input && input.url) || '';
    if (url.startsWith('/api/admin/')) {
      init = Object.assign({}, init);
      const headers = new Headers(init.headers || {});
      headers.set('X-Requested-With', 'XMLHttpRequest');
      init.headers = headers;
    }
    return nativeFetch(input, init);
  };
})();

let usageChart = null;
let _logsAll = [], _logsPage = 1;
const _logsPerPage = 50;

// ── Platform Availability ──
async function loadPlatforms(){
  try{
    const r=await fetch(`/api/admin/settings`); const j=await r.json(); if(!j.ok)return;
    const disabled=new Set(j.config?.platforms_disabled||[]);
    document.getElementById('platformToggles').innerHTML=(window.ALL_PLATFORMS||[]).map(p=>
      '<label style="display:flex;align-items:center;gap:10px;cursor:pointer;font-size:.9rem">'+
      '<input type="checkbox" class="plat-toggle" value="'+p+'" '+(disabled.has(p)?'':'checked')+'>'+
      '<span>'+p+'</span></label>').join('');
  }catch(e){}
}
async function savePlatforms(){
  const btn=document.getElementById('platSaveBtn'), msg=document.getElementById('platSaveMsg');
  const disabled=[...document.querySelectorAll('.plat-toggle')].filter(c=>!c.checked).map(c=>c.value);
  btn.disabled=true;
  try{
    const r=await fetch(`/api/admin/settings`,{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({platforms_disabled:disabled})});
    const j=await r.json();
    msg.style.color=j.ok?'#22c55e':'#ef4444'; msg.textContent=j.ok?'Tersimpan':'Gagal';
  }catch(e){msg.style.color='#ef4444';msg.textContent='Error';}
  btn.disabled=false; setTimeout(()=>msg.textContent='',3000);
}

// Escapes quotes too: values are interpolated into attributes (title="...", href="...").
function esc(s){ return s!=null ? String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;').replace(/'/g,'&#39;') : '' }
function safeUrl(u){ try { const x = new URL(String(u||''), location.origin); return (x.protocol==='http:'||x.protocol==='https:') ? x.href : '#'; } catch(e){ return '#'; } }

// ── RSS Health Check ──
async function runRssHealth(){
  const btn=document.getElementById('rssHealthBtn');
  const summary=document.getElementById('rssHealthSummary');
  const result=document.getElementById('rssHealthResult');
  const tbody=document.getElementById('rssHealthBody');
  btn.disabled=true; btn.innerHTML='<i class="bi bi-hourglass-split"></i> Checking...';
  summary.textContent='Mengecek semua feed...';
  try{
    const r=await fetch('/api/admin/rss-health',{method:'POST'});
    const j=await r.json();
    if(!j.ok){summary.textContent='Error: '+(j.error||'unknown'); return;}
    const {feeds,summary:s}=j;
    summary.innerHTML=`<span style="color:${s.healthy===s.total?'#22c55e':'#f59e0b'}">${s.healthy}/${s.total} healthy</span>`;
    tbody.innerHTML=feeds.map(f=>`
      <tr>
        <td style="font-weight:600">${esc(f.name)}</td>
        <td>${f.ok
          ?'<span style="color:#22c55e;font-weight:600"><i class="bi bi-check-circle-fill"></i> '+f.status_code+'</span>'
          :'<span style="color:#ef4444;font-weight:600"><i class="bi bi-x-circle-fill"></i> '+(f.status_code||'timeout')+'</span>'
        }</td>
        <td style="text-align:right;font-variant-numeric:tabular-nums;color:var(--t2)">${f.latency_ms}ms</td>
        <td style="color:var(--t3);font-size:.78rem">${esc(f.error)||''}</td>
      </tr>`).join('');
    result.style.display='';
  }catch(e){summary.textContent='Request failed';}
  btn.disabled=false; btn.innerHTML='<i class="bi bi-arrow-repeat"></i> Re-check';
}

// ── Tab switching ──
function showTab(name){
  ['overview','logs','settings','feedback'].forEach(t => {
    document.getElementById('tab-' + t).style.display = t === name ? '' : 'none';
    document.getElementById('tab-btn-' + t).classList.toggle('active', t === name);
  });
  if(name === 'logs') loadLogs();
  if(name === 'settings') loadSettings();
  if(name === 'feedback') loadFeedback();
}

window.onThemeChange = function(){ loadStats(); };

// ── Stats ──
async function loadStats(){
  const period = document.getElementById('chartPeriod').value;
  const days   = document.getElementById('chartDays').value;
  try {
    const r = await fetch(`/api/admin/stats?period=${period}&days=${days}`);
    const j = await r.json(); if(!j.ok) return;
    const s = j.summary || {};

    document.getElementById('sTotalScrapes').textContent = (s.total_scrapes  || 0).toLocaleString();
    document.getElementById('sUniqueUsers') .textContent = (s.unique_users   || 0).toLocaleString();
    document.getElementById('sTotalResults').textContent = (s.total_results  || 0).toLocaleString();
    document.getElementById('sAvgDuration') .textContent = (s.avg_duration   || 0).toFixed(1);
    document.getElementById('sUniqueKw')    .textContent = (s.unique_keywords|| 0).toLocaleString();
    if(document.getElementById('qiToday'))  document.getElementById('qiToday').textContent  = (s.today_scrapes || 0).toLocaleString();
    if(document.getElementById('qiUsers'))  document.getElementById('qiUsers').textContent  = (s.unique_users  || 0).toLocaleString();
    if(document.getElementById('qiAvg'))    document.getElementById('qiAvg').textContent    = (s.avg_duration  || 0).toFixed(1);

    renderChart(j.usage || []);
    computeComparisons(j.usage || [], Number(days) || 90);

    const tp = j.top_platforms || [];
    document.getElementById('topPlatforms').innerHTML =
      tp.slice(0,5).map(p =>
        `<div class="top-item"><span class="top-name">${esc(p.platform)}</span><span class="top-count">${p.count}</span></div>`
      ).join('') || '<span style="font-size:.8rem;color:var(--t3)">Belum ada data</span>';

    const tk = j.top_keywords || [];
    document.getElementById('topKeywords').innerHTML =
      tk.slice(0,8).map(k =>
        `<div class="top-item"><span class="top-name">${esc(k.keyword)}</span><span class="top-count">${k.count}</span></div>`
      ).join('') || '<span style="font-size:.8rem;color:var(--t3)">Belum ada data</span>';

  } catch(e){ console.error(e) }
}

function renderChart(usage){
  const ctx    = document.getElementById('usageChart').getContext('2d');
  const isDark = document.documentElement.getAttribute('data-theme') === 'dark';
  const gridC  = isDark ? 'rgba(148,163,184,.1)' : 'rgba(0,0,0,.05)';
  const textC  = isDark ? '#cbd5e1' : '#64748b';
  if(usageChart) usageChart.destroy();
  const narrow = window.matchMedia('(max-width: 640px)').matches;
  usageChart = new Chart(ctx, {
    type: 'line',
    data: {
      labels: usage.map(u => u.period),
      datasets: [
        {
          label: 'Requests',
          data: usage.map(u => u.total_requests),
          borderColor: '#6366f1',
          backgroundColor: isDark ? 'rgba(99,102,241,.12)' : 'rgba(99,102,241,.07)',
          fill: true, tension: .38, pointRadius: 3, pointHoverRadius: 5, borderWidth: 2
        },
        {
          label: 'Unique Users',
          data: usage.map(u => u.unique_users),
          borderColor: '#10b981',
          backgroundColor: isDark ? 'rgba(16,185,129,.1)' : 'rgba(16,185,129,.06)',
          fill: true, tension: .38, pointRadius: 3, pointHoverRadius: 5, borderWidth: 2
        }
      ]
    },
    options: {
      responsive: true, maintainAspectRatio: false,
      interaction: { intersect: false, mode: 'index' },
      plugins: {
        legend: {
          labels: {
            color: textC, font: { size: 12, family: 'Inter' }, usePointStyle: true,
            pointStyle: 'circle', boxWidth: 8, boxHeight: 8
          }
        }
      },
      scales: {
        x: { grid: { color: gridC }, ticks: { color: textC, font: { size: 11 }, autoSkip: true, maxRotation: narrow ? 0 : 45, maxTicksLimit: narrow ? 5 : undefined }, border: { display: false } },
        y: { grid: { color: gridC }, ticks: { color: textC, font: { size: 11 } }, beginAtZero: true, border: { display: false } }
      }
    }
  });
}

// Compares calendar windows ending today (WIB), e.g. last 7 days vs the 7 before.
// The old version sliced the last N rows, but days without scrapes have no row.
function computeComparisons(usage, days){
  const ids = ['compWoW','compMoM','compQoQ','compYoY'];
  const daily = usage.length && /^\d{4}-\d{2}-\d{2}$/.test(usage[0].period || '');
  if(!daily){ ids.forEach(id => setComp(id, null)); return }
  const byDay = {};
  usage.forEach(u => { byDay[u.period] = u.total_requests || 0 });
  const todayMs = Date.parse(new Date(Date.now() + 7*3600e3).toISOString().slice(0,10));
  const sumRange = (from, to) => {   // days ago, inclusive from, exclusive to
    let t = 0;
    for(let i = from; i < to; i++) t += byDay[new Date(todayMs - i*864e5).toISOString().slice(0,10)] || 0;
    return t;
  };
  const change = n => {
    if(2*n > days) return null;        // not enough history fetched to compare
    const cur = sumRange(0, n), prev = sumRange(n, 2*n);
    return prev === 0 ? (cur > 0 ? 100 : 0) : (cur - prev) / prev * 100;
  };
  setComp('compWoW', change(7));
  setComp('compMoM', change(30));
  setComp('compQoQ', change(90));
  setComp('compYoY', change(365));
}

function setComp(id, val){
  const el = document.getElementById(id);
  if(val === null){ el.textContent = '-'; el.className = 'cmp-val cmp-neutral'; return }
  el.textContent = (val > 0 ? '+' : '') + val.toFixed(1) + '%';
  el.className   = 'cmp-val ' + (val > 0 ? 'cmp-up' : val < 0 ? 'cmp-down' : 'cmp-neutral');
}

function logsGoTo(p){ _logsPage = p; renderLogsPage(); }

// ── Logs ──
async function loadLogs(){
  const action = document.getElementById('logAction').value;
  const from   = document.getElementById('logFrom').value;
  const to     = document.getElementById('logTo').value;
  let url = `/api/admin/logs?limit=500`;
  if(action) url += '&action=' + action;
  if(from)   url += '&date_from=' + from;
  if(to)     url += '&date_to=' + to;
  try {
    const r = await fetch(url), j = await r.json(); if(!j.ok) return;
    _logsAll = j.logs || [];
    _logsPage = 1;

    // created_at arrives already in WIB ('YYYY-MM-DD HH:MM:SS'): compare with today in WIB.
    const todayWib  = new Date(Date.now() + 7*3600e3).toISOString().slice(0,10);
    const todayCount = _logsAll.filter(l => (l.created_at||'').slice(0,10) === todayWib).length;
    document.getElementById('sToday').textContent = todayCount;

    renderLogsPage();
  } catch(e){ console.error(e) }
}

function renderLogsPage(){
  const badgeCls = {
    scrape: 'act-scrape', image_scrape: 'act-image_scrape',
    image_search: 'act-image_search', image_upload: 'act-image_upload'
  };
  const total = _logsAll.length;
  const totalPages = Math.max(1, Math.ceil(total / _logsPerPage));
  if(_logsPage > totalPages) _logsPage = totalPages;
  const start = (_logsPage - 1) * _logsPerPage;
  const page = _logsAll.slice(start, start + _logsPerPage);

  document.getElementById('logsBody').innerHTML = page.map((l, i) => `
    <tr>
      <td style="color:var(--t3);font-size:.75rem">${start + i + 1}</td>
      <td style="white-space:nowrap;font-size:.77rem;color:var(--t2);font-family:monospace">${esc(l.created_at)}</td>
      <td><span class="act-badge ${badgeCls[l.action]||'act-scrape'}">${esc(l.action)}</span></td>
      <td style="max-width:150px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap" title="${esc(l.keyword)}">${esc(l.keyword)}</td>
      <td>${esc(String(l.platform||'').split(',').join(', '))}</td>
      <td>${esc(l.location)}</td>
      <td style="font-weight:700;color:var(--accent)">${esc(l.results_count)}</td>
      <td style="white-space:nowrap">${esc((l.duration_seconds||0).toFixed(1))}s</td>
      <td style="font-family:monospace;font-size:.77rem;white-space:nowrap">${esc(l.ip_address)}</td>
      <td style="max-width:160px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--t2);font-size:.76rem"
          title="${esc(l.user_agent)}">${esc((l.user_agent||'').substring(0,30))}</td>
    </tr>
  `).join('') || '<tr><td colspan="10" style="text-align:center;padding:20px;color:var(--t3)">Belum ada log.</td></tr>';

  const info = document.getElementById('logsPageInfo');
  if(info) info.textContent = total ? `${start+1}-${Math.min(start+_logsPerPage,total)} dari ${total} entri` : '0 entri';

  const btns = document.getElementById('logsBtns');
  if(btns){
    let html = '';
    if(_logsPage > 1) html += `<button class="g-btn" data-click="logsGoTo" data-args="[${_logsPage-1}]" style="padding:5px 11px;font-size:.78rem"><i class="bi bi-chevron-left"></i></button>`;
    const lo = Math.max(1, _logsPage-2), hi = Math.min(totalPages, _logsPage+2);
    for(let p=lo; p<=hi; p++){
      html += `<button class="g-btn${p===_logsPage?' g-btn-primary':''}" data-click="logsGoTo" data-args="[${p}]" style="padding:5px 11px;font-size:.78rem;min-width:34px">${p}</button>`;
    }
    if(_logsPage < totalPages) html += `<button class="g-btn" data-click="logsGoTo" data-args="[${_logsPage+1}]" style="padding:5px 11px;font-size:.78rem"><i class="bi bi-chevron-right"></i></button>`;
    btns.innerHTML = html;
  }
}

// ── Settings ──
async function loadSettings(){
  loadPlatforms();
  loadEmailConfig();
  loadVisionKey();
  loadS2Key();
  loadYtKey();
  loadTickerSpeed();
}

// ── Generic API key helpers (used by Vision, S2, YouTube cards) ──
function togglePw(inputId, iconId) {
  const inp = document.getElementById(inputId);
  const ico = document.getElementById(iconId);
  if (inp.type === 'password') { inp.type = 'text'; ico.className = 'bi bi-eye-slash'; }
  else { inp.type = 'password'; ico.className = 'bi bi-eye'; }
}

async function saveApiKey(keyName, inputId, badgeId, msgId) {
  const val = document.getElementById(inputId).value.trim();
  const msg = document.getElementById(msgId);
  msg.style.color = 'var(--t3)'; msg.textContent = 'Menyimpan...';
  try {
    const res = await fetch('/api/admin/settings', {
      method: 'POST', headers: {'Content-Type':'application/json'},
      body: JSON.stringify({api_keys: {[keyName]: val}})
    });
    const data = await res.json();
    if (data.ok) {
      msg.style.color = '#22c55e'; msg.textContent = 'Tersimpan!';
      // Refresh the badge for this key without re-fetching all settings
      const badge = document.getElementById(badgeId);
      if (badge) badge.innerHTML = val
        ? '<span class="nitter-badge nitter-ok"><i class="bi bi-check-circle-fill"></i> Aktif</span>'
        : '<span class="nitter-badge nitter-fail"><i class="bi bi-x-circle-fill"></i> Belum di-set</span>';
      setTimeout(() => msg.textContent = '', 3000);
    } else {
      msg.style.color = '#ef4444'; msg.textContent = data.error || 'Gagal';
    }
  } catch(e) { msg.style.color = '#ef4444'; msg.textContent = 'Error'; }
}

async function loadYtKey(){
  try{
    const r=await fetch(`/api/admin/settings`); const j=await r.json(); if(!j.ok)return;
    const key=j.config?.api_keys?.youtube||'';
    document.getElementById('ytKey').value=key?'********':'';
    document.getElementById('ytStatusBadge').innerHTML=key
      ?'<span class="nitter-badge nitter-ok"><i class="bi bi-check-circle-fill"></i> Aktif</span>'
      :'<span class="nitter-badge nitter-fail"><i class="bi bi-x-circle-fill"></i> Belum di-set</span>';
  }catch(e){}
}
async function loadS2Key(){
  try{
    const r=await fetch(`/api/admin/settings`); const j=await r.json(); if(!j.ok)return;
    const key=j.config?.api_keys?.semantic_scholar||'';
    document.getElementById('s2Key').value=key?'********':'';
    document.getElementById('s2StatusBadge').innerHTML=key
      ?'<span class="nitter-badge nitter-ok"><i class="bi bi-check-circle-fill"></i> Aktif</span>'
      :'<span class="nitter-badge nitter-fail"><i class="bi bi-x-circle-fill"></i> Belum di-set</span>';
  }catch(e){}
}
async function loadVisionKey(){
  try {
    const r = await fetch(`/api/admin/settings`);
    const j = await r.json(); if(!j.ok) return;
    const key = j.config?.api_keys?.google_vision || '';
    document.getElementById('visionKey').value = key ? '********' : '';
    document.getElementById('visionStatusBadge').innerHTML = key
      ? '<span class="nitter-badge nitter-ok"><i class="bi bi-check-circle-fill"></i> Aktif</span>'
      : '<span class="nitter-badge nitter-fail"><i class="bi bi-x-circle-fill"></i> Belum di-set</span>';
  } catch(e){}
}

// ── Email Config ──
function toggleEmailPw(){
  const inp = document.getElementById('emailAppPw');
  const icon = document.getElementById('emailEye');
  if(inp.type === 'password'){ inp.type = 'text'; icon.className = 'bi bi-eye-slash'; }
  else { inp.type = 'password'; icon.className = 'bi bi-eye'; }
}

async function loadEmailConfig(){
  try {
    const r = await fetch(`/api/admin/settings`);
    const j = await r.json(); if(!j.ok) return;
    const em = j.config?.email || {};
    document.getElementById('emailUser').value = em.gmail_user || '';
    document.getElementById('emailAppPw').value = em.gmail_app_password || '';
    document.getElementById('emailRecipient').value = em.reset_recipient || '';
    document.getElementById('smtpHost').value = em.smtp_host || 'smtp.gmail.com';
    document.getElementById('smtpPort').value = em.smtp_port || 465;

    const configured = !!(em.gmail_user && em.gmail_app_password);
    document.getElementById('emailStatusBadge').innerHTML = configured
      ? '<span class="nitter-badge nitter-ok"><i class="bi bi-check-circle-fill"></i> Configured</span>'
      : '<span class="nitter-badge nitter-fail"><i class="bi bi-x-circle-fill"></i> Belum dikonfigurasi</span>';
  } catch(e){}
}

async function saveEmailConfig(){
  const btn = document.getElementById('emailSaveBtn');
  const msg = document.getElementById('emailSaveMsg');
  btn.disabled = true;
  try {
    const r = await fetch(`/api/admin/settings`, {
      method: 'POST',
      headers: {'Content-Type':'application/json'},
      body: JSON.stringify({ email: {
        gmail_user:         document.getElementById('emailUser').value.trim(),
        gmail_app_password: document.getElementById('emailAppPw').value.trim(),
        reset_recipient:    document.getElementById('emailRecipient').value.trim(),
        smtp_host:          document.getElementById('smtpHost').value.trim() || 'smtp.gmail.com',
        smtp_port:          parseInt(document.getElementById('smtpPort').value || '465', 10) || 465,
      }})
    });
    const j = await r.json();
    if(j.ok){
      msg.style.color = '#22c55e'; msg.textContent = 'Tersimpan';
      loadEmailConfig();
    } else {
      msg.style.color = '#ef4444'; msg.textContent = 'Gagal simpan';
    }
  } catch(e){ msg.style.color = '#ef4444'; msg.textContent = 'Error'; }
  btn.disabled = false;
  setTimeout(() => msg.textContent = '', 3000);
}

async function testEmail(){
  const btn = document.getElementById('emailTestBtn');
  const msg = document.getElementById('emailSaveMsg');
  btn.disabled = true;
  btn.innerHTML = '<span style="display:inline-block;width:12px;height:12px;border:2px solid var(--glass-b);border-top-color:var(--t1);border-radius:50%;animation:spin .7s linear infinite"></span> Mengirim...';
  try {
    const r = await fetch(`/api/admin/test-email`, { method: 'POST' });
    const j = await r.json();
    if(j.ok){
      msg.style.color = '#22c55e';
      msg.textContent = `Email terkirim ke ${j.recipient}`;
    } else {
      msg.style.color = '#ef4444';
      msg.textContent = (j.error || 'Gagal');
    }
  } catch(e){ msg.style.color = '#ef4444'; msg.textContent = 'Network error'; }
  btn.disabled = false;
  btn.innerHTML = '<i class="bi bi-send"></i> Test Kirim Email';
  setTimeout(() => msg.textContent = '', 5000);
}

// ── Scraper Diagnostics ──
async function runDiag(){
  const platform = document.getElementById('diagPlatform').value;
  const keyword  = document.getElementById('diagKeyword').value.trim() || 'indonesia';
  const btn      = document.getElementById('diagBtn');
  const resEl    = document.getElementById('diagResult');
  const logEl    = document.getElementById('diagLog');
  const sampleEl = document.getElementById('diagSample');

  btn.disabled = true;
  btn.innerHTML = '<span style="display:inline-block;width:13px;height:13px;border:2px solid rgba(255,255,255,.3);border-top-color:#fff;border-radius:50%;animation:spin .7s linear infinite"></span> Testing...';
  resEl.style.display = '';
  logEl.textContent = `Testing [${platform}] keyword="${keyword}"...\n`;
  sampleEl.innerHTML = '';

  try {
    const r = await fetch(`/api/admin/test-scraper`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ platform, keyword })
    });
    const j = await r.json();

    const logLines = (j.log || []).join('\n');
    logEl.textContent = logLines || '(no log)';
    logEl.scrollTop = logEl.scrollHeight;

    if(j.ok){
      const countColor = j.count > 0 ? '#22c55e' : '#ef4444';
      sampleEl.innerHTML = `<div style="margin-bottom:8px;font-weight:700;color:${countColor}">
        ${j.count > 0 ? '' : ''} ${j.count} hasil ditemukan</div>`;
      if(j.sample && j.sample.length){
        sampleEl.innerHTML += j.sample.map(s =>
          `<div style="padding:7px 0;border-bottom:1px solid var(--glass-b)">
            <div style="font-weight:600;font-size:.82rem;color:var(--t1)">${esc(s.title)}</div>
            <div style="font-size:.76rem;color:var(--t3);margin-top:2px">
              <a href="${esc(safeUrl(s.url))}" target="_blank" rel="noopener noreferrer" style="color:var(--accent)">${esc((s.url||'').substring(0,60))}${(s.url||'').length>60?'...':''}</a>
            </div>
          </div>`
        ).join('');
      }
    } else {
      sampleEl.innerHTML = `<div style="color:#ef4444;font-weight:600">Error: ${esc(j.error||'Unknown error')}</div>`;
    }
  } catch(e){
    logEl.textContent += '\nRequest failed: ' + e.message;
    sampleEl.innerHTML = `<div style="color:#ef4444">Network error</div>`;
  }

  btn.disabled = false;
  btn.innerHTML = '<i class="bi bi-play-fill"></i> Test';
}

// ── Ticker Speed ──
function updateTickerSpeed(val){
  val = parseInt(val, 10);
  const el = document.getElementById('tickerSpeedVal');
  if(el) el.textContent = val;
  try { localStorage.setItem('tickerDuration', val); } catch(e){}
  const track = document.querySelector('.ticker-track');
  if(track) track.style.animationDuration = val + 's';
}

function loadTickerSpeed(){
  let val = 180;
  try { const s = localStorage.getItem('tickerDuration'); if(s) val = parseInt(s,10); } catch(e){}
  const slider = document.getElementById('tickerSpeedSlider');
  if(slider){ slider.value = val; }
  const el = document.getElementById('tickerSpeedVal');
  if(el) el.textContent = val;
  const track = document.querySelector('.ticker-track');
  if(track) track.style.animationDuration = val + 's';
}

loadStats();

// ── Feedback ──
function loadFeedback() {
  var status = document.getElementById('fbStatusFilter').value;
  var url = '/api/admin/feedback' + (status ? '?status=' + status : '');
  fetch(url).then(function(r){ return r.json(); }).then(function(rows) {
    var body = document.getElementById('fbTableBody');
    var count = document.getElementById('fbCount');
    count.textContent = rows.length + ' entri';
    if (!rows.length) {
      body.innerHTML = '<tr><td colspan="8" style="text-align:center;color:var(--t3)">Belum ada feedback.</td></tr>';
      return;
    }
    var typeLabel = {saran:'Saran',kritik:'Kritik',bug:'Bug',lainnya:'Lainnya'};
    var statusOpts = ['baru','dibaca','ditindaklanjuti'];
    body.innerHTML = rows.map(function(r) {
      var typeCls = r.type === 'bug' ? 'badge-remove' : r.type === 'kritik' ? 'badge-fix' : 'badge-new';
      var opts = statusOpts.map(function(s){
        return '<option value="' + s + '"' + (s === r.status ? ' selected' : '') + '>' + s + '</option>';
      }).join('');
      return '<tr>' +
        '<td>' + r.id + '</td>' +
        '<td>' + esc(r.name || '-') + '</td>' +
        '<td style="font-size:.8rem">' + esc(r.email || '-') + '</td>' +
        '<td><span class="' + typeCls + '" style="font-size:.72rem">' + esc(typeLabel[r.type] || r.type) + '</span></td>' +
        '<td style="max-width:280px;white-space:normal;font-size:.84rem">' + esc(r.message) + '</td>' +
        '<td style="font-size:.78rem;color:var(--t3)">' + esc(r.ip_address || '-') + '</td>' +
        '<td style="font-size:.78rem;color:var(--t3)">' + (r.created_at ? r.created_at.slice(0,16) : '-') + '</td>' +
        '<td><select data-change="updateFbStatus" data-args="[' + Number(r.id) + ',&quot;$value&quot;]" style="font-size:.78rem;padding:2px 6px;border:1px solid var(--glass-b);border-radius:4px;background:var(--glass);color:var(--t1)">' + opts + '</select></td>' +
        '</tr>';
    }).join('');
  }).catch(function() {
    document.getElementById('fbTableBody').innerHTML = '<tr><td colspan="8" style="text-align:center;color:#ef4444">Gagal memuat data.</td></tr>';
  });
}

function updateFbStatus(id, status) {
  fetch('/api/admin/feedback/' + id + '/status', {
    method: 'POST',
    headers: {'Content-Type':'application/json'},
    body: JSON.stringify({status: status})
  });
}
