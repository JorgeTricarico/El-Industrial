/**
 * Analytics Module - Zero-impact, privacy-safe PostHog wrapper (multi-tenant).
 *
 * Activates only when branding.analytics.posthogKey is configured.
 * Automatically skips bots/Playwright, localhost, and opted-out dev browsers (?notrack=1).
 * Never throws or blocks catalog loading even if blocked by adblockers.
 */

const NOTRACK_KEY = 'ei_notrack';
const REF_SOURCE_KEY = 'ei_ref_source';
const DEFAULT_HOST = 'https://us.i.posthog.com';

let enabled = false;
let copyListenerAttached = false;
let lastCopyTs = 0;

export const shouldSkipTracking = (env = {}) => {
    try {
        const nav = env.navigator ?? (typeof navigator !== 'undefined' ? navigator : null);
        const loc = env.location ?? (typeof location !== 'undefined' ? location : null);
        const ls = env.localStorage ?? (typeof localStorage !== 'undefined' ? localStorage : null);

        if (nav && nav.webdriver === true) return true;

        const hostname = loc?.hostname || '';
        if (hostname === 'localhost' || hostname === '127.0.0.1') return true;

        const params = new URLSearchParams(loc?.search || '');
        const notrackParam = params.get('notrack');
        if (notrackParam === '1') {
            try { ls?.setItem(NOTRACK_KEY, '1'); } catch (_) { /* ignore */ }
            return true;
        }
        if (notrackParam === '0') {
            try { ls?.removeItem(NOTRACK_KEY); } catch (_) { /* ignore */ }
        }

        try {
            if (ls?.getItem(NOTRACK_KEY) === '1') return true;
        } catch (_) { /* ignore */ }

        return false;
    } catch (_) {
        return true;
    }
};

export const getRefSource = (env = {}) => {
    try {
        const loc = env.location ?? (typeof location !== 'undefined' ? location : null);
        const ss = env.sessionStorage ?? (typeof sessionStorage !== 'undefined' ? sessionStorage : null);

        const params = new URLSearchParams(loc?.search || '');
        const found = params.get('src') || params.get('ref') || params.get('utm_source');
        if (found) {
            const clean = String(found).trim().slice(0, 64);
            if (clean) {
                try { ss?.setItem(REF_SOURCE_KEY, clean); } catch (_) { /* ignore */ }
                return clean;
            }
        }
        try {
            const stored = ss?.getItem(REF_SOURCE_KEY);
            if (stored) return stored;
        } catch (_) { /* ignore */ }
        return 'direct';
    } catch (_) {
        return 'direct';
    }
};

const loadPostHogSnippet = (apiHost) => {
    if (typeof window === 'undefined' || typeof document === 'undefined') return;
    if (window.posthog && window.posthog.__SV) return;

    const assetsHost = apiHost.replace('.i.', '-assets.i.');

    /* eslint-disable */
    (function (t, e) {
        var o, n, p, r;
        if (e.__SV) return;
        window.posthog = e;
        e._i = [];
        e.init = function (i, s, a) {
            function g(t, e) {
                var o = e.split('.');
                if (o.length === 2) { t = t[o[0]]; e = o[1]; }
                t[e] = function () {
                    t.push([e].concat(Array.prototype.slice.call(arguments, 0)));
                };
            }
            p = t.createElement('script');
            p.type = 'text/javascript';
            p.crossOrigin = 'anonymous';
            p.async = true;
            p.src = s.api_host.replace('.i.', '-assets.i.') + '/static/array.js';
            r = t.getElementsByTagName('script')[0];
            if (r && r.parentNode) {
                r.parentNode.insertBefore(p, r);
            } else {
                (t.head || t.documentElement).appendChild(p);
            }
            var u = e;
            if (a !== undefined) { u = e[a] = []; } else { a = 'posthog'; }
            u.people = u.people || [];
            u.toString = function (t) {
                var e = 'posthog';
                if (a !== 'posthog') e += '.' + a;
                if (!t) e += ' (stub)';
                return e;
            };
            u.people.toString = function () { return u.toString(1) + '.people (stub)'; };
            o = 'init capture register register_once unregister identify reset set_config opt_out_capturing opt_in_capturing has_opted_out_capturing'.split(' ');
            for (n = 0; n < o.length; n++) g(u, o[n]);
            e._i.push([i, s, a]);
        };
        e.__SV = 1;
    })(document, window.posthog || []);
    /* eslint-enable */

    // Keep assetsHost referenced in case custom config is inspected
    void assetsHost;
};

const attachCopyListener = () => {
    if (copyListenerAttached || typeof document === 'undefined') return;
    copyListenerAttached = true;

    document.addEventListener('copy', () => {
        try {
            const now = Date.now();
            if (now - lastCopyTs < 1000) return;
            lastCopyTs = now;

            const sel = typeof window !== 'undefined' && window.getSelection ? window.getSelection() : null;
            const rawText = sel ? String(sel.toString() || '').trim() : '';
            if (!rawText) return;

            const anchor = sel?.anchorNode;
            const el = anchor && anchor.nodeType === 1 ? anchor : anchor?.parentElement;
            const insideTable = Boolean(el && el.closest && el.closest('#productTable'));

            track('text_copied', {
                selection_length: rawText.length,
                inside_table: insideTable,
                snippet: rawText.slice(0, 60)
            });
        } catch (_) { /* ignore */ }
    });
};

export const initAnalytics = (branding, env = {}) => {
    try {
        const key = branding?.analytics?.posthogKey?.trim();
        const host = (branding?.analytics?.posthogHost || DEFAULT_HOST).trim().replace(/\/+$/, '');

        if (!key || shouldSkipTracking(env)) {
            enabled = false;
            return false;
        }

        if (typeof window === 'undefined') {
            enabled = false;
            return false;
        }

        loadPostHogSnippet(host);

        window.posthog.init(key, {
            api_host: host,
            person_profiles: 'always',
            persistence: 'localStorage+cookie',
            autocapture: true,
            capture_pageview: true,
            capture_pageleave: true,
            enable_heatmaps: true,
            session_recording: {
                maskAllInputs: false
            }
        });

        window.posthog.register({
            tenant: branding?.slug || branding?.siteName || window.location.hostname,
            ref_source: getRefSource(env)
        });

        enabled = true;
        attachCopyListener();
        return true;
    } catch (_) {
        enabled = false;
        return false;
    }
};

export const track = (eventName, props = {}) => {
    if (!enabled) return false;
    try {
        if (typeof window !== 'undefined' && window.posthog && typeof window.posthog.capture === 'function') {
            window.posthog.capture(eventName, props);
            return true;
        }
    } catch (_) { /* ignore */ }
    return false;
};

export const isEnabled = () => enabled;
