// Same language switch as docs: CSS shows .lang-id or .lang-en from this attribute.
window.onLangChange = function(){ document.documentElement.setAttribute('data-lang', currentLang); };
document.documentElement.setAttribute('data-lang', currentLang);
