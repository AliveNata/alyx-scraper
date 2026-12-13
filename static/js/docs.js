// Sidebar labels that follow the navbar language toggle
window.PAGE_L = {
  id: { doc_fitur:'Fitur', doc_newfeat:'Fitur Baru', doc_citation:'Sitasi', doc_notif:'Notifikasi', doc_feedback:'Saran & Kritik' },
  en: { doc_fitur:'Features', doc_newfeat:'New Features', doc_citation:'Citation', doc_notif:'Notifications', doc_feedback:'Feedback' }
};
// Rich doc content swaps via a data-lang attribute + CSS (keeps HTML formatting intact)
window.onLangChange = function(){ document.documentElement.setAttribute('data-lang', currentLang); };
document.documentElement.setAttribute('data-lang', currentLang);

// Sidebar active highlight on scroll
(function(){
  const sections = document.querySelectorAll('.doc-section');
  const links = document.querySelectorAll('.sidebar a[href^="#"], .docs-mnav a[href^="#"]');
  const mnav = document.querySelector('.docs-mnav');
  let last = '';
  window.addEventListener('scroll', () => {
    let cur = '';
    sections.forEach(s => { if(window.scrollY >= s.offsetTop - 140) cur = s.id });
    if (cur === last) return;
    last = cur;
    links.forEach(a => { a.classList.toggle('active', a.getAttribute('href') === '#' + cur) });
    // keep the current section's chip visible in the mobile strip
    const chip = mnav && mnav.querySelector('a.active');
    if (chip && mnav.offsetParent) mnav.scrollTo({ left: chip.offsetLeft - 12, behavior: 'smooth' });
  }, { passive: true });
})();

// Feedback form (moved from an inline <script> for the CSP).
async function submitFeedback(e) {
  e.preventDefault();
  var btn = document.getElementById('fbSubmit');
  var msg = document.getElementById('fbMsg');
  var message = document.getElementById('fbMessage').value.trim();
  if (!message) { msg.style.color='#ef4444'; msg.textContent='Pesan tidak boleh kosong.'; return; }
  btn.disabled = true; btn.textContent = 'Mengirim...';
  msg.textContent = '';
  try {
    var res = await fetch('/api/feedback', {
      method: 'POST',
      headers: {'Content-Type':'application/json'},
      body: JSON.stringify({
        name: document.getElementById('fbName').value,
        email: document.getElementById('fbEmail').value,
        type: document.getElementById('fbType').value,
        message: message
      })
    });
    var data = await res.json();
    if (data.ok) {
      msg.style.color = '#22c55e'; msg.textContent = 'Terkirim! Terima kasih.';
      document.getElementById('feedbackForm').reset();
    } else {
      msg.style.color = '#ef4444'; msg.textContent = data.error || 'Gagal mengirim.';
    }
  } catch(err) {
    msg.style.color = '#ef4444'; msg.textContent = 'Koneksi gagal.';
  }
  btn.disabled = false; btn.textContent = 'Kirim';
}
