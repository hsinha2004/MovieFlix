const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];

const calm = matchMedia('(prefers-reduced-motion: reduce)');
// Plays an element in from another look. Its real style never changes, so nothing stays hidden if this is cut short
function enter(el, from, ms) {
    el.animate([{ offset: 0, ...(calm.matches ? { opacity: from.opacity ?? 1 } : from) }],
        { duration: calm.matches ? 150 : ms, easing: 'cubic-bezier(.16, 1, .3, 1)' });   // --ease
}

let toastTimer;
function toast(text) {
    const el = $('#toast');
    clearTimeout(toastTimer);
    el.textContent = text;
    el.classList.add('on');
    toastTimer = setTimeout(() => {
        el.classList.remove('on');
        toastTimer = setTimeout(() => el.textContent = '', 200);   // emptied after the fade, not before it
    }, 5000);
}

// keepalive: a like still saves if the visitor leaves the page straight away
async function postForm(url, fields) {
    const r = await fetch(url, { method: 'POST', keepalive: true, headers: { 'X-Requested-With': 'XMLHttpRequest' }, body: new URLSearchParams(fields) });
    if (r.redirected) location.href = r.url;   // signed out in another tab
    if (!r.ok || r.redirected) throw new Error(`${url} returned ${r.status}`);
    return r.json();
}

// A form that loads a new page is sent once; coming back, or 8 s without an answer, wakes its button
document.addEventListener('submit', e => {
    if (e.defaultPrevented || e.target.method !== 'post') return;
    const btn = $('button', e.target);
    btn.disabled = true;
    setTimeout(() => btn.disabled = false, 8000);
});
addEventListener('pageshow', () => $$('form > button').forEach(b => b.disabled = false));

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
    if (action === 'skip') return `Skipped ${title}. Your taste stays the same.`;
    const names = genres.slice(0, 2).join(' and ');
    return `${action === 'like' ? 'Liked' : 'Passed on'} ${title}.` + (names && ` ${action === 'like' ? 'More' : 'Less'} ${names}.`);
}
if (tasteRows.length) drawTaste();

/* ---------- Like and Pass under a poster. Pressing the lit button again undoes it ---------- */
const WEIGHT = { like: 1, dislike: -1, skip: 0 };
$$('.reactions').forEach(form => form.addEventListener('submit', async e => {
    e.preventDefault();
    if (form.dataset.saving) return;
    form.dataset.saving = '1';
    const btn = e.submitter, title = form.dataset.title, genres = JSON.parse(form.dataset.genres);
    const lit = $('[aria-pressed="true"]', form), undo = btn === lit;
    const light = on => $$('.react', form).forEach(b => b.ariaPressed = String(b === on));
    const by = (undo ? 0 : WEIGHT[btn.value]) - (lit ? WEIGHT[lit.value] : 0);
    const hint = () => $('.taste-note')?.style.setProperty('visibility', tasteRows.some(row => row.score > 0) ? 'hidden' : '');   // "Nothing here yet" goes, its space stays
    light(undo ? null : btn);   // at once; put back below if the save fails
    moveTaste(genres, by);
    hint();
    try {
        await postForm(form.getAttribute('action'), { imdb_id: form.imdb_id.value, action: undo ? 'undo' : btn.value });
        toast(undo ? `${btn.value === 'like' ? 'Like' : 'Pass'} removed from ${title}.` : reactionText(btn.value, title, genres));
    } catch (err) {
        light(lit);
        moveTaste(genres, -by);
        hint();
        toast("That didn't save. Reload the page and try again.");
    }
    delete form.dataset.saving;
}));

/* ---------- Star rating: saved without leaving the page. The page the server answers with holds its message ---------- */
const rate = $('.rate');
let rated = Promise.resolve();   // one after the other, so a changed rating is never dropped
if (rate) rate.addEventListener('submit', e => {
    e.preventDefault();
    const body = new FormData(rate);
    rated = rated.then(async () => {
        try {
            const r = await fetch(rate.action, { method: 'POST', body });
            const flash = $('.flash', new DOMParser().parseFromString(await r.text(), 'text/html'));
            if (!flash && r.redirected) return location.href = r.url;   // signed out in another tab
            if (flash.matches('.success')) $('legend', rate).textContent = 'Your rating';
            toast(flash.textContent);
        } catch (err) {
            toast("We couldn't save your rating. Reload the page and try again.");
        }
    });
});

