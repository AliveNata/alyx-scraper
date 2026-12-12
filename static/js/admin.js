/* window.ALL_PLATFORMS is injected inline by the template before this file loads */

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

function esc(s){ return s ? String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;') : '' }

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
    computeComparisons(j.usage || []);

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
        x: { grid: { color: gridC }, ticks: { color: textC, font: { size: 11 }, maxRotation: 45 }, border: { display: false } },
        y: { grid: { color: gridC }, ticks: { color: textC, font: { size: 11 } }, beginAtZero: true, border: { display: false } }
      }
    }
  });
}

function computeComparisons(usage){
  if(!usage.length){ ['compWoW','compMoM','compQoQ','compYoY'].forEach(id => setComp(id, null)); return }
  const total = usage.map(u => u.total_requests), n = total.length;
  function calcChange(a, b){
    const ca = a.reduce((x,y)=>x+y,0), cb = b.reduce((x,y)=>x+y,0);
    return cb === 0 ? (ca > 0 ? 100 : 0) : (ca - cb) / cb * 100;
  }
  setComp('compWoW', n >= 14  ? calcChange(total.slice(-7),   total.slice(-14,-7))  : null);
  setComp('compMoM', n >= 60  ? calcChange(total.slice(-30),  total.slice(-60,-30)) : null);
  setComp('compQoQ', n >= 180 ? calcChange(total.slice(-90),  total.slice(-180,-90)): null);
  setComp('compYoY', n >= 365 ? calcChange(total.slice(-182), total.slice(0,183))   : null);
}

function setComp(id, val){
  const el = document.getElementById(id);
  if(val === null){ el.textContent = '-'; el.className = 'cmp-val cmp-neutral'; return }
  el.textContent = (val > 0 ? '+' : '') + val.toFixed(1) + '%';
  el.className   = 'cmp-val ' + (val > 0 ? 'cmp-up' : val < 0 ? 'cmp-down' : 'cmp-neutral');
}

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

    const todayStr  = new Date().toDateString();
    const todayCount = _logsAll.filter(l => new Date(l.created_at).toDateString() === todayStr).length;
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
      <td style="white-space:nowrap">${esc(l.platform)}</td>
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
    if(_logsPage > 1) html += `<button class="g-btn" onclick="_logsPage--;renderLogsPage()" style="padding:5px 11px;font-size:.78rem"><i class="bi bi-chevron-left"></i></button>`;
    const lo = Math.max(1, _logsPage-2), hi = Math.min(totalPages, _logsPage+2);
    for(let p=lo; p<=hi; p++){
      html += `<button class="g-btn${p===_logsPage?' g-btn-primary':''}" onclick="_logsPage=${p};renderLogsPage()" style="padding:5px 11px;font-size:.78rem;min-width:34px">${p}</button>`;
    }
    if(_logsPage < totalPages) html += `<button class="g-btn" onclick="_logsPage++;renderLogsPage()" style="padding:5px 11px;font-size:.78rem"><i class="bi bi-chevron-right"></i></button>`;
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

async function saveSettings(){
  const use_twikit = document.getElementById('useTwikit').checked;
  const nitter_instances = document.getElementById('nitterInstances').value
    .split('\n').map(s => s.trim()).filter(Boolean);
  const msg = document.getElementById('saveMsg');
  try {
    const r = await fetch(`/api/admin/settings`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ twitter: { use_twikit, nitter_instances } })
    });
    const j = await r.json();
    msg.style.display = 'inline-flex';
    if(j.ok){
      msg.className = 'save-msg ok';
      msg.innerHTML = '<i class="bi bi-check-circle-fill"></i> Tersimpan!';
    } else {
      msg.className = 'save-msg err';
      msg.innerHTML = '<i class="bi bi-x-circle-fill"></i> Gagal menyimpan';
    }
  } catch(e){
    msg.style.display = 'inline-flex';
    msg.className = 'save-msg err';
    msg.innerHTML = '<i class="bi bi-x-circle-fill"></i> Error';
  }
  setTimeout(() => { msg.style.display = 'none'; }, 3000);
}

