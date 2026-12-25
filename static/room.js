/* Movie night. Asks the server every 2 seconds whether something changed, as its host has no WebSockets. Uses $ and toast from app.js */
const { state, key } = document.currentScript.dataset;
let failed = 0, asking = false, nextAsk, shown;

async function ask() {
    clearTimeout(nextAsk);
    if (asking || document.hidden) return;
    asking = true;
    try {
        const r = await fetch(state);
        if (r.status === 404 || r.redirected) return location.reload();   // removed, closed or signed out: the page explains
        if (!r.ok) throw new Error(r.status);
        const now = await r.json();
        if (now.key !== key) return location.reload();   // the next step: voting, or the winner
        const people = $('#people');   // not on the winner's page
        if (people && shown !== now.people) {
            const held = people.contains(document.activeElement) && document.activeElement.value;
            people.innerHTML = shown = now.people;
            if (held) $(`button[value="${held}"]`, people)?.focus();
            $('#status').textContent = now.status;
        }
        failed = 0;
    } catch (err) {
        if (++failed > 1) toast('No connection to the room. Trying again.');
    } finally {
        asking = false;
    }
    nextAsk = setTimeout(ask, failed ? 5000 : 2000);
}
document.addEventListener('visibilitychange', ask);
ask();

const share = $('#share');
if (share) {
    const link = location.origin + location.pathname;
    $('#link').textContent = link;
    share.addEventListener('click', async () => {
        try {
            if (navigator.share && matchMedia('(hover: none)').matches) return await navigator.share({ title: document.title, text: "Join my movie night. Let's pick a film together.", url: link });
            await navigator.clipboard.writeText(link);
            toast('Link copied. Send it to your friends.');
        } catch (err) {
            if (err.name !== 'AbortError') toast('Copy the link above and send it to your friends.');   // AbortError: they closed the share menu
        }
    });
}

document.addEventListener('submit', e => {
    if (e.target.dataset.ask && !confirm(e.target.dataset.ask)) e.preventDefault();
    else if (e.target.action.endsWith('/find')) $('button', e.target).textContent = 'Finding films…';
}, true);   // before app.js switches the button off

if ($('.winner h1')) enter($('.winner .poster'), { opacity: 0, transform: 'translateY(40px) scale(.9)' }, 900);