/* ---------- Rows of posters ---------- */
$$('.row').forEach(section => {
    const row = $('.row-posters', section), arrows = $$('.row-arrows button', section);
    const update = () => {
        arrows[0].disabled = row.scrollLeft < 1;
        arrows[1].disabled = row.scrollLeft + row.clientWidth > row.scrollWidth - 1;
    };
    let target = null, settled;   // where the row is heading, so quick presses add up
    arrows.forEach(a => a.addEventListener('click', () => {
        target = Math.max(0, Math.min((target ?? row.scrollLeft) + a.dataset.dir * row.clientWidth * 0.8, row.scrollWidth - row.clientWidth));
        row.scrollTo({ left: target });
    }));
    row.addEventListener('scroll', () => {
        update();
        clearTimeout(settled);
        settled = setTimeout(() => target = null, 150);
    }, { passive: true });
    addEventListener('resize', update);
    // On Back the browser forgets how far a row was scrolled; the click that left the page noted it
    if (history.state?.row === $('h2', section).textContent) row.scrollTo({ left: history.state.left, behavior: 'instant' });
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

/* ---------- The slideshow on Home. The line filling up under the current movie is its clock ---------- */
const slideBar = $('.slide-bar'), stills = $$('.still'), picks = $$('.pick');
const slideNow = () => picks.findIndex(el => el.classList.contains('on'));
function showSlide(to, byHand = true) {
    const now = slideNow(), next = (to + picks.length) % picks.length;
    if (next === now) return;
    $('.picks').ariaLive = byHand ? 'polite' : 'off';   // screen readers hear a change they asked for, not every turn
    stills[next].hidden = stills[(next + 1) % stills.length].hidden = false;   // the one after loads ahead of time
    [stills, picks, $$('.slide-dot')].forEach(list => list.forEach((el, i) => {
        el.classList.toggle('on', i === next);
        if (el.ariaCurrent) el.ariaCurrent = String(i === next);
    }));
    enter(stills[next], { opacity: 0 }, 600);
    enter(picks[next], { transform: `translateX(${to > now ? 32 : -32}px)` }, 600);
}
if (slideBar) {
    stills[1].hidden = false;
    slideBar.addEventListener('animationend', () => showSlide(slideNow() + 1, false));
    $$('.slide-dot').forEach((dot, i) => dot.addEventListener('click', () => showSlide(i)));
    $$('.slide-turn').forEach(b => b.addEventListener('click', () => showSlide(slideNow() + +b.dataset.dir)));
    const pause = $('.slide-pause');
    pause.addEventListener('click', () => pause.ariaLabel = slideBar.classList.toggle('stopped') ? 'Play slideshow' : 'Pause slideshow');
    let startX = null;
    $('.top').addEventListener('pointerdown', e => startX = e.pointerType === 'mouse' || !e.isPrimary ? null : e.clientX);
    $('.top').addEventListener('pointerup', e => {
        const x = startX === null ? 0 : e.clientX - startX;
        if (Math.abs(x) > 40) showSlide(slideNow() - Math.sign(x));
    });
}

$$('.card .poster, .film-still img').filter(img => !img.complete).forEach(img => img.addEventListener('load', () => enter(img, { opacity: .2 }, 250), { once: true }));

// Back to the page you came from, with its scroll position. In a new tab there is none, so the link is followed
$('#back')?.addEventListener('click', e => {
    const from = document.referrer && new URL(document.referrer);
    if (history.length > 1 && from && from.origin === location.origin && from.pathname !== location.pathname) { e.preventDefault(); history.back(); }
});

// The picture that was clicked carries over to the movie page, and back to its place on Back
function carry(link) {
    const card = link?.closest('.card'), top = link?.closest('.still, .pick');
    $$('.card .poster').forEach(img => img.style.viewTransitionName = card?.contains(img) ? 'poster' : '');
    $$('.still img').forEach(img => img.style.viewTransitionName = top && img.closest('.on') ? 'still' : '');
}
document.addEventListener('click', e => {
    const link = e.target.closest('a');
    if (!link) return;
    const row = link.closest('.row');
    history.replaceState(row && { row: $('h2', row).textContent, left: $('.row-posters', row).scrollLeft }, '');
    carry(link);
});
addEventListener('pagereveal', ({ viewTransition: change }) => {
    if (!change) return;
    // While pages change the browser swallows clicks: a press ends the animation and a plain click is passed on
    const press = ({ pointerType, button, ctrlKey, metaKey, shiftKey }) => {
        change.skipTransition();
        if (pointerType === 'mouse' && !(button || ctrlKey || metaKey || shiftKey)) addEventListener('pointerup', e => document.elementFromPoint(e.clientX, e.clientY)?.closest('a, button')?.click(), { once: true });
    };
    addEventListener('pointerdown', press, { once: true });
    change.finished.finally(() => removeEventListener('pointerdown', press));

    const trip = window.navigation?.activation;
    if (trip?.navigationType !== 'traverse' || !trip.from?.url) return;
    const link = $$('.card-link, .still').find(a => a.pathname === new URL(trip.from.url).pathname);
    if (stills.includes(link)) showSlide(stills.indexOf(link));
    carry(link);
});

/* ---------- The deck (Discover, and the try-it version on the landing page) ---------- */
const deck = $('.deck');
if (deck) {
    const card = $('.deck-card', deck), behind = $('.deck-next', deck), note = $('.taste-note');
    const likeBtn = $('#likeBtn'), passBtn = $('#passBtn'), undoBtn = $('#undoBtn'), skipBtn = $('#skipBtn');   // no Skip on the landing page
    const { swipeUrl, undoUrl, end: roomEnd } = deck.dataset;     // no urls on the landing page: nothing is saved there. roomEnd only on a movie night
    const save = (url, fields) => url ? postForm(url, fields) : Promise.resolve({ movies: [] });

    let current = null, saving = 0;
    let last = null;                                // { movie, action, saved } for Undo
    const queue = JSON.parse($('#deck-movies').textContent);   // cards waiting behind the current one
    const shown = new Set(queue.map(m => m.imdb_id));

    const files = movie => `${movie.poster} 342w, ${movie.poster.replace('/w342/', '/w500/')} 500w`;
    const ready = new Set();
    function preload(movie) {
        const img = new Image();
        img.onload = () => ready.add(movie.imdb_id);
        img.fetchPriority = 'low';
        img.sizes = '340px';
        img.srcset = files(movie);
    }
    queue.forEach(preload);

    function setPoster(img, movie) {
        img.style.visibility = movie ? '' : 'hidden';
        if (!movie || img.dataset.id === movie.imdb_id) return;
        img.dataset.id = movie.imdb_id;
        img.onerror = () => { img.onerror = null; img.srcset = ''; img.src = '/static/no-poster.svg'; };
        // Not here yet: an empty frame, never the last movie's poster under this title
        img.style.objectPosition = ready.has(movie.imdb_id) ? '' : '-999px';
        img.onload = () => { if (img.style.objectPosition) { img.style.objectPosition = ''; enter(img, { opacity: .2 }, 250); } };
        img.srcset = files(movie);
        img.src = movie.poster;
    }

    // The landing page: the film behind everything is the one on the card, and the end sums up what was liked
    let liked = [];
    function showStill(movie) {
        const next = stills.findIndex(el => el.dataset.id === movie?.imdb_id);
        if (next < 0) return;
        stills.slice(next, next + 2).forEach(el => el.hidden = false);   // the one after loads ahead of time
        enter($('img', stills[next]), { transform: 'scale(1.1)' }, 5000);
        if (stills[next].classList.contains('on')) return;
        stills.forEach((el, i) => el.classList.toggle('on', i === next));
        enter(stills[next], { opacity: 0 }, 600);
    }
    function showEnd() {
        const best = tasteRows.filter(row => row.score > 0).sort((a, b) => b.score - a.score).slice(0, 2).map(row => row.genre);
        $('.deck-end h2').textContent = best.length ? `You like ${best.join(' and ')}` : "That's how it works";
        $('.liked').replaceChildren(...liked.map(movie => {
            const img = Object.assign(new Image(), { className: 'poster', alt: movie.title, sizes: '340px' });
            setPoster(img, movie);
            return img;
        }));
    }

    // Keyboard focus moves on when its button is about to be hidden or switched off
    const rest = el => { if (deck.contains(document.activeElement)) { el.tabIndex = -1; el.focus({ preventScroll: true }); } };

    function showMovie(movie) {
        current = movie || null;
        if (!current && swipeUrl) rest($('h2', deck));
        [likeBtn, passBtn, skipBtn].forEach(b => { if (b) b.disabled = !current; });
        deck.classList.toggle('waiting', !current);
        const set = (selector, text) => $(selector, deck).textContent = text;
        const ended = !swipeUrl && !current;
        if ($('.deck-end')) {
            $('.deck-end').hidden = !ended;
            if (ended) { showEnd(); rest($('.deck-end h2')); }
            showStill(current);
            deck.classList.toggle('ended', ended);
        }
        if ($('.deck-retry', deck)) $('.deck-retry', deck).hidden = !!current || saving > 0;
        set('h2', current ? current.title : roomEnd || (saving ? 'Finding more' : "We can't load more right now. Try again in a few minutes."));
        if (roomEnd) {
            const count = $('.deck-count'), films = count.dataset.total;
            count.textContent = current ? `Film ${films - queue.length} of ${films}` : '';
            set('.streams strong', current ? current.streams[0] : '');
            set('.streams span', current ? current.streams[1] : '');
        }
        set('.kind', current?.imdb_id.startsWith('tv_') ? 'Series' : '');
        set('.year', current && current.year !== 'N/A' ? current.year : '');
        set('.rating output', current && current.rating !== 'N/A' ? current.rating : '');
        set('.genres', current ? current.genres.slice(0, 2).join(', ') : '');
        set('.overview', current ? current.overview : '');
        setPoster($('.poster', card), current);
        setPoster(behind, queue[0]);
    }

    // On the picture, not the card: the card's own transform belongs to the drag
    const top = $('.poster', card);
    function deal() {
        const { transform, filter } = getComputedStyle(behind);
        enter(top, { transform, filter }, 420);
    }

    async function judge(action, speed = 0) {
        if (!current) return;
        const movie = current, by = WEIGHT[action];
        stopHint();
        if (action === 'like') liked.push(movie);

        // A copy flies off while the next card is already usable, so quick swipes are never dropped
        const ghost = card.cloneNode(true);
        ghost.setAttribute('aria-hidden', 'true');
        ghost.classList.add('leaving');
        ghost.style.setProperty('--dir', by);
        ghost.style.setProperty('--y', by ? `${new DOMMatrix(card.style.transform).f}px` : '-30%');   // a skipped card lifts off, to neither side
        ghost.style.setProperty('--fly', `${Math.max(160, Math.min(card.offsetWidth / Math.max(0, speed * by), 340))}ms`);   // leaves at the speed of the hand
        if (by) $(by > 0 ? '.stamp-like' : '.stamp-pass', ghost).style.opacity = 1;
        ghost.addEventListener('animationend', () => ghost.remove());
        card.after(ghost);
        card.style.transition = 'none';
        moveCard(0, 0);

        saving++;
        const saved = save(swipeUrl, { imdb_id: movie.imdb_id, action, shown: [...shown].join() });
        last = { movie, action, saved };
        undoBtn.disabled = false;
        moveTaste(movie.genres, by);
        note.textContent = reactionText(action, movie.title, roomEnd ? [] : movie.genres);
        showMovie(queue.shift());
        deal();
        try {
            for (const m of (await saved).movies) {
                if (queue.length < 5 && !shown.has(m.imdb_id)) { shown.add(m.imdb_id); queue.push(m); preload(m); }
            }
        } catch (err) {
            queue.unshift(movie);
            moveTaste(movie.genres, -by);
            note.textContent = '';
            if (last && last.movie === movie) { last = null; undoBtn.disabled = true; }
            toast(`${movie.title} didn't save, so it will come up again.`);
        }
        saving--;
        if (!current) { showMovie(queue.shift()); deal(); }
        else setPoster(behind, queue[0]);   // also after a failed save, which puts a movie back in front
    }

    async function undo() {
        const undoing = last, { movie, action } = undoing;
        last = null;
        rest($('h2', deck));
        undoBtn.disabled = true;
        note.textContent = 'Undoing…';
        try { await undoing.saved; } catch (err) { return; }   // never saved: judge() already put it back
        try {
            await save(undoUrl, { imdb_id: movie.imdb_id, action: 'undo' });
            moveTaste(movie.genres, -WEIGHT[action]);
            liked = liked.filter(m => m !== movie);
            if (current) queue.unshift(current);
            start = null;   // let go of a card held right now, or letting go would judge the wrong movie
            card.style.transition = 'none';
            moveCard(0, 0);
            showMovie(movie);
            const by = WEIGHT[action];
            enter(top, { transform: by ? `translateX(${by * 130}%) rotate(${by * 24}deg)` : 'translateY(-30%)', opacity: 0 }, 420);   // back from the side it left
            enter(behind, { transform: 'none', filter: 'none' }, 420);
            note.textContent = `Undone. ${movie.title} is back.`;
        } catch (err) {
            if (!last) { last = undoing; undoBtn.disabled = false; }
            note.textContent = '';
            toast("Undo didn't save. Try again.");
        }
    }

    likeBtn.addEventListener('click', () => judge('like'));
    passBtn.addEventListener('click', () => judge('dislike'));
    skipBtn?.addEventListener('click', () => judge('skip'));
    undoBtn.addEventListener('click', undo);
    document.addEventListener('keydown', e => {
        // repeat: a held key must not judge a whole queue. Alt or Cmd with an arrow is the browser's Back
        if (e.repeat || e.altKey || e.ctrlKey || e.metaKey || e.target.closest('input, textarea, select')) return;
        if (e.key === 'ArrowRight') judge('like');
        else if (e.key === 'ArrowLeft') judge('dislike');
    });

    function moveCard(x, y) {
        card.style.transform = x || y ? `translate(${x}px, ${y}px) rotate(${x * 0.06}deg)` : '';
        $('.stamp-like', card).style.opacity = Math.max(0, Math.min((x - 20) / 60, 1));
        $('.stamp-pass', card).style.opacity = Math.max(0, Math.min((-x - 20) / 60, 1));
    }

    // Pointer events cover mouse, touch and pen
    let start = null, speed = 0;   // pixels per millisecond
    card.addEventListener('pointerdown', e => {
        if (!e.isPrimary) return endDrag(e);   // a second finger is a pinch, not a swipe
        if (!current || e.button || visualViewport.scale > 1.01) return;   // zoomed in, a finger looks around
        const now = new DOMMatrix(getComputedStyle(card).transform);   // caught where it is, even while it springs back
        start = { x: e.clientX - now.e, y: e.clientY - now.f, downX: e.clientX, lastX: e.clientX, at: e.timeStamp };
        speed = 0;
        card.setPointerCapture(e.pointerId);
        card.style.transition = 'none';
        moveCard(now.e, now.f);
    });
    card.addEventListener('pointermove', e => {
        if (!start) return;
        const ms = e.timeStamp - start.at;
        if (ms > 0) { speed = (speed + 2 * (e.clientX - start.lastX) / ms) / 3; start.lastX = e.clientX; start.at = e.timeStamp; }
        const x = e.clientX - start.x;
        moveCard(x, (e.clientY - start.y) * Math.min(1, Math.abs(x) / 40));   // scrolling the page does not lift the card
    });
    function endDrag(e) {
        if (!start) return;
        const x = e.type === 'pointerup' ? e.clientX - start.x : 0;
        const hand = Math.abs(e.clientX - start.downX);   // a card caught off centre has not been swiped that far
        if (e.timeStamp - start.at > 80) speed = 0;   // held still before letting go
        start = null;
        const flick = hand > 24 && speed * Math.sign(x) > .5;
        if (Math.abs(x) > 90 || flick) judge(x > 0 ? 'like' : 'dislike', speed);
        else {
            const stamps = $$('.stamp', card).map(el => [el, el.style.opacity]);
            card.style.transition = 'transform .4s var(--ease)';
            moveCard(0, 0);
            stamps.forEach(([el, opacity]) => enter(el, { opacity }, 250));
        }
    }
    card.addEventListener('pointerup', endDrag);
    card.addEventListener('pointercancel', endDrag);

    // Once, on the landing page, the card leans to each side to show what a swipe does
    let hint = [];
    function stopHint() { hint.forEach(a => a.cancel()); hint = []; }
    if (!swipeUrl && !calm.matches) {
        const lean = (el, frames) => el.animate(frames, { duration: 3000, delay: 1200, easing: 'ease-in-out' });
        const at = (x, offset) => ({ offset, transform: `translateX(${x}px) rotate(${x * .06}deg)` }), show = (opacity, offset) => ({ offset, opacity });
        hint = [
            lean(card, [at(0, 0), at(64, .22), at(64, .34), at(0, .5), at(-64, .72), at(-64, .84), at(0, 1)]),
            lean($('.stamp-like', card), [show(0, 0), show(1, .22), show(1, .34), show(0, .5), show(0, 1)]),
            lean($('.stamp-pass', card), [show(0, 0), show(0, .5), show(1, .72), show(1, .84), show(0, 1)]),
        ];
        card.addEventListener('pointerdown', stopHint);   // runs after the drag has caught the card where it is
    }

    showMovie(queue.shift());
}