async function testNitter(){
  const instances = document.getElementById('nitterInstances').value
    .split('\n').map(s => s.trim()).filter(Boolean);
  const statusEl = document.getElementById('nitterTestStatus');
  statusEl.innerHTML = '<span class="nitter-badge nitter-wait"><i class="bi bi-hourglass-split"></i> Testing...</span>';
  try {
    const r = await fetch(`/api/admin/test-nitter`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ instances })
    });
    const j = await r.json();
    if(j.ok && j.results){
      const working = j.results.filter(x => x.ok).length;
      statusEl.innerHTML = working > 0
        ? `<span class="nitter-badge nitter-ok"><i class="bi bi-wifi"></i> ${working}/${j.results.length} online</span>`
        : `<span class="nitter-badge nitter-fail"><i class="bi bi-wifi-off"></i> Semua offline</span>`;
    }
  } catch(e){
    statusEl.innerHTML = '<span class="nitter-badge nitter-fail"><i class="bi bi-wifi-off"></i> Test gagal</span>';
  }
}

// ── Reddit API ──
function toggleRedditSecret(){
  const inp = document.getElementById('redditSecret');
  const icon = document.getElementById('redditEye');
  if(inp.type === 'password'){ inp.type = 'text'; icon.className = 'bi bi-eye-slash'; }
  else { inp.type = 'password'; icon.className = 'bi bi-eye'; }
}

async function loadRedditCfg(){
  try {
    const r = await fetch(`/api/admin/settings`);
    const j = await r.json(); if(!j.ok) return;
    const rd = j.config?.reddit || {};
    document.getElementById('redditId').value = rd.client_id || '';
    document.getElementById('redditSecret').value = rd.client_secret || '';
    const on = !!(rd.client_id && rd.client_secret);
    document.getElementById('redditStatusBadge').innerHTML = on
      ? '<span class="nitter-badge nitter-ok"><i class="bi bi-check-circle-fill"></i> Aktif</span>'
      : '<span class="nitter-badge nitter-fail"><i class="bi bi-x-circle-fill"></i> Belum di-set</span>';
  } catch(e){}
}

