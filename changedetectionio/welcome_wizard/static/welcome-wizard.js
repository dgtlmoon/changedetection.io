// First-run setup pages: comforts only, every step works as a plain form without this file.
(() => {
    const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;

    // ---- Password: generate, copy, a bar that fills as the password gets better ----
    const password = document.getElementById('setup-password');
    if (password) {
        const generate = document.getElementById('setup-password-generate');
        const copy = document.getElementById('setup-password-copy');
        const bar = document.getElementById('setup-strength-bar');
        const alphabet = password.dataset.alphabet;
        const length = parseInt(password.dataset.length, 10) || 20;

        const randomChars = (count) => {
            // Rejection sampling, so every character of the alphabet is as likely as any other
            const out = [];
            const limit = 256 - (256 % alphabet.length);
            while (out.length < count) {
                const bytes = new Uint8Array(count * 2);
                crypto.getRandomValues(bytes);
                for (const b of bytes) {
                    if (b < limit && out.length < count) {
                        out.push(alphabet[b % alphabet.length]);
                    }
                }
            }
            return out;
        };

        const generated = () => {
            for (;;) {
                const chars = randomChars(length);
                if (chars.some((c) => /[0-9]/.test(c)) && chars.some((c) => /[a-z]/i.test(c))) {
                    return chars.join('');
                }
            }
        };

        const score = (value) => {
            if (!value) {
                return 0;
            }
            let kinds = 0;
            for (const re of [/\p{Ll}/u, /\p{Lu}/u, /\p{N}/u, /[^\p{L}\p{N}\s]/u]) {
                kinds += re.test(value) ? 1 : 0;
            }
            return Math.min(1, (value.length / 20) * 0.7 + (kinds / 4) * 0.3);
        };

        const refresh = () => {
            const s = score(password.value);
            bar.style.width = `${Math.round(s * 100)}%`;
            bar.dataset.level = s > 0.75 ? 'strong' : (s > 0.45 ? 'fair' : 'weak');
            // Something to copy only when it can be read
            copy.hidden = !(password.type === 'text' && password.value);
        };

        // The characters settle one after the other, left to right
        const roll = (target) => {
            if (reducedMotion) {
                password.value = target;
                refresh();
                return;
            }
            const started = performance.now();
            const perChar = 22;
            const frame = (now) => {
                const settled = Math.min(target.length, Math.floor((now - started) / perChar));
                password.value = target.slice(0, settled) + randomChars(target.length - settled).join('');
                refresh();
                if (settled < target.length) {
                    requestAnimationFrame(frame);
                }
            };
            requestAnimationFrame(frame);
        };

        generate.addEventListener('click', (e) => {
            e.preventDefault();
            password.type = 'text';
            password.classList.add('is-generated');
            roll(generated());
        });

        copy.addEventListener('click', async () => {
            try {
                await navigator.clipboard.writeText(password.value);
            } catch (err) {
                password.select();
                document.execCommand('copy');
            }
            copy.classList.add('is-copied');
            setTimeout(() => copy.classList.remove('is-copied'), 1600);
        });

        password.addEventListener('input', refresh);
        refresh();
    }

    // ---- Theme: the page wears the one that is picked, there and then ("Next" is what saves it) ----
    const themes = document.querySelectorAll('.setup-theme input[name="skin"]');
    if (themes.length) {
        const wear = (input) => {
            document.querySelectorAll('link[data-skin-link]').forEach((link) => link.remove());
            for (const href of [input.dataset.css, input.dataset.stylesheet]) {
                if (href) {
                    const link = document.createElement('link');
                    link.rel = 'stylesheet';
                    link.href = href;
                    link.dataset.skinLink = '';
                    document.head.appendChild(link);
                }
            }
            if (input.value) {
                document.documentElement.dataset.skin = input.value;
            } else {
                delete document.documentElement.dataset.skin;
            }
        };
        themes.forEach((input) => input.addEventListener('change', () => wear(input)));
        // A choice the browser kept from before (back, reload) is worn too
        const picked = document.querySelector('.setup-theme input[name="skin"]:checked');
        if (picked && (picked.value || '') !== (document.documentElement.dataset.skin || '')) {
            wear(picked);
        }
    }

    // ---- Timezone: the browser's own, and what the time is there ----
    const zoneField = document.getElementById('setup-timezone');
    if (zoneField) {
        const clock = document.getElementById('setup-clock');
        const timeEl = document.getElementById('setup-clock-time');
        const zoneEl = document.getElementById('setup-clock-zone');

        // Nothing saved yet: start from where this browser is
        if (clock.dataset.saved !== 'true') {
            try {
                const here = Intl.DateTimeFormat().resolvedOptions().timeZone;
                if (here) {
                    zoneField.value = here;
                }
            } catch (err) { /* stays the server's */ }
        }

        const tick = () => {
            const zone = zoneField.value.trim();
            try {
                timeEl.textContent = new Intl.DateTimeFormat(document.documentElement.lang || undefined, {
                    hour: '2-digit', minute: '2-digit', second: '2-digit', timeZone: zone,
                }).format(new Date());
                zoneEl.textContent = zone.replace(/_/g, ' ');
                clock.classList.remove('is-unknown');
            } catch (err) {
                // Half-typed or not a zone
                clock.classList.add('is-unknown');
            }
        };
        zoneField.addEventListener('input', tick);
        tick();
        setInterval(tick, 1000);
    }
})();
