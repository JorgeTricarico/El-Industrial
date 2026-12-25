import test from 'node:test';
import assert from 'node:assert/strict';
import { shouldSkipTracking, getRefSource, initAnalytics, track, isEnabled } from './analytics.js';

function makeStorage(initial = {}) {
    const store = new Map(Object.entries(initial));
    return {
        getItem: (k) => (store.has(k) ? store.get(k) : null),
        setItem: (k, v) => store.set(k, String(v)),
        removeItem: (k) => store.delete(k)
    };
}

test('shouldSkipTracking returns true for webdriver', () => {
    assert.equal(
        shouldSkipTracking({
            navigator: { webdriver: true },
            location: { hostname: 'el-industrial.netlify.app', search: '' },
            localStorage: makeStorage()
        }),
        true
    );
});

test('shouldSkipTracking returns true for localhost', () => {
    assert.equal(
        shouldSkipTracking({
            navigator: { webdriver: false },
            location: { hostname: 'localhost', search: '' },
            localStorage: makeStorage()
        }),
        true
    );
});

test('shouldSkipTracking handles ?notrack=1 and ?notrack=0', () => {
    const ls = makeStorage();
    assert.equal(
        shouldSkipTracking({
            navigator: { webdriver: false },
            location: { hostname: 'el-industrial.netlify.app', search: '?notrack=1' },
            localStorage: ls
        }),
        true
    );
    assert.equal(ls.getItem('ei_notrack'), '1');

    assert.equal(
        shouldSkipTracking({
            navigator: { webdriver: false },
            location: { hostname: 'el-industrial.netlify.app', search: '' },
            localStorage: ls
        }),
        true
    );

    assert.equal(
        shouldSkipTracking({
            navigator: { webdriver: false },
            location: { hostname: 'el-industrial.netlify.app', search: '?notrack=0' },
            localStorage: ls
        }),
        false
    );
    assert.equal(ls.getItem('ei_notrack'), null);
});

test('getRefSource reads and persists src param', () => {
    const ss = makeStorage();
    assert.equal(
        getRefSource({
            location: { search: '?src=clientes' },
            sessionStorage: ss
        }),
        'clientes'
    );
    assert.equal(
        getRefSource({
            location: { search: '' },
            sessionStorage: ss
        }),
        'clientes'
    );
    assert.equal(
        getRefSource({
            location: { search: '' },
            sessionStorage: makeStorage()
        }),
        'direct'
    );
});

test('initAnalytics without key is safe no-op and track never throws', () => {
    const ok = initAnalytics({});
    assert.equal(ok, false);
    assert.equal(isEnabled(), false);
    assert.equal(track('catalog_loaded', { a: 1 }), false);
});
