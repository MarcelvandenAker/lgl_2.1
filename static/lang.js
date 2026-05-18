/* ═══════════════════════════════════════════════════════════════
   lang.js — Let's Get Lost  |  Multilanguage engine
   Plaats dit bestand in /static/lang.js
   ═══════════════════════════════════════════════════════════════ */

const SUPPORTED_LANGS = ['en', 'nl', 'de', 'fr', 'es', 'it'];
const DEFAULT_LANG    = 'en';

let _t = {};

/* ── Taal ophalen ─────────────────────────────────────────────── */
function getLang() {
    // 1. URL parameter (komt van marketingsite)
    const urlParam = new URLSearchParams(window.location.search).get('lang');
    if (urlParam && SUPPORTED_LANGS.includes(urlParam)) {
        localStorage.setItem('lgl_lang', urlParam); // meteen opslaan
        return urlParam;
    }
    // 2. localStorage
    const stored = localStorage.getItem('lgl_lang');
    if (stored && SUPPORTED_LANGS.includes(stored)) return stored;
    // 3. Browser taal
    const browser = navigator.language?.slice(0, 2).toLowerCase();
    return SUPPORTED_LANGS.includes(browser) ? browser : DEFAULT_LANG;
}

/* ── Taal opslaan en pagina herladen ─────────────────────────── */
function setLang(lang) {
    localStorage.setItem('lgl_lang', lang);
    // Ook als cookie opslaan zodat Flask het kan lezen
    document.cookie = `lgl_lang=${lang};path=/;max-age=${365*24*3600};SameSite=Lax`;
    location.reload();
}

function toggleLangDropdown() {
    document.getElementById('langMenu').classList.toggle('open');
}

// Sluit dropdown bij klik buiten — referentie bewaard voor eventuele cleanup
function _sluitLangDropdownBuiten(e) {
    if (!document.getElementById('langDropdown')?.contains(e.target)) {
        document.getElementById('langMenu')?.classList.remove('open');
    }
}
document.addEventListener('click', _sluitLangDropdownBuiten);

/* ── Vertaling ophalen in JavaScript ─────────────────────────── */
function t(key, vars = {}) {
    let str = _t[key] !== undefined ? _t[key] : key;
    Object.entries(vars).forEach(([k, v]) => {
        str = str.replaceAll(`{${k}}`, v);
    });
    return str;
}

/* ── Vertalingen laden en toepassen ──────────────────────────── */
async function initLang() {
    const lang = getLang();

    // ?lang= parameter uit URL verwijderen zodat in-app taalwissel blijft werken
    const _params = new URLSearchParams(window.location.search);
    if (_params.has('lang')) {
        _params.delete('lang');
        const _clean = window.location.pathname +
            (_params.toString() ? '?' + _params.toString() : '') +
            window.location.hash;
        window.history.replaceState({}, '', _clean);
    }

    // Cookie sync (zodat Flask de taal kent)
    document.cookie = `lgl_lang=${lang};path=/;max-age=${365*24*3600};SameSite=Lax`;

    try {
        const resp = await fetch(`/translations/${lang}.json`);
        if (!resp.ok) throw new Error('not found');
        _t = await resp.json();
    } catch (e) {
        console.warn(`Lang '${lang}' niet gevonden, fallback naar en`);
        const resp = await fetch(`/translations/en.json`);
        _t = await resp.json();
    }

    // html lang attribuut
    document.documentElement.lang = _t.html_lang || lang;

    // Pagina titel
    const titleKey = document.body.getAttribute('data-page-title');
    if (titleKey && _t[titleKey]) document.title = _t[titleKey];

    // Tekst inhoud
    document.querySelectorAll('[data-i18n]').forEach(el => {
        const key = el.getAttribute('data-i18n');
        if (_t[key] !== undefined) el.textContent = _t[key];
    });

    // HTML inhoud (voor <strong>, <em> etc.)
    document.querySelectorAll('[data-i18n-html]').forEach(el => {
        const key = el.getAttribute('data-i18n-html');
        if (_t[key] !== undefined) el.innerHTML = _t[key];
    });

    // Placeholders
    document.querySelectorAll('[data-i18n-placeholder]').forEach(el => {
        const key = el.getAttribute('data-i18n-placeholder');
        if (_t[key] !== undefined) el.placeholder = _t[key];
    });

    // Title attributen (tooltips)
    document.querySelectorAll('[data-i18n-title]').forEach(el => {
        const key = el.getAttribute('data-i18n-title');
        if (_t[key] !== undefined) el.title = _t[key];
    });

    // Taalknop bijwerken
    _updateLangBtn();

    // Pagina-specifieke init aanroepen als die bestaat
    if (typeof onLangReady === 'function') onLangReady();
}

function _updateLangBtn() {
    const lang = getLang();
    const labels = { en: '🇬🇧 EN', nl: '🇳🇱 NL', de: '🇩🇪 DE', fr: '🇫🇷 FR', es: '🇪🇸 ES', it: '🇮🇹 IT' };

    const el = document.getElementById('langCurrent');
    if (el) el.textContent = labels[lang] || '🌐';

    document.querySelectorAll('.lang-menu button').forEach(btn => {
        const active = btn.textContent.includes(lang.toUpperCase());
        btn.style.color = active ? 'var(--white)' : 'rgba(250,248,244,.45)';
        btn.style.fontWeight = active ? 'bold' : 'normal';
        btn.style.background = 'none';
    });
}

/* ── Auto-init ───────────────────────────────────────────────── */
document.addEventListener('DOMContentLoaded', initLang);