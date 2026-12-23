const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];

let toastTimer;
function toast(text) {
    clearTimeout(toastTimer);
    $('#toast').textContent = text;
    toastTimer = setTimeout(() => $('#toast').textContent = '', 5000);
}

// keepalive: a like still saves if the visitor leaves the page straight away
async function postForm(url, fields) {
    const r = await fetch(url, { method: 'POST', keepalive: true, headers: { 'X-Requested-With': 'XMLHttpRequest' }, body: new URLSearchParams(fields) });
    if (!r.ok || r.redirected) throw new Error(`${url} returned ${r.status}`);
    return r.json();
}

/* ---------- Your taste ---------- */
const tasteRows = $$('.taste-list li').map(el => ({ el, genre: el.dataset.genre, score: +el.dataset.score }));

function drawTaste() {
    const ranked = [...tasteRows].sort((a, b) => b.score - a.score);
    const full = Math.max(5, ranked[0].score);   // five likes fill a bar; after that the top genre sets the scale
    ranked.forEach(({ el, score }, rank) => {
        el.style.setProperty('--rank', rank);
        el.style.setProperty('--fill', Math.max(0, score) / full);
        el.classList.toggle('on', score >= 0 && rank < 5);
    });
    const liked = ranked.filter(row => row.score > 0).slice(0, 5);
    $('#taste-text').textContent = liked.length ? `Strongest first: ${liked.map(row => `${row.genre} ${row.score}`).join(', ')}.` : 'No favorites yet.';
}
function moveTaste(genres, by) {
    tasteRows.forEach(row => { if (genres.includes(row.genre)) row.score += by; });
    if (tasteRows.length) drawTaste();
}
function reactionText(action, title, genres) {
    const names = genres.slice(0, 2).join(' and ');
    return `${action === 'like' ? 'Liked' : 'Passed on'} ${title}.` + (names && ` ${action === 'like' ? 'More' : 'Less'} ${names}.`);
}
if (tasteRows.length) drawTaste();

/* ---------- Like and Pass under a poster. Pressing the lit button again undoes it ---------- */
const WEIGHT = { like: 1, dislike: -1 };
$$('.reactions').forEach(form => form.addEventListener('submit', async e => {
    e.preventDefault();
    if (form.dataset.saving) return;
    form.dataset.saving = '1';
    const btn = e.submitter, title = form.dataset.title, genres = JSON.parse(form.dataset.genres);
    const lit = $('[aria-pressed="true"]', form), undo = btn === lit;
    const light = on => $$('.react', form).forEach(b => b.ariaPressed = String(b === on));
    const by = (undo ? 0 : WEIGHT[btn.value]) - (lit ? WEIGHT[lit.value] : 0);
    light(undo ? null : btn);   // at once; put back below if the save fails
    moveTaste(genres, by);
    try {
        await postForm(form.getAttribute('action'), { imdb_id: form.imdb_id.value, action: undo ? 'undo' : btn.value });
        toast(undo ? `Undone. ${title} no longer counts.` : reactionText(btn.value, title, genres));
    } catch (err) {
        light(lit);
        moveTaste(genres, -by);
        toast("That didn't save. Reload the page and try again.");
    }
    delete form.dataset.saving;
}));

/* ---------- Rows of posters ---------- */
$$('.row').forEach(section => {
    const row = $('.row-posters', section), arrows = $$('.row-arrows button', section);
    const update = () => {
        arrows[0].disabled = row.scrollLeft < 1;
        arrows[1].disabled = row.scrollLeft + row.clientWidth > row.scrollWidth - 1;
    };
    arrows.forEach(a => a.addEventListener('click', () => row.scrollBy({ left: a.dataset.dir * row.clientWidth * 0.8 })));
    row.addEventListener('scroll', update, { passive: true });
    addEventListener('resize', update);
    update();

    // One Tab stop per row; the arrow keys move inside it
    const items = $$('a, button', row);
    items.forEach((el, i) => el.tabIndex = i ? -1 : 0);
    row.addEventListener('focusin', e => items.forEach(el => el.tabIndex = el === e.target ? 0 : -1));
    row.addEventListener('keydown', e => {
        const next = items[items.indexOf(e.target) + ({ ArrowRight: 1, ArrowLeft: -1 }[e.key] || NaN)];
        if (next) { e.preventDefault(); next.focus(); }
    });
});

// The clicked poster is the one that grows into the movie page
document.addEventListener('click', e => {
    const link = e.target.closest('.card-link');
    if (link) $$('.poster').forEach(p => p.style.viewTransitionName = link.contains(p) ? 'poster' : '');
});