async function saveRedditCfg(){
  const btn = document.getElementById('redditSaveBtn');
  const msg = document.getElementById('redditSaveMsg');
  btn.disabled = true;
  try {
    const r = await fetch(`/api/admin/settings`, {
      method: 'POST',
      headers: {'Content-Type':'application/json'},
      body: JSON.stringify({ reddit: {
        client_id:     document.getElementById('redditId').value.trim(),
        client_secret: document.getElementById('redditSecret').value.trim(),
      }})
    });
    const j = await r.json();
    if(j.ok){ msg.style.color = '#22c55e'; msg.textContent = 'Tersimpan'; loadRedditCfg(); }
    else { msg.style.color = '#ef4444'; msg.textContent = 'Gagal simpan'; }
  } catch(e){ msg.style.color = '#ef4444'; msg.textContent = 'Error'; }
  btn.disabled = false;
  setTimeout(() => msg.textContent = '', 3000);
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

// ── YouTube API key ──
function toggleYtKey(){
  togglePw('ytKey','ytEye');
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
async function saveYtKey(){
  const btn=document.getElementById('ytSaveBtn'), msg=document.getElementById('ytSaveMsg');
  btn.disabled=true;
  try{
    const r=await fetch(`/api/admin/settings`,{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({api_keys:{youtube:document.getElementById('ytKey').value.trim()}})});
    const j=await r.json();
    if(j.ok){msg.style.color='#22c55e';msg.textContent='Tersimpan';loadYtKey();}
    else{msg.style.color='#ef4444';msg.textContent='Gagal simpan';}
  }catch(e){msg.style.color='#ef4444';msg.textContent='Error';}
  btn.disabled=false; setTimeout(()=>msg.textContent='',3000);
}

// ── Semantic Scholar API key ──
function toggleS2Key(){
  togglePw('s2Key','s2Eye');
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
async function saveS2Key(){
  const btn=document.getElementById('s2SaveBtn'), msg=document.getElementById('s2SaveMsg');
  btn.disabled=true;
  try{
    const r=await fetch(`/api/admin/settings`,{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({api_keys:{semantic_scholar:document.getElementById('s2Key').value.trim()}})});
    const j=await r.json();
    if(j.ok){msg.style.color='#22c55e';msg.textContent='Tersimpan';loadS2Key();}
    else{msg.style.color='#ef4444';msg.textContent='Gagal simpan';}
  }catch(e){msg.style.color='#ef4444';msg.textContent='Error';}
  btn.disabled=false; setTimeout(()=>msg.textContent='',3000);
}

// ── Google Vision (reverse image) ──
function toggleVisionKey(){
  togglePw('visionKey','visionEye');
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

async function saveVisionKey(){
  const btn = document.getElementById('visionSaveBtn');
  const msg = document.getElementById('visionSaveMsg');
  btn.disabled = true;
  try {
    const r = await fetch(`/api/admin/settings`, {
      method: 'POST',
      headers: {'Content-Type':'application/json'},
      body: JSON.stringify({ api_keys: { google_vision: document.getElementById('visionKey').value.trim() } })
    });
    const j = await r.json();
    if(j.ok){ msg.style.color = '#22c55e'; msg.textContent = 'Tersimpan'; loadVisionKey(); }
    else { msg.style.color = '#ef4444'; msg.textContent = 'Gagal simpan'; }
  } catch(e){ msg.style.color = '#ef4444'; msg.textContent = 'Error'; }
  btn.disabled = false;
  setTimeout(() => msg.textContent = '', 3000);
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
    document.getElementById('emailRecipient').value = em.reset_recipient || 'alivenata@gmail.com';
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

// ── Platform Status Table ──
function _statusBadge(level, label){
  const styles = {
    ready:   'background:rgba(34,197,94,.1);color:#16a34a;border:1px solid rgba(34,197,94,.25)',
    warn:    'background:rgba(245,158,11,.1);color:#d97706;border:1px solid rgba(245,158,11,.25)',
    notready:'background:rgba(239,68,68,.1);color:#dc2626;border:1px solid rgba(239,68,68,.25)',
    checking:'background:rgba(99,102,241,.08);color:var(--accent);border:1px solid rgba(99,102,241,.2)',
  };
  const icons = { ready:'', warn:'', notready:'', checking:'...' };
  return `<span style="display:inline-flex;align-items:center;gap:5px;padding:3px 10px;border-radius:20px;font-size:.72rem;font-weight:700;${styles[level]}">${icons[level]} ${label}</span>`;
}

async function loadPlatformStatus(){
  try {
    const r = await fetch(`/api/admin/platform-status`);
    const j = await r.json();
    if(!j.ok) return;
    const s = j.status;

    const rows = [
      { name:'Google News', method:'RSS Feed', methodColor:'#16a34a',
        auth:'Tidak perlu', authColor:'#16a34a',
        status: _statusBadge('ready','Ready'),
        note:'Selalu bisa, paling reliable' },
      { name:'News Sites', method:'RSS Feed', methodColor:'#16a34a',
        auth:'Tidak perlu', authColor:'#16a34a',
        status: _statusBadge('ready','Ready'),
        note:'Bing RSS + 18 media Indonesia' },
      { name:'Reddit', method:'JSON API', methodColor:'#16a34a',
        auth:'Tidak perlu', authColor:'#16a34a',
        status: _statusBadge('ready','Ready'),
        note:'Keyword English lebih banyak hasilnya' },
      { name:'Kaskus', method:'HTML Scrape', methodColor:'#d97706',
        auth:'Tidak perlu', authColor:'#16a34a',
        status: _statusBadge('warn','Limited'),
        note:'Keyword Indonesia, kadang diblokir' },
      { name:'X / Twitter', method: s.twitter ? 'twikit' : 'Nitter', methodColor: s.twitter ? '#16a34a' : '#d97706',
        auth: s.twitter ? `Login sebagai @${s.twitter_user||'?'}` : 'Nitter (tanpa login)',
        authColor: s.twitter ? '#16a34a' : '#d97706',
        status: s.twitter ? _statusBadge('ready',`Ready (@${s.twitter_user||'twikit'})`) : _statusBadge('warn','Nitter (limited)'),
        note: s.twitter ? 'twikit aktif, hasil lebih banyak & akurat' : 'Login ke X untuk hasil optimal. Nitter kadang down.' },
      { name:'Quora', method:'Mobile + GraphQL', methodColor:'#d97706',
        auth:'Tidak perlu', authColor:'#16a34a',
        status: _statusBadge('warn','Limited'),
        note:'Mobile HTML + GraphQL API + Google fallback. Konten mayoritas Bahasa Inggris.' },
      { name:'Instagram', method:'instaloader', methodColor: s.instagram ? '#16a34a' : '#dc2626',
        auth: s.instagram ? 'Logged in' : 'Belum login', authColor: s.instagram ? '#16a34a' : '#ef4444',
        status: s.instagram ? _statusBadge('ready', `Ready (@${s.instagram_user})`) : _statusBadge('notready','Not Ready - Login dulu'),
        note: s.instagram ? `Session aktif sebagai @${s.instagram_user}` : 'Buka Settings > Instagram Login' },
      { name:'Facebook', method:'mbasic + page scrape', methodColor: s.facebook_pkg ? '#d97706' : '#dc2626',
        auth:'Tidak perlu (public)', authColor:'#16a34a',
        status: s.facebook_pkg ? _statusBadge('warn','Limited (no login)') : _statusBadge('warn','Limited - install pkg'),
        note: s.facebook_pkg
          ? 'mbasic search + scrape 18 news pages. Login = hasil lebih banyak.'
          : 'Install dulu: pip install facebook-scraper' },
      { name:'Threads', method:'Internal API', methodColor:'#d97706',
        auth:'Tidak perlu', authColor:'#16a34a',
        status: _statusBadge('warn','Limited'),
        note:'GraphQL API + Google fallback. Hasil bervariasi tergantung respon server.' },
    ];

    document.getElementById('platformStatusBody').innerHTML = rows.map(row => `
      <tr style="border-bottom:1px solid var(--glass-b)">
        <td style="padding:9px 14px;font-weight:600;color:var(--t1)">${row.name}</td>
        <td style="padding:9px 14px"><span style="background:rgba(99,102,241,.08);color:${row.methodColor};padding:2px 8px;border-radius:10px;font-size:.72rem;font-weight:600">${row.method}</span></td>
        <td style="padding:9px 14px"><span style="color:${row.authColor};font-size:.82rem">${row.auth}</span></td>
        <td style="padding:9px 14px">${row.status}</td>
        <td style="padding:9px 14px;color:var(--t3);font-size:.8rem">${row.note}</td>
      </tr>`).join('');
  } catch(e) {
    document.getElementById('platformStatusBody').innerHTML =
      '<tr><td colspan="5" style="padding:14px;color:var(--t3)">Gagal memuat status</td></tr>';
  }
}

// ── Twitter / twikit ──
function toggleTwPw(){
  const inp = document.getElementById('twPass');
  const icon = document.getElementById('twEye');
  if(inp.type === 'password'){ inp.type = 'text'; icon.className = 'bi bi-eye-slash'; }
  else { inp.type = 'password'; icon.className = 'bi bi-eye'; }
}

function twSwitchTab(method){
  const isCookie = method === 'cookie';
  document.getElementById('twTabCookie').classList.toggle('active', isCookie);
  document.getElementById('twTabPassword').classList.toggle('active', !isCookie);
  document.getElementById('twMethodCookie').style.display   = isCookie ? '' : 'none';
  document.getElementById('twMethodPassword').style.display = isCookie ? 'none' : '';
}

function onTwikitToggle(){
  const on = document.getElementById('useTwikit').checked;
  const sec = document.getElementById('twLoginSection');
  const loggedIn = document.getElementById('twLoggedIn').style.display !== 'none';
  sec.style.display = (on && !loggedIn) ? '' : 'none';
}

async function checkTwitterStatus(){
  try {
    const r = await fetch(`/api/admin/twitter-status`);
    const j = await r.json();
    const loggedIn = j.ok && j.logged_in;
    document.getElementById('twLoggedIn').style.display  = loggedIn ? '' : 'none';
    const twikitOn = document.getElementById('useTwikit').checked;
    document.getElementById('twLoginSection').style.display = (twikitOn && !loggedIn) ? '' : 'none';
    if(loggedIn){
      document.getElementById('twUsername').textContent = '@' + j.username;
      document.getElementById('twStatusBadge').innerHTML =
        '<span class="nitter-badge nitter-ok"><i class="bi bi-check-circle-fill"></i> twikit aktif</span>';
    } else {
      document.getElementById('twStatusBadge').innerHTML =
        '<span class="nitter-badge nitter-wait"><i class="bi bi-broadcast"></i> Nitter mode</span>';
    }
  } catch(e){}
}

async function loginTwitter(){
  const btn = document.getElementById('twLoginBtn');
  const msg = document.getElementById('twLoginMsg');
  const useCookie = document.getElementById('twTabCookie').classList.contains('active');

  let payload;
  if(useCookie){
    const user      = document.getElementById('twCookieUser').value.trim();
    const authToken = document.getElementById('twAuthToken').value.trim();
    const ct0       = document.getElementById('twCt0').value.trim();
    if(!user || !authToken || !ct0){ alert('Isi Username, auth_token, dan ct0 dulu!'); return; }
    payload = { method: 'cookie', username: user, auth_token: authToken, ct0: ct0 };
  } else {
    const user  = document.getElementById('twUser').value.trim();
    const email = document.getElementById('twEmail').value.trim();
    const pass  = document.getElementById('twPass').value;
    if(!user || !pass){ alert('Isi username/email dan password dulu!'); return; }
    payload = { method: 'password', username: user, email: email, password: pass };
  }

  btn.disabled = true;
  btn.innerHTML = '<span style="display:inline-block;width:12px;height:12px;border:2px solid rgba(255,255,255,.3);border-top-color:#fff;border-radius:50%;animation:spin .7s linear infinite"></span> Memproses...';
  msg.style.color = 'var(--t2)';
  msg.textContent = useCookie ? 'Memverifikasi token...' : 'Menghubungi X/Twitter... (10-30 detik)';

  try {
    const r = await fetch(`/api/admin/login-twitter`, {
      method: 'POST',
      headers: {'Content-Type':'application/json'},
      body: JSON.stringify(payload)
    });
    const j = await r.json();
    if(j.ok){
      msg.style.color = '#22c55e'; msg.textContent = j.message;
      if(useCookie){ document.getElementById('twAuthToken').value = ''; document.getElementById('twCt0').value = ''; }
      else { document.getElementById('twPass').value = ''; }
      setTimeout(() => { checkTwitterStatus(); loadPlatformStatus(); }, 800);
    } else {
      msg.style.color = '#ef4444'; msg.textContent = (j.error || 'Login gagal');
    }
  } catch(e){
    msg.style.color = '#ef4444'; msg.textContent = 'Network error';
  }
  btn.disabled = false;
  btn.innerHTML = '<i class="bi bi-box-arrow-in-right"></i> Login & Simpan Cookies';
}

async function logoutTwitter(){
  if(!confirm('Hapus session Twitter/X?')) return;
  await fetch(`/api/admin/logout-twitter`, { method: 'POST' });
  checkTwitterStatus();
  loadPlatformStatus();
}

// ── Instagram Login Tab Switch ──
function igSwitchTab(method){
  const isSession = method === 'session';
  document.getElementById('igTabSession').classList.toggle('active', isSession);
  document.getElementById('igTabPassword').classList.toggle('active', !isSession);
  document.getElementById('igMethodSession').style.display  = isSession ? '' : 'none';
  document.getElementById('igMethodPassword').style.display = isSession ? 'none' : '';
}

// ── Instagram Login ──
async function checkInstagramStatus(){
  try {
    const r = await fetch(`/api/admin/instagram-status`);
    const j = await r.json();
    const loggedIn = j.ok && j.logged_in;
    document.getElementById('igLoggedIn').style.display  = loggedIn ? '' : 'none';
    document.getElementById('igLoginForm').style.display = loggedIn ? 'none' : '';
    if(loggedIn){
      document.getElementById('igUsername').textContent = '@' + j.username;
      document.getElementById('igStatusBadge').innerHTML =
        '<span class="nitter-badge nitter-ok"><i class="bi bi-check-circle-fill"></i> Logged in</span>';
    } else {
      document.getElementById('igStatusBadge').innerHTML =
        '<span class="nitter-badge nitter-fail"><i class="bi bi-x-circle-fill"></i> Belum login</span>';
    }
  } catch(e){}
}

async function loginInstagram(){
  const btn = document.getElementById('igLoginBtn');
  const msg = document.getElementById('igLoginMsg');

  const useSession = document.getElementById('igTabSession').classList.contains('active');

  let payload;
  if(useSession){
    const user      = document.getElementById('igUserSess').value.trim();
    const sessionId = document.getElementById('igSessionId').value.trim();
    if(!user || !sessionId){ alert('Isi Username dan Session ID dulu!'); return; }
    payload = { username: user, session_id: sessionId };
  } else {
    const user = document.getElementById('igUser').value.trim();
    const pass = document.getElementById('igPass').value;
    if(!user || !pass){ alert('Isi username dan password dulu!'); return; }
    payload = { username: user, password: pass };
  }

  btn.disabled = true;
  btn.innerHTML = '<span style="display:inline-block;width:12px;height:12px;border:2px solid rgba(255,255,255,.3);border-top-color:#fff;border-radius:50%;animation:spin .7s linear infinite"></span> Login...';
  msg.style.color = 'var(--t2)'; msg.textContent = 'Menghubungi Instagram...';

  try {
    const r = await fetch(`/api/admin/login-instagram`, {
      method: 'POST',
      headers: {'Content-Type':'application/json'},
      body: JSON.stringify(payload)
    });
    const j = await r.json();
    if(j.ok){
      msg.style.color = '#22c55e'; msg.textContent = j.message;
      if(useSession) document.getElementById('igSessionId').value = '';
      else document.getElementById('igPass').value = '';
      setTimeout(() => { checkInstagramStatus(); loadPlatformStatus(); }, 800);
    } else if(j.checkpoint){
      msg.style.color = '#f59e0b';
      msg.textContent = j.error;
    } else {
      msg.style.color = '#ef4444'; msg.textContent = (j.error||'Login gagal');
    }
  } catch(e){
    msg.style.color = '#ef4444'; msg.textContent = 'Network error';
  }
  btn.disabled = false;
  btn.innerHTML = '<i class="bi bi-box-arrow-in-right"></i> Login';
}

async function logoutInstagram(){
  if(!confirm('Logout dari Instagram?')) return;
  await fetch(`/api/admin/logout-instagram`, { method: 'POST' });
  checkInstagramStatus();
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
              <a href="${esc(s.url)}" target="_blank" style="color:var(--accent)">${esc((s.url||'').substring(0,60))}${(s.url||'').length>60?'...':''}</a>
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
        '<td><select onchange="updateFbStatus(' + r.id + ', this.value)" style="font-size:.78rem;padding:2px 6px;border:1px solid var(--glass-b);border-radius:4px;background:var(--glass);color:var(--t1)">' + opts + '</select></td>' +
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
