(() => {
    const basket = document.getElementById('basket');
    if (basket) {
        const update = () => {
            const total = [...basket.querySelectorAll('input[type=number]')]
                .reduce((n, input) => n + (input.valueAsNumber || 0), 0);
            basket.querySelector('output').value = '× ' + total;
            basket.querySelector('button').disabled = total < 1;
        };
        basket.addEventListener('input', update);
        update();
    }
    const start = document.querySelector('#start-count');
    if (start?.elements.scanner) {
        const refresh = () => {
            const location = start.elements.location.value;
            const scanner = start.elements.scanner;
            for (const option of scanner.options) {
                option.disabled = !!option.value && option.dataset.location !== location;
                if (option.disabled && option.selected) scanner.value = '';
            }
        };
        start.elements.location.addEventListener('change', refresh);
        refresh();
    }
    const panel = document.querySelector('[data-watch]');
    if (!panel) return;
    const countdown = panel.querySelector('[data-countdown]');
    const tick = () => {
        const s = Math.max(0, Number(countdown.dataset.countdown) - Math.floor(Date.now()/1000));
        countdown.textContent = Math.floor(s/60) + ':' + String(s%60).padStart(2, '0');
    };
    if (countdown) { tick(); setInterval(tick, 1000); }
    let dirty = false;
    document.addEventListener('input', () => { dirty = true; });
    async function watch() {
        try {
            if (document.hidden) return;
            const response = await fetch(panel.dataset.watch, {cache: 'no-store'});
            if (!response.ok || response.redirected) return;
            const state = await response.json();
            if (String(state.edit) === panel.dataset.edit) return;
            const link = panel.querySelector('.pending');
            if (dirty && state.edit !== -1) link.hidden = false;
            else location.replace(link.href);
        } catch {
            // Keep entered counts intact during a network interruption.
        } finally {
            setTimeout(watch, 1500);
        }
    }
    setTimeout(watch, 1500);
})();
