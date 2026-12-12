/* Event delegation for markup, so no template or generated HTML needs an inline
 * on*= handler. That lets the CSP drop 'unsafe-inline' from script-src.
 *
 *   data-click="fn"   data-change="fn"   data-input="fn"   data-submit="fn"
 *   data-enter="fn"   (keydown, Enter only)
 *   data-args='["a", 2, "$value"]'   JSON; "$this" = the element, "$value" = its
 *                                    value, "$event" = the event
 *   data-stop          stop the click here (replaces event.stopPropagation())
 *   data-hide-parent-on-error   on <img>: hide the parent when the image fails
 *
 * Listeners run in the capture phase, so a data-stop element can keep the click
 * away from listeners attached directly to an ancestor (result table rows).
 * Handlers are looked up on window by name.
 */
(function(){
  var ATTR = {click: 'click', change: 'change', input: 'input', submit: 'submit', keydown: 'enter'};

  function argsFor(el, ev){
    var raw = el.getAttribute('data-args');
    var a = [];
    if(raw){
      try { a = JSON.parse(raw); } catch(e){ console.error('bad data-args', el); return null; }
    }
    return a.map(function(x){
      return x === '$this' ? el : x === '$value' ? el.value : x === '$event' ? ev : x;
    });
  }

  function handle(type){
    var key = ATTR[type];
    return function(ev){
      if(type === 'keydown' && ev.key !== 'Enter') return;
      for(var el = ev.target; el && el.nodeType === 1; el = el.parentElement){
        var name = el.dataset[key];
        if(name){
          var fn = window[name];
          if(typeof fn !== 'function'){ console.error('unknown action', name); }
          else {
            if(type === 'click' && el.tagName === 'A' && el.getAttribute('href') === '#') ev.preventDefault();
            var args = argsFor(el, ev);
            if(args) fn.apply(el, args);
          }
        }
        if(type === 'click' && el.hasAttribute('data-stop')){ ev.stopPropagation(); return; }
      }
    };
  }

  Object.keys(ATTR).forEach(function(t){ document.addEventListener(t, handle(t), true); });

  // error events don't bubble, but they do pass through the capture phase.
  document.addEventListener('error', function(ev){
    var t = ev.target;
    if(t && t.hasAttribute && t.hasAttribute('data-hide-parent-on-error') && t.parentElement){
      t.parentElement.style.display = 'none';
    }
  }, true);
})();

// Small helpers for what used to be one-line inline expressions.
function hideEl(id){ var e = document.getElementById(id); if(e) e.style.display = 'none'; }
function clickEl(id){ var e = document.getElementById(id); if(e) e.click(); }
function toggleNextDetails(el){ var d = el.nextElementSibling; if(d) d.open = !d.open; }
