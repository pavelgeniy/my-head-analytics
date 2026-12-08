/* Код отслеживания my-head-analytics. Ставится на сайт через Google Tag Manager. */
(function (w, d) {
  if (w.__mha_loaded) return;
  w.__mha_loaded = true;
  var KEY = "__KEY__", ENDPOINT = "__ENDPOINT__", DOMAIN = "__DOMAIN__";
  var DAY = 864e5, TTL = 90 * DAY;

  function rnd() {
    return (Date.now().toString(36) + Math.random().toString(36).slice(2, 10));
  }
  function cookieDomain() {
    var h = location.hostname;
    if (DOMAIN && (h === DOMAIN || h.slice(-DOMAIN.length - 1) === "." + DOMAIN)) return "; domain=." + DOMAIN;
    return "";
  }
  function getCookie(n) {
    var m = d.cookie.match(new RegExp("(?:^|; )" + n + "=([^;]*)"));
    return m ? decodeURIComponent(m[1]) : "";
  }
  function setCookie(n, v) {
    d.cookie = n + "=" + encodeURIComponent(v) + "; path=/; max-age=" + 63072000 + "; SameSite=Lax" + cookieDomain();
  }
  function store(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); } catch (e) {} }
  function load(k) { try { return JSON.parse(localStorage.getItem(k) || "null"); } catch (e) { return null; } }

  var vid = getCookie("mha_vid") || (load("mha_vid") || "");
  if (!vid) vid = rnd();
  setCookie("mha_vid", vid); store("mha_vid", vid);

  // Касание из текущего URL / реферера
  var qs = new URLSearchParams(location.search), touch = {};
  ["source", "medium", "campaign", "term", "content"].forEach(function (k) {
    if (qs.get("utm_" + k)) touch[k] = qs.get("utm_" + k);
  });
  var g = qs.get("gclid") || qs.get("gbraid") || qs.get("wbraid");
  if (g) touch.gclid = g;
  var ref = d.referrer, refHost = "";
  try { refHost = ref ? new URL(ref).hostname : ""; } catch (e) {}
  var internal = refHost && (refHost === location.hostname || (DOMAIN && refHost.slice(-DOMAIN.length) === DOMAIN));
  if (ref && !internal) touch.referrer = ref;
  var meaningful = Object.keys(touch).length > 0;
  if (meaningful) {
    touch.landing = location.href.slice(0, 500);
    touch.ts = Date.now();
    store("mha_last", touch);
    if (!load("mha_first")) store("mha_first", touch);
  }
  function lastTouch() {
    var t = load("mha_last");
    if (t && t.ts && Date.now() - t.ts > TTL) return null;
    return t;
  }

  function send(payload) {
    payload.k = KEY; payload.vid = vid; payload.url = location.href.slice(0, 1000);
    payload.touch = lastTouch() || {}; payload.first = load("mha_first") || {};
    var body = JSON.stringify(payload);
    try {
      if (navigator.sendBeacon && navigator.sendBeacon(ENDPOINT, new Blob([body], { type: "text/plain" }))) return;
    } catch (e) {}
    try { fetch(ENDPOINT, { method: "POST", body: body, keepalive: true, mode: "no-cors" }); } catch (e) {}
  }

  var sent = {};
  function lead(kind, data) {
    data = data || {};
    var sig = kind + "|" + (data.phone || data.email || data.external_id || data.href || "");
    if (sent[sig] && Date.now() - sent[sig] < 10000) return; // защита от двойной отправки
    sent[sig] = Date.now();
    send({ t: "lead", kind: kind, data: data });
  }

  // 1) Отправка форм, где есть телефон или email
  d.addEventListener("submit", function (e) {
    var f = e.target, data = {}, has = false;
    if (!f || !f.elements) return;
    for (var i = 0; i < f.elements.length; i++) {
      var el = f.elements[i], n = (el.name || el.id || "").toLowerCase(), v = (el.value || "").trim();
      if (!v || el.type === "password" || el.type === "hidden") continue;
      if (/phone|tel/.test(n) || el.type === "tel") { data.phone = v; has = true; }
      else if (/mail/.test(n) || el.type === "email") { data.email = v; has = true; }
      else if (/name|imya|imia|fio/.test(n) && !data.name) { data.name = v; }
      else if (/^(from|to)$/.test(n)) { data[n] = v; }
    }
    if (has) { data.form = f.id || f.getAttribute("name") || ""; lead("form", data); }
  }, true);

  // 2) Клики по телефону и мессенджерам
  d.addEventListener("click", function (e) {
    var a = e.target && e.target.closest ? e.target.closest("a[href]") : null;
    if (!a) return;
    var h = a.getAttribute("href") || "";
    if (/^tel:/i.test(h)) lead("call_click", { href: h });
    else if (/t\.me\/|telegram\.me|viber:|invite\.viber|wa\.me|whatsapp/i.test(h)) lead("messenger_click", { href: h });
  }, true);

  // 3) Ручной вызов, например на странице «Спасибо за бронирование»:
  //    mha('lead', 'booking', {external_id: 'A123', value: 1500, phone: '...'})
  var q = w.mha && w.mha.q ? w.mha.q : [];
  w.mha = function (cmd, kind, data) { if (cmd === "lead") lead(kind || "form", data); };
  w.mha.vid = vid;
  for (var j = 0; j < q.length; j++) w.mha.apply(null, q[j]);

  send({ t: "pv", ref: ref });
})(window, document);
