import * as api from './modules/api.js?v=1.8';
import * as ui from './modules/ui.js?v=1.8';
import * as analytics from './modules/analytics.js?v=1.8';
import { filterProducts } from './modules/filters.js';

const state = {
    products: [],
    fileName: '',
    usDollarPrice: null,
    showInARS: false,
    searchTimeout: null,
    searchAnalyticsTimeout: null,
    lastTrackedSearch: ''
};

const init = async () => {
    const t0 = performance.now();
    // 1. UI Crítica (Inmediata y no bloqueante)
    ui.setupTheme();
    lucide.createIcons();
    ui.toggleLoader(true);

    // 2. Carga de Datos (con manejo de errores individual)
    try {
        const branding = await api.loadBranding().catch(() => null);
        if (branding) {
            if (branding.siteName) {
                document.title = `${branding.siteName} - Catálogo`;
                if (ui.elements.brandName) ui.elements.brandName.textContent = branding.siteName;
            }
            if (branding.accentColor) {
                document.documentElement.style.setProperty('--accent', branding.accentColor);
            }
            const logo = branding.logoUrl || branding.logo;
            if (logo) {
                document.querySelectorAll('img[alt="Logo"]').forEach(img => img.src = logo);
            }
            const fav = branding.faviconUrl || logo;
            if (fav) {
                const link = document.querySelector('link[rel="shortcut icon"]');
                if (link) link.href = fav;
            }
            analytics.initAnalytics(branding);
        }

        const dollarData = await api.fetchDollarPrice().catch(err => {
            console.warn("Dollar API failed, but continuing...", err);
            analytics.track('frontend_error', { type: 'dollar_api_failed' });
            return null;
        });

        if (dollarData) {
            state.usDollarPrice = dollarData.venta;
            ui.updateDollarUI(dollarData);
        } else {
            // API del dolar fallo: ocultamos la caja vacia "Dolar Hoy ---" para que
            // el header no quede con un hueco visual feo. El boton de toggle queda.
            const di = document.getElementById('dollarInfo');
            if (di) di.hidden = true;
            ui.elements.currencyToggle.style.display = "flex";
        }

        const fileName = await api.fetchLatestJsonFileName();
        state.fileName = fileName;
        ui.updateDateUI(fileName);

        // Load products
        const storedName = localStorage.getItem('jsonFileName');
        const storedData = localStorage.getItem('products');
        const fromCache = Boolean(storedName === fileName && storedData);

        if (fromCache) {
            state.products = JSON.parse(storedData);
        } else {
            state.products = await api.fetchAndDecompressProducts(fileName);
            localStorage.setItem('jsonFileName', fileName);
            localStorage.setItem('products', JSON.stringify(state.products));
        }

        refreshUI();
        analytics.track('catalog_loaded', {
            file_name: fileName,
            products_count: state.products.length,
            from_cache: fromCache,
            dollar_ok: Boolean(dollarData),
            dollar_price: state.usDollarPrice,
            load_ms: Math.round(performance.now() - t0),
            theme: document.body.classList.contains('dark-mode') ? 'dark' : 'light'
        });
    } catch (error) {
        console.error("Critical initialization failed:", error);
        analytics.track('frontend_error', {
            type: 'catalog_init_failed',
            message: String(error?.message || error).slice(0, 120)
        });
        ui.elements.productTableBody.innerHTML = `<tr><td colspan="5" style="text-align:center; color: var(--error);">Error al cargar la base de datos. Verifique su conexión.</td></tr>`;
    } finally {
        ui.toggleLoader(false);
        if (ui.elements.searchInput) ui.elements.searchInput.focus();
        lucide.createIcons(); // Re-sincronizar iconos por si acaso
    }
};

const refreshUI = () => {
    const term = ui.elements.searchInput.value.trim();
    const filtered = filterProducts(state.products, term);
    ui.renderProducts(filtered, {
        showInARS: state.showInARS,
        usDollarPrice: state.usDollarPrice
    });
};

// Event Listeners
ui.elements.searchInput.addEventListener('input', () => {
    clearTimeout(state.searchTimeout);
    state.searchTimeout = setTimeout(refreshUI, 300);

    clearTimeout(state.searchAnalyticsTimeout);
    state.searchAnalyticsTimeout = setTimeout(() => {
        const term = ui.elements.searchInput.value.trim();
        if (term.length >= 2 && term !== state.lastTrackedSearch) {
            state.lastTrackedSearch = term;
            const filtered = filterProducts(state.products, term);
            analytics.track('product_search', {
                query: term,
                results_count: filtered.length,
                zero_results: filtered.length === 0,
                show_in_ars: state.showInARS
            });
        }
    }, 1500);
});

ui.elements.currencyToggle.addEventListener('click', () => {
    state.showInARS = !state.showInARS;
    ui.elements.currencyToggle.classList.toggle('active', state.showInARS);
    ui.elements.currencyToggle.innerHTML = state.showInARS 
        ? '<i data-lucide="refresh-cw" style="width: 14px; height: 14px;"></i><span>Convertir a Dólar</span>' 
        : '<i data-lucide="refresh-cw" style="width: 14px; height: 14px;"></i><span>Convertir a Pesos</span>';
    lucide.createIcons();
    analytics.track('currency_toggle', {
        to_currency: state.showInARS ? 'ARS' : 'USD',
        dollar_price: state.usDollarPrice,
        had_search_term: Boolean(ui.elements.searchInput.value.trim())
    });
    refreshUI();
});


document.addEventListener('DOMContentLoaded', init);