/* ---------- The deck (Discover, and the try-it version on the landing page) ---------- */
const deck = $('.deck');
if (deck) {
    const card = $('.deck-card', deck), behind = $('.deck-next', deck), note = $('.taste-note');
    const likeBtn = $('#likeBtn'), passBtn = $('#passBtn'), undoBtn = $('#undoBtn');
    const { swipeUrl, undoUrl } = deck.dataset;     // empty on the landing page: nothing is saved there
    const save = (url, fields) => url ? postForm(url, fields) : Promise.resolve({ movies: [] });

    let current = null, saving = 0;
    let last = null;                                // { movie, action, saved } for Undo
    const queue = JSON.parse($('#deck-movies').textContent);   // cards waiting behind the current one
    const shown = new Set(queue.map(m => m.imdb_id));

    function setPoster(img, movie) {
        img.style.visibility = movie ? '' : 'hidden';
        if (!movie || img.dataset.id === movie.imdb_id) return;
        img.dataset.id = movie.imdb_id;
        img.onerror = () => { img.onerror = null; img.srcset = ''; img.src = '/static/no-poster.svg'; };
        img.srcset = `${movie.poster} 342w, ${movie.poster.replace('/w342/', '/w500/')} 500w`;
        img.src = movie.poster;
    }

    function showMovie(movie) {
        current = movie || null;
        likeBtn.disabled = passBtn.disabled = !current;
        deck.classList.toggle('waiting', !current);
        const set = (selector, text) => $(selector, deck).textContent = text;
        const ended = !swipeUrl && !current;
        if ($('.deck-end')) { $('.deck-end').hidden = !ended; deck.classList.toggle('ended', ended); }
        set('h2', current ? current.title : saving ? 'Finding more movies' : "We can't load more movies right now. Try again in a few minutes.");
        set('.year', current && current.year !== 'N/A' ? current.year : '');
        set('.rating output', current && current.rating !== 'N/A' ? current.rating : '');
        set('.genres', current ? current.genres.slice(0, 2).join(', ') : '');
        set('.overview', current ? current.overview : '');
        setPoster($('.poster', card), current);
        setPoster(behind, queue[0]);
    }

    async function judge(action) {
        if (!current) return;
        const movie = current, by = WEIGHT[action];

        // A copy flies off while the next card is already usable, so quick swipes are never dropped
        const ghost = card.cloneNode(true);
        ghost.setAttribute('aria-hidden', 'true');
        ghost.classList.add('leaving');
        ghost.style.setProperty('--dir', by);
        $(by > 0 ? '.stamp-like' : '.stamp-pass', ghost).style.opacity = 1;
        ghost.addEventListener('animationend', () => ghost.remove());
        card.after(ghost);
        card.style.transition = 'none';
        moveCard(0, 0);

        saving++;
        const saved = save(swipeUrl, { imdb_id: movie.imdb_id, action, shown: [...shown].join() });
        last = { movie, action, saved };
        undoBtn.disabled = false;
        moveTaste(movie.genres, by);
        note.textContent = reactionText(action, movie.title, movie.genres);
        showMovie(queue.shift());
        try {
            for (const m of (await saved).movies) {
                if (queue.length < 5 && !shown.has(m.imdb_id)) { shown.add(m.imdb_id); queue.push(m); }
            }
            setPoster(behind, queue[0]);
        } catch (err) {
            queue.unshift(movie);
            moveTaste(movie.genres, -by);
            note.textContent = '';
            if (last && last.movie === movie) { last = null; undoBtn.disabled = true; }
            toast(`${movie.title} didn't save, so it will come up again.`);
        }
        saving--;
        if (!current) showMovie(queue.shift());
    }

    async function undo() {
        const undoing = last, { movie, action } = undoing;
        last = null; undoBtn.disabled = true;
        try { await undoing.saved; } catch (err) { return; }   // never saved: judge() already put it back
        try {
            await save(undoUrl, { imdb_id: movie.imdb_id, action: 'undo' });
            moveTaste(movie.genres, -WEIGHT[action]);
            if (current) queue.unshift(current);
            showMovie(movie);
            note.textContent = `Undone. ${movie.title} is back.`;
        } catch (err) {
            if (!last) { last = undoing; undoBtn.disabled = false; }
            toast("Undo didn't save. Try again.");
        }
    }

    likeBtn.addEventListener('click', () => judge('like'));
    passBtn.addEventListener('click', () => judge('dislike'));
    undoBtn.addEventListener('click', undo);
    document.addEventListener('keydown', e => {
        if (e.repeat || e.target.closest('input, textarea, select')) return;   // repeat: a held key must not judge a whole queue
        if (e.key === 'ArrowRight') judge('like');
        else if (e.key === 'ArrowLeft') judge('dislike');
    });

    function moveCard(x, y) {
        card.style.transform = x || y ? `translate(${x}px, ${y}px) rotate(${x * 0.06}deg)` : '';
        $('.stamp-like', card).style.opacity = Math.max(0, Math.min((x - 20) / 60, 1));
        $('.stamp-pass', card).style.opacity = Math.max(0, Math.min((-x - 20) / 60, 1));
    }

    // Pointer events cover mouse, touch and pen
    let start = null;
    card.addEventListener('pointerdown', e => {
        if (!e.isPrimary) return endDrag(e);   // a second finger is a pinch, not a swipe
        if (!current || e.button) return;
        start = { x: e.clientX, y: e.clientY };
        card.setPointerCapture(e.pointerId);
        card.style.transition = 'none';
    });
    card.addEventListener('pointermove', e => { if (start) moveCard(e.clientX - start.x, e.clientY - start.y); });
    function endDrag(e) {
        if (!start) return;
        const x = e.type === 'pointerup' ? e.clientX - start.x : 0;
        start = null;
        if (Math.abs(x) > 90) judge(x > 0 ? 'like' : 'dislike');
        else { card.style.transition = 'transform .4s var(--ease)'; moveCard(0, 0); }
    }
    card.addEventListener('pointerup', endDrag);
    card.addEventListener('pointercancel', endDrag);

    showMovie(queue.shift());
}
